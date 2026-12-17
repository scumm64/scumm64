; ZX02 Decompressor for 6502 (ca65 syntax)
; Based on dmsc/zx02 zx02-optim.asm - 132 bytes, ~55 cycles/byte
; Compress with: zx02 input.bin output.zx2
;
; (c) 2022 DMSC - MIT license

.export _zx0_decompress
.export _zx0_decompress_raw
.importzp sp            ; cc65 software stack pointer (zero page)

; Zero page usage (8 bytes) - using $50-$57 to avoid conflicts with cc65
ZP              = $50
offset_hi       = ZP+0
zx0_src         = ZP+1
zx0_dst         = ZP+3
bitr            = ZP+5
pntr            = ZP+6

.segment "CODE"

;--------------------------------------------------
; void __fastcall__ zx0_decompress(const u8* src, u8* dst)
;
; cc65 __fastcall__ convention:
;   - Last arg (dst) in A/X: A=lo, X=hi
;   - First arg (src) on software stack: (sp),0=lo, (sp),1=hi

_zx0_decompress:
        ; Store destination pointer (A=lo, X=hi) - do this FIRST
        sta zx0_dst
        stx zx0_dst+1

        ; Get source from stack
        ldy #0
        lda (sp),y
        sta zx0_src
        iny
        lda (sp),y
        sta zx0_src+1

        ; Pop the src argument (fastcall: callee cleans stack args).
        ; BUG FIXED: this was missing — every C call to
        ; zx0_decompress(src, dst) leaked 2 cc65-stack bytes. (Currently
        ; latent: all live callers use the _raw entry, but the C entry
        ; must be balanced for any future caller.)
        clc
        lda sp
        adc #2
        sta sp
        bcc @sp_done
        inc sp+1
@sp_done:

;--------------------------------------------------
; void zx0_decompress_raw(void)
;
; Raw entry point: caller must set zx0_src ($51-$52) and zx0_dst ($53-$54)
; in zero page before calling. Does not access cc65 software stack.
; After return, zx0_src points past end of compressed stream.

_zx0_decompress_raw:
        ; Initialize
        lda #$00
        sta offset_hi
        lda #$80
        sta bitr
        lda #$ff
        sta pntr            ; offset lo = -1 (offset of 1)

        ldx #0
        ldy #0

; Decode literal: Copy next N bytes from compressed file
decode_literal:

        inx
        jsr get_elias

cop0:   lda (zx0_src),y
        inc zx0_src
        bne :+
        inc zx0_src+1
:       sta (zx0_dst),y
        inc zx0_dst
        bne :+
        inc zx0_dst+1
:       dex
        bne cop0

        asl bitr
        bcs new_offset

; Copy from last offset (repeat N bytes from last offset)
        inx
        jsr get_elias
copy_match:
        lda zx0_dst+1
        sbc offset_hi       ; C=0 from get_elias
        sta pntr+1

cop1:   ldy zx0_dst
        lda (pntr),y
        ldy #0
        sta (zx0_dst),y
        inc zx0_dst
        bne :+
        inc zx0_dst+1
        inc pntr+1
:       dex
        bne cop1

        asl bitr
        bcc decode_literal

; Copy from new offset
new_offset:
        ; Read elias code for high part of offset
        inx
        jsr get_elias
        beq done            ; Read 0 = end of data

        ; Decrease and divide by 2
        dex
        txa
        lsr a
        sta offset_hi

        ; Get low part of offset (literal 7 bits)
        lda (zx0_src),y
        inc zx0_src
        bne :+
        inc zx0_src+1
:
        ; Divide by 2
        ror a
        eor #$ff
        sta pntr

        ; Get copy length, start with bit already in carry
        ldx #1
        jsr elias_skip1

        inx
        bcc copy_match

; Read an elias-gamma interlaced code
elias_get:
        ; Read next data bit to result
        asl bitr
        rol a
        tax

get_elias:
        ; Get one bit
        asl bitr
        bne elias_skip1

        ; Read new byte from stream
        lda (zx0_src),y
        inc zx0_src
        bne :+
        inc zx0_src+1
:       rol a               ; C=1 from last bit
        sta bitr

elias_skip1:
        txa
        bcs elias_get
        ; Got ending bit, stop reading
done:
        rts
