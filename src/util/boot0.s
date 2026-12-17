; BOOT0 — first code at $4000, ahead of the cc65 crt0 (STARTUP segment).
; ef_startup's ram_loader ends with `jmp $4000`, which lands HERE.
;
; Purpose (high-RAM reclaim, docs/archive/plan_highram_reclaim.md): the cc65 crt0
; that follows is post-link patched (Makefile, ORA #$06 -> #$05) to run
; zerobss/constructors/main() with $01=$35 — KERNAL banked OUT, because
; cc65 BSS lives at $E000 (c64_4000.cfg HIRAM).  With KERNAL out, the CPU
; fetches NMI/IRQ vectors from RAM $FFFA/$FFFE, which is power-on garbage
; this early — and the RESTORE key is a raw NMI that cannot be masked.
; Park both vectors on an RTI byte planted at $FFF9 BEFORE the crt0 drops
; HIRAM.  We still run at $01=$36 here (set by ef_startup), but writes to
; $E000-$FFFF always punch through the mapped KERNAL to the RAM beneath.
; snd_irq_install (main()) later repoints both vectors at the real
; handlers ($FFFE -> snd_irq_ram_entry, $FFFA -> snd_nmi_rti).
;
; This cannot live in ef_startup's ram_loader: that blob is copied to
; $0200 and anything past $0313 is destroyed by its own KERNAL RESTOR
; call (RESTOR rewrites $0314-$0333 inside the live copy — the
; JAM-at-$031D postmortem).
;
; NO jmp at the end: BOOT0 is allocated immediately before STARTUP in the
; MAIN memory area (segment order in c64_4000.cfg), so execution falls
; straight through into the crt0.


.segment "BOOT0"

        lda #$40        ; RTI opcode
        sta $FFF9
        lda #$F9
        sta $FFFA       ; NMI vector lo -> $FFF9
        sta $FFFE       ; IRQ vector lo -> $FFF9
        lda #$FF
        sta $FFFB       ; NMI vector hi
        sta $FFFF       ; IRQ vector hi

        ; ---- Pull the HITAIL image from cart (high-RAM step 2) --------
        ; RODATA+DATA+HICODE run at $E000 (c64_4000.cfg HITAIL); build_crt.py
        ; parked their bytes at Bank 0 ROMH offset 0 (the boot bank's
        ; unused head — never packer-managed).  $01 is still $36 here:
        ; HIRAM=1 makes 16K-mode ROMH visible at $A000 (PLA config 30 —
        ; no LORAM needed for ROMH), and the $E000+ stores punch through
        ; the mapped KERNAL to the RAM beneath.  No IRQ source is armed
        ; and the I flag is set, so the brief cart-on window is atomic.
        ; ZP $FB-$FE are the same boot-scratch pointers ef_startup used.
        lda #$00
        sta $DE00       ; bank 0
        lda #$07
        sta $DE02       ; 16K mode -> ROMH at $A000
        lda #$00
        sta $FB
        sta $FD
        lda #$A0
        sta $FC         ; src = $A000 (bank 0 ROMH offset 0)
        lda #$E0
        sta $FE         ; dst = $E000 (HITAIL run address)
        ldx #$18        ; the HEAD only: 24 pages = 6 KB.  Bank 0 ROMH
        ldy #0          ; $1800-$1AFF is the EasyFlash EAPI slot, which VICE
                        ; and EasyProg overwrite whatever the .crt holds, so
                        ; the rest of HITAIL ($F800+) comes from bank 4 ROML
                        ; via util/hitail_tail.s, called from main() —
                        ; build_crt.py HITAIL_HEAD / HITAIL_TAIL_*.  (Until
                        ; 2026-10-30 this was #>__HITAIL_SIZE__, which only
                        ; worked while HITAIL stayed <= 6 KB.)
                        ; 2026-09-12: 14 -> 16 when BSS vacated $EE00 for
                        ; $F800, then 16 -> 18 when DLG_DYN_TEXT vacated
                        ; $F000 for $FE00, then 18 -> 20 (2026-10-02) when
                        ; the VMTRACE ring shrank to $F400-$F7FF.  Ceiling
                        ; is 20 whenever the ring exists ($F400); only a
                        ; DEBUG_STEP build without VMTRACE/ORPHANTRACE
                        ; links 24 (2026-10-15).
@ht:    lda ($FB),y
        sta ($FD),y
        iny
        bne @ht
        inc $FC
        inc $FE
        dex
        bne @ht
        lda #$04
        sta $DE02       ; cart off again (as ef_startup left it)

        ; fall through into the cc65 crt0 (STARTUP segment)
