;; -------------------------------------------------------------------------
;; MI64 Format-A SID stream-advance core
;;
;; SHARED between the cart driver (src/snd/, M1) and the host round-trip
;; test player (tools/audio/sid/streamplayer.s, M0). The host build proves this
;; exact record→SID-write logic register-exact against the source tune
;; before it ever runs on the C64; do not fork it — fix it here.
;;
;; Pulled in via .include. The includer must provide, BEFORE the include:
;;
;;   snd_fetch_record      copy the next record from the music stream into
;;                         snd_rec_buf and advance the stream pointer past
;;                         it. Handles the `$80 bank page` JUMP record
;;                         itself (cart: re-point the stream to
;;                         bank:$page00, re-read) — the core never sees
;;                         $80. Max record = 49 bytes (count $18 →
;;                         1 + 24*2).
;;   snd_stream_seek_loop  reset the stream pointer (+bank on cart) to the
;;                         track's loop point.
;;
;; ...and DECLARE this state (the cart build uses the fixed EasyFlash-RAM
;; equates in src/snd/snd_state.inc; the host test player .res's them):
;;
;;   snd_zp_ptr(2) snd_zp_tmp(1) snd_zp_val(1)      ; zero page
;;   snd_sid_shadow(25)   last value written per SID register
;;   snd_rec_buf(49)      current record (count + up to 24 pairs)
;;   snd_music_idle(1)    idle frames remaining
;;   snd_music_run(1)     nonzero = music playing
;;   snd_music_loop(1)    header flags bit0
;;   snd_divert_base(1)   SFX-stolen voice reg base 0/7/14; $FF = none
;;   snd_loop_guard(1)    anti-hang: one loop seek per frame max
;;
;; Record grammar handled here (one record per frame):
;;   $00-$18  n; then n × (reg_index 0-24, value)
;;   $81-$FE  ($80|k) k idle frames
;;   $FF      end of track → loop (snd_music_loop) or stop
;;
;; Every SID write goes through snd_sid_write: shadow first, then chip,
;; skipping the chip for registers of the SFX-diverted voice (§7.3).
;; -------------------------------------------------------------------------

SID_BASE = $D400

;; SND_NO_FORMAT_A_MUSIC: the cart driver plays music in Format B
;; (fmtb_core.s) and defines this to drop the Format A music advance;
;; the SID write/shadow routines below stay shared.
.ifndef SND_NO_FORMAT_A_MUSIC
;; ---- snd_music_advance ------------------------------------------------
;; Advance the music stream by one frame. Caller has already checked
;; running/paused. Clobbers A/X/Y.
snd_music_advance:
        lda     snd_music_idle
        beq     @fetch_frame
        dec     snd_music_idle
        rts
@fetch_frame:
        lda     #0
        sta     snd_loop_guard
@fetch:
        jsr     snd_fetch_record
        lda     snd_rec_buf
        cmp     #$FF
        beq     @end
        cmp     #$81
        bcs     @idle
        ;; write record: A = count (0..24)
        sta     snd_zp_tmp
        ldx     #1
@wloop:
        lda     snd_zp_tmp
        beq     @done
        dec     snd_zp_tmp
        ldy     snd_rec_buf,x       ; reg index
        inx
        lda     snd_rec_buf,x       ; value
        inx
        jsr     snd_sid_write
        jmp     @wloop
@done:
        rts
@idle:
        and     #$7F                ; k = 1..126; this frame is the first
        sec
        sbc     #1
        sta     snd_music_idle
        rts
@end:
        lda     snd_music_loop
        beq     @stop
        lda     snd_loop_guard      ; a loop that refetches $FF would spin
        bne     @stop
        inc     snd_loop_guard
        jsr     snd_stream_seek_loop
        jmp     @fetch
@stop:
        lda     #0
        sta     snd_music_run
        ;; fall through: silence the music voices

.endif ; SND_NO_FORMAT_A_MUSIC

;; ---- snd_music_gate_off -----------------------------------------------
;; Clear the gate bit of all three voice control registers via the
;; shadow (pause / one-shot end). Clobbers A/Y.
snd_music_gate_off:
        ldy     #$04
        jsr     @off
        ldy     #$0B
        jsr     @off
        ldy     #$12
@off:
        lda     snd_sid_shadow,y
        and     #$FE
        jmp     snd_sid_write       ; tail call; 3rd entry returns to caller

;; ---- snd_sid_write ----------------------------------------------------
;; Y = SID register index 0-24, A = value.
;; Always stores to the shadow; stores to the chip unless the register
;; belongs to the SFX-diverted voice (music keeps advancing, hardware
;; writes for that voice are masked until handback — §7.3). Registers
;; 21-24 (filter/volume) are music-owned and always hit the chip.
;; Preserves X and Y; returns A = value.
snd_sid_write:
        sta     snd_sid_shadow,y
        cpy     #21
        bcs     @hw                 ; global regs
        sta     snd_zp_val
        lda     snd_divert_base
        bmi     @undiverted         ; $FF = no SFX steal active
        tya
        sec
        sbc     snd_divert_base
        cmp     #7
        bcc     @skip               ; reg belongs to the stolen voice
@undiverted:
        lda     snd_zp_val
@hw:
        sta     SID_BASE,y
        rts
@skip:
        lda     snd_zp_val
        rts

;; ---- snd_shadow_replay ------------------------------------------------
;; Replay all 25 shadow bytes to the chip (pause→resume restore, §6.5).
;; Goes through snd_sid_write so an active diversion is respected.
;; Clobbers A/Y.
snd_shadow_replay:
        ldy     #0
@lp:
        lda     snd_sid_shadow,y
        jsr     snd_sid_write
        iny
        cpy     #25
        bcc     @lp
        rts
