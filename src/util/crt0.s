; SCUMM64 crt0 — replaces cc65's stock c64 crt0.
;
; util/boot0.s falls through into this STARTUP segment (c64_4000.cfg
; allocates BOOT0 immediately before STARTUP), with $01=$36 and I=1 as
; ef_startup left them.  The stock crt0 + callmain + condes cost 152 B of
; MAIN and 41 B of HITAIL for things this cart never uses:
;   * no constructors/destructors (__CONSTRUCTOR_COUNT__ = 0), so
;     initlib/donelib/condes are dead;
;   * main() is an endless loop, so the exit path (zero-page restore from
;     zpsave, mmusave/spsave, donelib) never runs;
;   * main(void) takes no argc/argv, so callmain is dead;
;   * the CHROUT $0E charset switch is overwritten by the engine's own
;     $D018 setup (game/obj_class.s).
; What remains: the cc65 software stack pointer and BSS clear.  sp = $1B00
; puts the C stack at $1A00-$1AFF, outside the cart-shadow window; it used
; to be set by a post-link
; byte patch of the stock crt0 in the Makefile.  zerobss writes cc65 BSS
; in HIRAM ($F800+) at $01=$36 — stores punch through the mapped KERNAL to
; the RAM beneath; main()'s first statement switches to $01=$35.

        .export   __STARTUP__ : absolute = 1    ; keeps c64.lib's crt0 out
        .import   zerobss, _main
        .importzp sp

.segment "STARTUP"

        lda     #$00
        sta     sp
        lda     #$1B
        sta     sp+1
        jsr     zerobss
        jmp     _main                   ; never returns
