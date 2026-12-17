;; -------------------------------------------------------------------------
;; Host round-trip test player
;;
;; A minimal PSID whose play routine is THE SAME stream-advance core the
;; cart driver uses (src/snd/sid_stream_core.s, .include'd below). Built
;; by tools/audio/sid/build_stream_player.py, which embeds a .sidstream body
;; and generates tune_stream.s (STREAM_DATA / STREAM_LOOP /
;; STREAM_LOOP_FLAG).
;;
;; $1000 jmp init / $1003 jmp play  (PSID header points here)
;; -------------------------------------------------------------------------

.segment "ENTRY"

init_jmp:
        jmp     init
play_jmp:
        jmp     play

;; State the core requires (declared host-side; the cart build uses the
;; fixed EasyFlash-RAM equates in src/snd/snd_state.inc instead).
;; Declared BEFORE the core include so ca65 emits true zp addressing.
.zeropage
snd_zp_ptr:       .res 2     ; stream read pointer
snd_zp_tmp:       .res 1
snd_zp_val:       .res 1

.segment "SNDSTATE"
snd_sid_shadow:   .res 25
snd_rec_buf:      .res 49
snd_music_idle:   .res 1
snd_music_run:    .res 1
snd_music_loop:   .res 1
snd_divert_base:  .res 1
snd_loop_guard:   .res 1
;; Host-side stream position (the cart driver adds a bank byte; that
;; part is fetch-impl state, not core state).
snd_music_ptr:    .res 2

.code
.include "sid_stream_core.s"

;; ---- init ----
init:
        ldy     #24
        lda     #0
@clr:
        sta     snd_sid_shadow,y    ; stream semantics: shadow starts zeroed
        sta     $D400,y
        dey
        bpl     @clr
        sta     snd_music_idle
        lda     #1
        sta     snd_music_run
        lda     #STREAM_LOOP_FLAG
        sta     snd_music_loop
        lda     #$FF
        sta     snd_divert_base     ; no SFX steal on the host
        lda     #<STREAM_DATA
        sta     snd_music_ptr
        lda     #>STREAM_DATA
        sta     snd_music_ptr+1
        rts

;; ---- play ----
play:
        lda     snd_music_run
        beq     @out
        jmp     snd_music_advance
@out:
        rts

;; ---- snd_fetch_record (host implementation) ----
;; Copy the next record into snd_rec_buf, advance snd_music_ptr.
;; Host streams never contain the $80 JUMP record (sid2stream never emits
;; it; only the cart packer inserts it) — treat one as end-of-track.
snd_fetch_record:
        lda     snd_music_ptr
        sta     snd_zp_ptr
        lda     snd_music_ptr+1
        sta     snd_zp_ptr+1
        ldy     #0
        lda     (snd_zp_ptr),y
        cmp     #$80
        bne     :+
        lda     #$FF
:       sta     snd_rec_buf
        cmp     #$81
        bcs     @len1               ; idle / $FF: 1-byte record
        ;; write record: A = n, length = 1 + 2n
        asl     a
        clc
        adc     #1
        sta     snd_zp_tmp
        ldy     #1
@cp:
        cpy     snd_zp_tmp
        bcs     @adv
        lda     (snd_zp_ptr),y
        sta     snd_rec_buf,y
        iny
        bne     @cp
@len1:
        lda     #1
        sta     snd_zp_tmp
@adv:
        lda     snd_zp_tmp
        clc
        adc     snd_music_ptr
        sta     snd_music_ptr
        bcc     :+
        inc     snd_music_ptr+1
:       rts

;; ---- snd_stream_seek_loop (host implementation) ----
snd_stream_seek_loop:
        lda     #<STREAM_LOOP
        sta     snd_music_ptr
        lda     #>STREAM_LOOP
        sta     snd_music_ptr+1
        rts

;; ---- generated tune data ----
.include "tune_stream.s"
