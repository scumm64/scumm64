; dlg_petscii.s — ASCII -> PETSCII shifts: dialogue option text (HICODE) and
; the speech path's in-place shift of ROM-fetched messages (CODE, below)
; ============================================================
; Message pools ship ASCII (build_room.py keeps them that way; the speech
; path shifts at display time — ascii_to_petscii_if_rom below).  The
; bmptext font is PETSCII-indexed, so an unshifted 'A' ($41) lands in
; font_lower: every capital in the dialogue option list drew lowercase,
; while the same line spoken by ego came out right.
;
; Only A-Z needs shifting.  get_font_ptr_asm already routes ASCII lowercase
; (97-122) to font_lower(c-97) — the same glyphs PETSCII lowercase (65-90)
; reaches via font_lower(c-65) — so leaving $61-$7A alone renders
; identically AND makes this pass idempotent.  The option list needs that:
; it repaints on every scroll click, and the DLG_DYN_TEXT slots persist
; across repaints, so a non-idempotent shift would walk lowercase up into
; capitals on the second draw.  Idempotence also means we never consume
; DLG_SOURCE_BANK the way the speech path does — the options still to be
; fetched route on it.
;
; SPACE: hand-ASM, and in HICODE beside its only caller (ui_core.c's
; dialogue-option cluster).  The cc65 expansion of the same loop overflowed
; HITAIL by 35 bytes; this is a third of its size.  HICODE-eligible for the
; same reasons as that cluster: cold (once per option per repaint) and
; never reached from bank-17/18 ROM code or an IRQ handler.  See the
; eligibility rules in c64_4000.cfg.
;
; void __fastcall__ dlg_text_to_petscii(const char* s)
; cc65 __fastcall__: pointer arrives in A (lo) / X (hi).

.export _dlg_text_to_petscii
.export _ascii_to_petscii_if_rom

; ZP scratch: $22/$23, the BASIC-workspace slot sprite_rom.s and
; romcall_asm.s use.  NOT $FB-$FE — $FB carries the caller's EasyFlash bank
; across the $02AB rom_blob trampoline, and dlg_opt_text calls straight back
; into ROM (fetch_dialogue_message) for the next option, so leaving $FB
; scribbled here would restore a bogus bank and JAM the cart.  cc65's own
; runtime owns $02-$1B, so $22/$23 is the documented safe pair; nothing holds
; it across this leaf, which calls nothing.
ZP_PTR = $22

.segment "HICODE"

_dlg_text_to_petscii:
        sta ZP_PTR
        stx ZP_PTR+1
        ora ZP_PTR+1            ; NULL pointer -> nothing to do
        beq @done
        ldy #0
@loop:  lda (ZP_PTR),y
        beq @done               ; NUL terminator
        cmp #$41                ; < 'A' -> leave alone
        bcc @next
        cmp #$5B                ; > 'Z' -> leave alone (incl. $61-$7A, which
        bcs @next               ;          the font already renders lowercase)
        ora #$80                ; $41-$5A -> $C1-$DA (PETSCII uppercase)
        sta (ZP_PTR),y
@next:  iny
        bne @loop
        inc ZP_PTR+1            ; strings are short, but keep the page cross
        beq @done               ; honest rather than assuming <256 bytes
        bne @loop
@done:  rts

; ----------------------------------------------------------------------------
; void __fastcall__ ascii_to_petscii_if_rom(const char* msg)
; In-place ASCII->PETSCII conversion for ROM-fetched messages (the speech
; path).  Triggered by DLG_SOURCE_BANK ($1DA8) being non-zero -- the
; message-fetch helpers set it when the string came from a ROM bank.  Once
; consumed, $1DA8 is cleared so a second display of the same buffer does not
; re-shift the already-shifted bytes.  Unlike dlg_text_to_petscii above this
; also shifts $61-$7A down to PETSCII lowercase ($41-$5A), so it is NOT
; idempotent -- hence the consume.
;
; Hand-asm to save MAIN space.  Same $22/$23 scratch
; as above, same reasoning: a leaf that calls nothing.  Messages are at most
; MSG_BUFFER_SIZE (164) bytes, so Y never wraps; the bne is the guard.
; ----------------------------------------------------------------------------
DLG_SOURCE_BANK = $1DA8

.segment "CODE"

_ascii_to_petscii_if_rom:
        ldy DLG_SOURCE_BANK
        beq @done               ; not a ROM-fetched message: leave it, keep the flag
        sta ZP_PTR
        stx ZP_PTR+1
        ldy #0
@loop:  lda (ZP_PTR),y
        beq @end                ; NUL terminator
        cmp #$41                ; < 'A' -> leave alone
        bcc @next
        cmp #$5B
        bcc @upper              ; $41-$5A
        cmp #$61                ; < 'a' -> leave alone
        bcc @next
        cmp #$7B                ; > 'z' -> leave alone
        bcs @next
        sbc #$1F                ; C=0 here, so A - $1F - 1 = A - $20: $61-$7A -> $41-$5A
        sta (ZP_PTR),y
        bne @next               ; always (result >= $41)
@upper: ora #$80                ; $41-$5A -> $C1-$DA (PETSCII uppercase)
        sta (ZP_PTR),y
@next:  iny
        bne @loop
@end:   lda #0
        sta DLG_SOURCE_BANK     ; consumed
@done:  rts
