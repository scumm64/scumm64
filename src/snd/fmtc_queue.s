;; -------------------------------------------------------------------------
;; Format C command queue, the writing side.  Plain RAM, so the VM's soundKludge body
;; can run it: the VM runs with the IRQ masked and the driver only touches the queue
;; from the IRQ.  fc_cmd: 14 id marker = trigger, 15 <command> = enqueue, 16 = clear,
;; 17 = close the trigger.  Shared with the host test (FMTC_HOST).
;; -------------------------------------------------------------------------
;; fc_triggers counts what the queue's triggers still wait for: scripts ask, with query_queue.
FC_ENQUEUE = 15
FC_CLEAR   = 16
FC_CLOSE   = 17

fc_c_clear:
        lda     #0
        sta     fc_qhead
        sta     fc_qtail
        sta     fc_triggers
fc_c_close:
        lda     #0
        sta     fc_adding
        rts

fc_c_enqueue:
        ldy     #1
        jmp     fc_qpush

fc_c_trigger:
        lda     fc_cmd+1
        sta     fc_add_id
        lda     fc_cmd+2
        sta     fc_add_mk
        lda     #1
        sta     fc_adding
        lda     fc_qtail
        pha
        ldy     #0
        jsr     fc_qpush
        pla
        cmp     fc_qtail
        beq     :+                  ; the queue was full
        inc     fc_triggers
:       rts


;; Y = offset of the first of 6 bytes in fc_cmd.  A full queue drops the entry.
fc_qpush:
        sty     fc_t0
        lda     fc_qtail
        clc
        adc     #6
        cmp     #FC_Q_BYTES
        bcc     :+
        lda     #0
:       cmp     fc_qhead
        beq     @full
        sta     fc_t1
        ldx     fc_qtail
        ldy     fc_t0
        lda     #6
        sta     fc_t2
:       lda     fc_cmd,y
        sta     fc_queue,x
        iny
        inx
        dec     fc_t2
        bne     :-
        lda     fc_t1
        sta     fc_qtail
@full:  rts

