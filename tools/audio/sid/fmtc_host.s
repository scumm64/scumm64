;; Host test image for src/snd/fmtc_core.s: driven by tools/tests/test_fmtc_core.py
;; under py65, as the Format B core is by formatb.player_check.
;;   $2000 jmp fc_reset   $2003 jmp fc_frame   $2006 jmp fc_command
;;   song table at SONGS: up to 8 x (id, address lo, address hi), id 0 ends it

FMTC = 1
FMTC_HOST = 1

.zeropage
snd_zp_ptr:     .res 2
snd_zp_tmp:     .res 1

.segment "ENTRY"
        jmp     fc_reset
        jmp     fc_frame
        jmp     fc_command
SONGS:  .res    24, 0

.segment "STATE"
snd_sid_shadow: .res 25
fmtb_bank:      .res 1
fmtb_base:      .res 2

.code
.include "fmtc_state.inc"

fmtb_read:
        lda     (snd_zp_ptr),y
        rts

snd_sid_write:
        sta     snd_sid_shadow,y
        sta     $D400,y
        rts

fc_lookup:
        ldx     #0
@next:  ldy     SONGS,x
        beq     @none
        cmp     SONGS,x
        beq     @hit
        inx
        inx
        inx
        cpx     #24
        bcc     @next
@none:  sec
        rts
@hit:   ldy     SONGS+2,x
        lda     SONGS+1,x
        tax
        lda     #1                  ; bank
        clc
        rts

.include "fmtc_core.s"
