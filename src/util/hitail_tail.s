; hitail_tail.s — copy the HITAIL image's TAIL ($F800 and up) from bank 3 ROMH.
;
; HITAIL (c64_4000.cfg: RODATA + DATA + HICODE, run at $E000) is loaded from
; the cart at boot.  Its first 6 KB come from bank 0 ROMH offset 0
; (util/boot0.s, 24 pages).  Bank 0 ROMH cannot feed more than that: the
; EasyFlash convention keeps the EAPI flash driver at bank 0 ROMH $1800-$1AFF
; ($B800), and both VICE (easyflash.c, on attach) and EasyProg (on flashing)
; write their own EAPI there whatever the .crt holds -- so bytes the build
; parks in that window are silently replaced at run time.  (Discovered
; when HITAIL grew to 6.5 KB and the last 89 B of HICODE came
; up as EAPI code.)  The remainder -- 512 B today -- is parked by build_crt.py
; in the top 512 B of bank 3 ROMH ($BE00-$BFFF; build_crt.py
; HITAIL_TAIL_OFF), above the ego costume region and outside the packer's
; harvest, and copied here.  (Bank 4 ROML's top until the proportional-text
; renderer needed it.)
;
; Runs once, from main(), right after the $01=$35 flip and before anything
; executes from HICODE: ROMH (16K mode) needs LORAM=1 and HIRAM=1 ($37), the $F800+
; stores punch through the mapped KERNAL to the RAM beneath, and the cart is
; turned back off and $01 restored on exit.  No IRQ source is armed yet
; (boot0 parked the RAM vectors on an RTI) and the sei/plp pair makes it
; atomic anyway.  LOWCODE: it must sit below $8000, since the cart's ROML and
; ROMH are mapped over $8000-$BFFF while it runs.
;
; Page count = (__HITAIL_SIZE__ - $1800) / 256: 2 in a 6.5 KB build, 0 in a
; trace build (HITAIL_CAP $1800), where this returns at once.  The 512 B
; window in bank 3 is exactly those 2 pages; a bigger HITAIL needs a lower
; HITAIL_TAIL_OFF in build_crt.py and a matching HITAIL_TAIL_SRC here.

.export _hitail_tail_copy
.import __HITAIL_SIZE__

HITAIL_HEAD      = $1800        ; what boot0.s copies from bank 0 ROMH
HITAIL_TAIL_BANK = 3            ; build_crt.py HITAIL_TAIL_BANK
HITAIL_TAIL_SRC_HI = $BE        ; page of bank 3 ROMH offset $1E00 (build_crt.py
                                ; HITAIL_TAIL_OFF); a page, not a $BE00 equate, so the
                                ; RAM alias gate in check_mem_collisions.py ignores it
HITAIL_TAIL_DST_HI = >($E000 + HITAIL_HEAD)
EF_BANK          = $DE00
EF_MODE          = $DE02

.segment "LOWCODE"

_hitail_tail_copy:
        ldx     #>(__HITAIL_SIZE__ - HITAIL_HEAD)
        beq     @done                   ; no tail in this build
        php
        sei
        lda     #$37
        sta     $01                     ; LORAM+HIRAM: ROML/ROMH visible
        lda     #HITAIL_TAIL_BANK
        sta     EF_BANK
        lda     #$07
        sta     EF_MODE                 ; 16K mode: ROMH at $A000
        lda     #0
        sta     $FB
        sta     $FD
        lda     #HITAIL_TAIL_SRC_HI
        sta     $FC
        lda     #HITAIL_TAIL_DST_HI
        sta     $FE
        ldy     #0
@page:  lda     ($FB),y
        sta     ($FD),y
        iny
        bne     @page
        inc     $FC
        inc     $FE
        dex
        bne     @page
        lda     #$04
        sta     EF_MODE                 ; cart off again
        lda     #0
        sta     EF_BANK                 ; bank 0, as the shadows seeded next expect
        lda     #$35
        sta     $01
        plp
@done:  rts
