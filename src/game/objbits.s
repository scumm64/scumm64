; objbits.s — MAIN half of the whole-game object-state bitset
; ============================================================
; docs/object_state_bits.md.  The bitset lives at OBJBITS_ADDR, a fixed block
; carved off the top of HIRAM (tools/build/gen_game_limits.py; game.json
; limits.object_state_bits): MAIN-only RAM under the KERNAL.  The logic —
; room-exit sync and entry seed — is in Bank 18 (rom/objbits_rom.s) to keep
; MAIN small; ROM code cannot see this RAM while the cart is mapped, so it
; reaches it through objbits_io below (build_crt.py patches the address into
; Bank 18's _objbits_io_jmp).  Saved as SAV_VERSION 10 through a low staging
; copy (saveload.s); zeroed at boot (vm_fetch.s boot_seed).
; ============================================================

.include "game_limits.inc"

.if OBJBITS_BYTES

.export objbits_io

; LOWCODE ($4000-$7FFF): RAM in every $01 state and outside the cart window,
; so a Bank 18 caller can run it with its own bank mapped.
.segment "LOWCODE"

; ---- objbits_io: bits[X] = (bits[X] AND Y) OR A; returns the new byte in A.
; Read = A 0, Y $FF.  Called from Bank 18 with $01 = $37: drops to $35, masked,
; for the access (HIRAM visible, cart and KERNAL out — this code is in RAM)
; and restores the caller's $01.  Preserves X; clobbers Y.  Self-modifying
; (the AND/OR immediates), so it needs no scratch RAM.
objbits_io:
        sta @or+1
        sty @and+1
        php                     ; the VM's setState path can get here too
        sei
        ldy $01
        lda #$35
        sta $01
        lda OBJBITS_ADDR,x
@and:   and #$FF
@or:    ora #$00
        sta OBJBITS_ADDR,x
        sty $01
        plp
        rts

.endif
