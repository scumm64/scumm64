; pause_f5.s — direct keyboard-matrix scan of the F5 key
; ============================================================
; KERNAL GETIN is dead in SCUMM64 (all CIA/VIC IRQ sources masked, so the
; KERNAL keyboard scan never runs), and cia_init leaves CIA1 DDRA=$80 /
; PRA=$7F (only column 7 driven, for the SPACE skip key).  F5 sits at
; column 0 / row bit 6, so this helper briefly widens DDRA to drive
; column 0, samples $DC01, and restores the DDRA=$80 / PRA=$7F idle
; state.  The transient drive of PA0-PA6 against a held joystick on
; port 2 is the same electrical situation as every stock-KERNAL
; keyboard scan — harmless.
;
; u8 pm_f5_down(void) — returns 1 while F5 is held, else 0.

.export _pm_f5_down

CIA1_PRA  = $DC00
CIA1_PRB  = $DC01
CIA1_DDRA = $DC02

; SPACE: lives in HICODE (the $E000 high-RAM image, c64_4000.cfg), not
; MAIN — cold, and called only from pause_menu.c, which is in HICODE
; too.  See the HICODE eligibility rules in c64_4000.cfg.
.segment "HICODE"

_pm_f5_down:
        ;; SEI across the scan.  While DDRA is
        ;; $FF the PA lines are OUTPUTS, so a read of $DC00 returns the output
        ;; latch ($FE / $7F) instead of the joystick — both have bit 4 high,
        ;; i.e. "fire released".  The raster IRQ latches the fire EDGE from
        ;; that same port, so an IRQ landing inside this ~20-cycle window
        ;; while the button is genuinely held would clear INPUT_FIRE_PREV and
        ;; manufacture a duplicate click on the next fire.  This runs once per
        ;; pass, so clearing the latch here instead would swallow every real
        ;; click; blocking the IRQ for 20 cycles just delays it and the
        ;; handler re-arms itself.
        php
        sei
        lda #$FF
        sta CIA1_DDRA           ; all columns output
        lda #$FE
        sta CIA1_PRA            ; drive column 0 low (others high)
        lda CIA1_PRB
        and #$40                ; row bit 6 = F5 (0 when pressed)
        tay
        lda #$7F
        sta CIA1_PRA            ; restore idle pattern (column 7 low)
        lda #$80
        sta CIA1_DDRA           ; restore DDRA (only bit 7 output)
        plp                     ; restore the caller's I flag (see the SEI)
        ldx #0
        tya
        bne @up
        lda #1
        rts
@up:    lda #0
        rts
