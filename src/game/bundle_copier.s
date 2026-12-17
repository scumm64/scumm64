; =============================================================================
; Bundle copier installation routine
; Replaces two static const C arrays + for-loop copies with a single template
; + patching routine. Saves ~160 bytes of CODE+RODATA.
; =============================================================================

.export _install_bundle_copier

; install_bundle_copier(u8 use_romh)
; Copies copier template to $0340, then patches 3 bytes for ROML or ROMH mode.
; Input: A = use_romh (0=ROML, nonzero=ROMH)
; Clobbers: A, X, Y

_install_bundle_copier:
        tax                     ; save use_romh in X
        ldy #59                 ; 60 bytes to copy
@loop:  lda copier_tmpl,y
        sta $0340,y
        dey
        bpl @loop

        ; Patch mode-specific bytes
        cpx #0
        beq @roml

        ; ROMH: 16K mode, src=$A000, 8 pages max ($0C20-$141F).  Max
        ; non-script bundle is room 053 (1091 B, 5 pages).  See the STACK /
        ; BSS2 MEMORY blocks in c64_4000.cfg for what lies above $1420.
        ;
        ; LOCKED at 8 pages: the F2′ slot 8-15 metadata block lives at
        ; $1540-$1697 (see vm_slot_helpers.s slot_base_*).  Raising the cap
        ; would extend the bundle past $141F into our metadata.  Don't
        ; raise without first relocating slot 8-15 state out of this
        ; range.
        lda #$07                ; 16K mode
        sta $0340+13
        lda #$A0                ; src hi = ROMH
        sta $0340+22
        lda #$08                ; 8 pages default (was 17 pre-streaming)
        sta $0340+34
        rts

@roml:  ; ROML: 8K mode, src=$9D00, 3 pages
        lda #$06                ; 8K mode
        sta $0340+13
        lda #$9D                ; src hi = $9D (ROML + $1D00)
        sta $0340+22
        lda #$03                ; 3 pages
        sta $0340+34
        rts

; Template: default values are for ROMH (most common path)
; Offsets that differ between ROML/ROMH:
;   13: EF mode ($06=8K, $07=16K)
;   22: src hi ($9D=ROML, $A0=ROMH)
;   34: page count ($03=ROML, $08=ROMH max — was $11 before streaming reclaim)
; Offset 8: bank number — patched separately by C code via POKE($0348, bank)
copier_tmpl:
        .byte $A5, $01          ; LDA $01
        .byte $48               ; PHA
        .byte $A9, $37          ; LDA #$37
        .byte $85, $01          ; STA $01
        .byte $A9, $00          ; LDA #$00 (bank - patched at offset 8)
        .byte $8D, $00, $DE     ; STA $DE00
        .byte $A9, $07          ; LDA #$07 (EF mode - patched at offset 13)
        .byte $8D, $02, $DE     ; STA $DE02
        .byte $A9, $00          ; src lo = 0
        .byte $85, $FB          ; STA $FB
        .byte $A9, $A0          ; src hi (patched at offset 22)
        .byte $85, $FC          ; STA $FC
        .byte $A9, $20          ; dst lo = $20
        .byte $85, $FD          ; STA $FD
        .byte $A9, $0C          ; dst hi = $0C
        .byte $85, $FE          ; STA $FE
        .byte $A2, $08          ; LDX #pages (patched at offset 34; default 8)
        .byte $A0, $00          ; LDY #0
        .byte $B1, $FB          ; LDA ($FB),Y   ; byte loop
        .byte $91, $FD          ; STA ($FD),Y
        .byte $C8               ; INY
        .byte $D0, $F9          ; BNE byte_loop
        .byte $E6, $FC          ; INC src hi
        .byte $E6, $FE          ; INC dst hi
        .byte $CA               ; DEX
        .byte $D0, $F0          ; BNE page_loop
        .byte $A9, $04          ; LDA #$04
        .byte $8D, $02, $DE     ; STA $DE02
        .byte $68               ; PLA
        .byte $85, $01          ; STA $01
        .byte $60               ; RTS
