;; -------------------------------------------------------------------------
;; MI64 Format B music player core
;;
;; SHARED between the cart driver (src/snd/snd_rom.s) and the host test
;; PSID (tools/audio/sid/fmtb_psid.s).  The host build runs under py65 and must
;; produce exactly the SID writes of tools/audio/formatb.py decode_track(), the
;; executable spec — fix behaviour here, never fork it.
;;
;; The includer provides, BEFORE the include:
;;   fmtb_read        A = byte at (snd_zp_ptr),Y in the track's bank.
;;                    Must preserve X and Y.  (Cart: RAM helper that maps
;;                    fmtb_bank; host: plain load.)
;;   snd_sid_write    from sid_stream_core.s (Y = reg, A = value,
;;                    preserves X/Y; shadow + SFX diversion).
;;   state            snd_zp_ptr(2) snd_zp_tmp(1) in zero page;
;;                    snd_music_run, snd_music_loop;
;;                    fmtb_base(2): track address (header at +0);
;;                    per voice [3]: fmtb_ptrl/h, fmtb_retl/h, fmtb_left,
;;                    fmtb_wait, fmtb_inst, fmtb_wf, fmtb_note, fmtb_arpa,
;;                    fmtb_arpb;
;;                    fmtb_freq_lo/hi tables (fmtb_freq.inc).
;;
;; Track layout (offsets from fmtb_base; position independent):
;;   +0 flags (bit0 loop)  +1-2 timer rate  +3 n_inst
;;   +4  3 x voice start offset    +10 3 x voice loop offset ($FFFF none)
;;   +16 n_inst x (waveform, AD, SR, PW lo, PW hi)   (n_inst <= 47)
;;
;; Per-voice stream grammar:
;;   $00-$7F  NOTE n          $80-$BF  OFF + WAIT (b-$80)
;;   $C0-$EF  WAIT (b-$BF)     $F0-$F7  INST (b-$F0)
;;   $F8 i    INST i           $F9 n    WAIT n
;;   $FA lo hi len  CALL      (run len bytes at base+lo/hi, then return)
;;   $FB a n  NOTE n, arpeggio with a
;;   $FC a b n  NOTE n, arpeggio with a, b
;;   $FF      END (loop to the voice's loop offset, or stop the voice)
;;
;; Arpeggio: a chord voice keeps its notes in fmtb_note/arpa/arpb and, on
;; every frame that plays no NOTE, rotates them one place and writes the
;; new head's frequency (freq lo, freq hi).  $FF in arpb = two notes; in
;; arpa = no arpeggio.
;;
;; Modulation (assembled only with SND_MOD: a cart whose tracks use it; never in
;; Format C): bits 1-2 of an instrument's waveform byte, stripped before the chip.
;;   bit 1  vibrato: 8 frames, +-freq/256     bit 2  pulse sweep: 96 frames
;; The LFO phase IS fmtb_wait -- no state.  The encoder splits a modulated note's
;; waits into a remainder and whole 96s (formatb.mod_waits) so the phase runs on.
;; -------------------------------------------------------------------------

FMTB_OFF   = $80
FMTB_WAIT  = $C0
FMTB_INST  = $F0
FMTB_LINST = $F8
FMTB_LWAIT = $F9
FMTB_CALL  = $FA
FMTB_ARP2  = $FB
FMTB_ARP3  = $FC
FMTB_END   = $FF

.ifndef FMTC
;; ---- fmtb_start ---------------------------------------------------------
;; fmtb_base (and the cart's bank) set by the caller.  Reads the header,
;; points every voice at its stream, writes the master volume.
fmtb_start:
        jsr     fb_base_ptr
        ldy     #0
        jsr     fmtb_read
        and     #$01
        sta     snd_music_loop
        ldx     #2
@v:     txa
        asl     a
        adc     #4                  ; C clear: x*2 <= 4
        tay
        jsr     fb_set_ptr_from_hdr
        lda     #0
        sta     fmtb_reth,x
        sta     fmtb_inst,x
        sta     fmtb_wf,x
        lda     #1
        sta     fmtb_wait,x
        lda     #$FF
        sta     fmtb_arpa,x
        sta     fmtb_arpb,x
        dex
        bpl     @v
        lda     #1
        sta     snd_music_run
        lda     #$0F
        ldy     #$18
        jmp     snd_sid_write

;; snd_zp_ptr = fmtb_base
fb_base_ptr:
        lda     fmtb_base
        sta     snd_zp_ptr
        lda     fmtb_base+1
        sta     snd_zp_ptr+1
        rts

;; voice X ptr = base + 16-bit offset read from header at Y, Y+1.
;; Needs snd_zp_ptr = base.  Clobbers A, Y.
fb_set_ptr_from_hdr:
        jsr     fmtb_read
        clc
        adc     fmtb_base
        sta     fmtb_ptrl,x
        iny
        jsr     fmtb_read
        adc     fmtb_base+1
        sta     fmtb_ptrh,x
        rts

.endif ; !FMTC (Format C enters through labels: src/snd/fmtc_core.s)

;; ---- fb_get: next stream byte of voice X -> A ------------------------------
;; Returns from a CALL when its bytes are used up; counts CALL bytes.
fb_get:
        lda     fmtb_reth,x
        beq     @read
        lda     fmtb_left,x
        bne     @read
        lda     fmtb_retl,x
        sta     fmtb_ptrl,x
        lda     fmtb_reth,x
        sta     fmtb_ptrh,x
        lda     #0
        sta     fmtb_reth,x
@read:  lda     fmtb_ptrl,x
        sta     snd_zp_ptr
        lda     fmtb_ptrh,x
        sta     snd_zp_ptr+1
        ldy     #0
        jsr     fmtb_read
        inc     fmtb_ptrl,x
        bne     :+
        inc     fmtb_ptrh,x
:       ldy     fmtb_reth,x
        beq     :+
        dec     fmtb_left,x
:       rts

;; ---- fb_wv: write A to this voice's register Y (0-6) ---------------------
fb_wv:
.ifdef FMTC
        bit     fc_mine             ; a muted voice keeps its state, writes nothing
        bmi     :+
        rts
:
.endif
        pha
        tya
        clc
        adc     fb_vbase,x
        tay
        pla
        jmp     snd_sid_write

fb_vbase:
        .byte   $00, $07, $0E
.ifdef FMTC
        .byte   $00, $07, $0E       ; X = 3-5: the second song slot
.endif

;; write the frequency of fmtb_note,x
fb_freq:
        ldy     fmtb_note,x
        lda     fmtb_freq_lo,y
        ldy     #0
        jsr     fb_wv
        ldy     fmtb_note,x
        lda     fmtb_freq_hi,y
        ldy     #1
        jmp     fb_wv

;; ---- fb_play: note-on of fmtb_note,x with instrument fmtb_inst,x --------
;; Writes freq lo/hi, PW lo/hi, AD, SR, then control = waveform|gate —
;; the order formatb.VoiceWriter.note_on defines.
fb_play:
.ifdef FMTC
        jsr     fc_claim            ; may take the voice; sets fc_mine
.endif
        jsr     fb_freq
        lda     fmtb_inst,x         ; instrument row = base + 16 + 5*inst
        asl     a
        asl     a
        adc     fmtb_inst,x         ; C clear: inst < 64
        adc     #16                 ; no carry: inst <= 47
        clc
        adc     fmtb_base
        sta     snd_zp_ptr
        lda     fmtb_base+1
        adc     #0
        sta     snd_zp_ptr+1
        ldy     #3                  ; PW lo -> reg 2
        jsr     fmtb_read
        ldy     #2
        jsr     fb_wv
        ldy     #4                  ; PW hi -> reg 3
        jsr     fmtb_read
        ldy     #3
        jsr     fb_wv
        ldy     #1                  ; AD -> reg 5
        jsr     fmtb_read
        ldy     #5
        jsr     fb_wv
        ldy     #2                  ; SR -> reg 6
        jsr     fmtb_read
        ldy     #6
        jsr     fb_wv
        ldy     #0                  ; waveform -> reg 4 with gate
        jsr     fmtb_read
        sta     fmtb_wf,x
        ldy     #4
        lda     snd_zp_tmp          ; mark: a NOTE played this frame
        ora     #$80
        sta     snd_zp_tmp
        lda     fmtb_wf,x
.ifdef SND_MOD
        and     #$F0
.endif
        ora     #$01
        jmp     fb_wv

.ifdef SND_MOD
;; ---- fb_mod: the LFOs of voice X, on a frame without a NOTE --------------
;; Must match formatb.VoiceWriter.mod_step.  Clobbers A, Y, snd_zp_ptr
;; (scratch here: every stream fetch reloads it).
fb_mod: lda     fmtb_wf,x
        and     #$02
        beq     @pwm
        ldy     fmtb_note,x
        lda     fmtb_freq_hi,y      ; depth = freq/256
        sta     snd_zp_ptr
        lda     fmtb_wait,x
        and     #$03
        beq     @plain              ; phase 0, 4: on pitch
        lsr     a
        bcc     @full               ; phase 2, 6: full depth
        lsr     snd_zp_ptr          ; odd: half
@full:  lda     fmtb_wait,x
        and     #$04
        bne     @minus
        lda     fmtb_freq_lo,y
        clc
        adc     snd_zp_ptr
        sta     snd_zp_ptr
        lda     fmtb_freq_hi,y
        adc     #0
        jmp     @freq
@minus: lda     fmtb_freq_lo,y
        sec
        sbc     snd_zp_ptr
        sta     snd_zp_ptr
        lda     fmtb_freq_hi,y
        sbc     #0
        jmp     @freq
@plain: lda     fmtb_freq_lo,y
        sta     snd_zp_ptr
        lda     fmtb_freq_hi,y
@freq:  pha
        lda     snd_zp_ptr
        ldy     #0
        jsr     fb_wv
        pla
        ldy     #1
        jsr     fb_wv
@pwm:   lda     fmtb_wf,x
        and     #$04
        beq     @rts
        lda     #96                 ; t = min(wait, 96 - wait), 0..48
        sec
        sbc     fmtb_wait,x
        cmp     fmtb_wait,x
        bcc     :+
        lda     fmtb_wait,x
:       sta     snd_zp_ptr
        asl     a
        adc     snd_zp_ptr          ; C clear: 3t <= 144
        pha
        asl     a                   ; width = $200 + 3t*16
        asl     a
        asl     a
        asl     a
        ldy     #2
        jsr     fb_wv
        pla
        lsr     a
        lsr     a
        lsr     a
        lsr     a
        clc
        adc     #2
        ldy     #3
        jmp     fb_wv
@rts:   rts
.endif

;; ---- fmtb_frame: advance all three voices one frame ---------------------
.ifdef FMTC
fmtb_frame:                         ; X = the slot's first voice
@voice: jsr     fc_voice_setup
        lda     fmtb_ptrh,x
.else
fmtb_frame:
        ldx     #0
@voice: lda     fmtb_ptrh,x
.endif
        bne     :+
        jmp     @next               ; voice stopped
:       lda     #0
        sta     snd_zp_tmp          ; bit7 note played, bit6 END seen
        dec     fmtb_wait,x
        beq     @rec
        jmp     @step
@rec:   jsr     fb_get
        cmp     #FMTB_OFF
        bcs     @notnote
        sta     fmtb_note,x         ; NOTE n
        lda     #$FF
        sta     fmtb_arpa,x
        sta     fmtb_arpb,x
@play:  jsr     fb_play
        jmp     @rec
@notnote:
        cmp     #FMTB_WAIT
        bcs     @notoff
        and     #$3F                ; OFF + WAIT k
        pha
        lda     fmtb_wf,x
.ifdef SND_MOD
        and     #$F0
.endif
        ldy     #4
        jsr     fb_wv
        pla
        beq     @rec                ; k = 0: keep going this frame
        sta     fmtb_wait,x
        jmp     @step
@notoff:
        cmp     #FMTB_INST
        bcs     @notwait
        sbc     #FMTB_WAIT-2        ; C clear here: A - ($C0-1) = k
        sta     fmtb_wait,x
        jmp     @step
@notwait:
        cmp     #FMTB_LINST
        bcs     @notinst
        and     #$07
        sta     fmtb_inst,x
        jmp     @rec
@notinst:
        bne     @notlinst
        jsr     fb_get              ; $F8 i
        sta     fmtb_inst,x
        jmp     @rec
@notlinst:
        cmp     #FMTB_LWAIT
        bne     @notlwait
        jsr     fb_get              ; $F9 n
        sta     fmtb_wait,x
        jmp     @step
@notlwait:
        cmp     #FMTB_CALL
        bne     @notcall
        jsr     fb_get              ; offset lo
        pha
        jsr     fb_get              ; offset hi
        pha
        jsr     fb_get              ; length
        sta     fmtb_left,x
        lda     fmtb_ptrl,x         ; return address = after the operands
        sta     fmtb_retl,x
        lda     fmtb_ptrh,x
        sta     fmtb_reth,x
        pla
        tay                         ; Y = offset hi
        pla
        clc
        adc     fmtb_base
        sta     fmtb_ptrl,x
        tya
        adc     fmtb_base+1
        sta     fmtb_ptrh,x
        jmp     @rec
@notcall:
        cmp     #FMTB_ARP2
        bne     @notarp2
        jsr     fb_get
        sta     fmtb_arpa,x
        lda     #$FF
        sta     fmtb_arpb,x
        jmp     @arpnote
@notarp2:
        cmp     #FMTB_ARP3
        bne     @end
        jsr     fb_get
        sta     fmtb_arpa,x
        jsr     fb_get
        sta     fmtb_arpb,x
@arpnote:
        jsr     fb_get
        sta     fmtb_note,x
        jmp     @play
@end:   ;; $FF END (and the unused $FD/$FE): loop, or stop the voice
.ifndef FMTC                        ; Format C loops by a control GOTO
        lda     snd_music_loop
        beq     @stopv
        bit     snd_zp_tmp          ; a second END in one frame = empty loop
        bvs     @stopv
        lda     snd_zp_tmp
        ora     #$40
        sta     snd_zp_tmp
        jsr     fb_base_ptr
        txa
        asl     a
        adc     #10                 ; C clear: x*2 <= 4
        tay
        jsr     fb_set_ptr_from_hdr
        lda     #0
        sta     fmtb_reth,x
        jmp     @rec
.endif
@stopv: lda     #0
        sta     fmtb_ptrh,x
        jmp     @next
@step:  ;; arpeggio: rotate and retune on frames without a NOTE
        bit     snd_zp_tmp
        bmi     @next
        lda     fmtb_arpa,x
        cmp     #$FF
.ifdef SND_MOD
        bne     @arp
        jsr     fb_mod
        jmp     @next
@arp:
.else
        beq     @next
.endif
        ldy     fmtb_note,x         ; old head
        sta     fmtb_note,x         ; head = a
        lda     fmtb_arpb,x
        cmp     #$FF
        beq     @two
        sta     fmtb_arpa,x         ; a = b
        tya
        sta     fmtb_arpb,x         ; b = old head
        jmp     @retune
@two:   tya
        sta     fmtb_arpa,x         ; a = old head
@retune:
        jsr     fb_freq
@next:  inx
.ifdef FMTC
        cpx     fc_xend
        bcs     :+
        jmp     @voice
:       rts
.else
        cpx     #3
        bcs     :+
        jmp     @voice
:       lda     fmtb_ptrh           ; every voice stopped: the track is over,
        ora     fmtb_ptrh+1         ; so isSoundRunning must go false (one-shot
        ora     fmtb_ptrh+2         ; tracks: scripts busy-wait on it, e.g.
        bne     :+                  ; the intro before the lookout)
        sta     snd_music_run
:       rts
.endif

.include "fmtb_freq.inc"
