;; -------------------------------------------------------------------------
;; Host Format B test/preview PSID
;;
;; Its play routine IS the cart driver's Format B core
;; (src/snd/fmtb_core.s, .include'd).  tools/audio/sid/build_fmtb_psid.py
;; generates fmtb_track.s (FMTB_TRACK: the encoded track) and links this
;; into a PSID; tools/audio/formatb.py --psid-check runs it under py65 and
;; requires its SID writes == decode_track().  The curator previews
;; through it, so what you hear is what the cart plays.
;;
;; $1000 jmp init / $1003 jmp play
;; -------------------------------------------------------------------------

.segment "ENTRY"
        jmp     init
        jmp     play

.zeropage
snd_zp_ptr:       .res 2
snd_zp_tmp:       .res 1
snd_zp_val:       .res 1

.segment "SNDSTATE"
snd_sid_shadow:   .res 25
snd_music_run:    .res 1
snd_music_loop:   .res 1
snd_divert_base:  .res 1
fmtb_base:        .res 2
fmtb_ptrl:        .res 3
fmtb_ptrh:        .res 3
fmtb_retl:        .res 3
fmtb_reth:        .res 3
fmtb_left:        .res 3
fmtb_wait:        .res 3
fmtb_inst:        .res 3
fmtb_wf:          .res 3
fmtb_note:        .res 3
fmtb_arpa:        .res 3
fmtb_arpb:        .res 3

SND_NO_FORMAT_A_MUSIC = 1
SND_MOD = 1                         ; the host always can; a cart only when its tracks do

.code
.include "sid_stream_core.s"

;; host fetch: the track is plain RAM
fmtb_read:
        lda     (snd_zp_ptr),y
        rts

.include "fmtb_core.s"

init:   ldy     #24                 ; shadow only: no SID writes outside
        lda     #0                  ; the core, so a capture is exactly
@clr:   sta     snd_sid_shadow,y    ; what the cart driver would write
        dey
        bpl     @clr
        sta     snd_music_run
        lda     #$FF
        sta     snd_divert_base     ; no SFX steal on the host
        lda     #<FMTB_TRACK
        sta     fmtb_base
        lda     #>FMTB_TRACK
        sta     fmtb_base+1
        jmp     fmtb_start

play:   lda     snd_music_run
        beq     :+
        jmp     fmtb_frame
:       rts

.include "fmtb_track.s"
