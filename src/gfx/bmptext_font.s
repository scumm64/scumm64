; SCUMM64 Bmptext Font Pointer Helper
; Resolves font addresses at link time (avoids cc65 runtime address-of issue)
;
; The C code calls get_font_ptr_asm(char_code) which:
; 1. Computes pointer to font data
; 2. Copies 8 bytes of font data to temp buffer at FONT_TMP
; This avoids any complex pointer operations in C code running from ROM.

.export _get_font_ptr_asm
.export _read_string_byte
.export _write_font_to_bitmap
.export _setup_string_ptr

; Import the font arrays from C (they're in RODATA)
.import _font_basic
.import _font_upper
.import _font_lower
.include "game_limits.inc"      ; PRINT_CAPTURE_ADDR

; Fixed RAM location for font pointer (2 bytes) - for debugging
; NOTE: Moved from $CF0C-$CF0D to avoid conflict with MASK_ACTIVE
; NOTE: Moved from $CF9B-$CF9C to avoid conflict with verb_state array at $CF95-$CF9F
; NOTE: Moved from $C00B-$C00C to avoid conflict with mask buffer at $C000-$CBFF
FONT_PTR_LO = $09CB
FONT_PTR_HI = $09CC

; Zero page pointer for indirect addressing during copy
; Use $FB/$FC which is safe scratch area on C64
ZP_FONT_PTR = $FB

; Temp buffer for 8 bytes of font data
; NOTE: Moved from $CF80 to $CFB3 to avoid conflict with WalkState!
; WalkState uses $CF74-$CF8E (waypoint_y at $CF80, final_x at $CF82, final_y at $CF84)
FONT_TMP = $CFB3

.segment "CODE"

; void __fastcall__ get_font_ptr_asm(u8 c)
; Input: A = character code (via __fastcall__)
; Output: Font data copied to FONT_TMP[0..7], pointer stored at FONT_PTR_LO/HI
;
; Character ranges (PETSCII encoding from cc65):
;   cc65 encodes: uppercase A-Z as 193-218 (bit 7 set)
;                 lowercase a-z as 65-90 (same as ASCII uppercase!)
;                 symbols 32-63 as 32-63
;
;   So we check bit 7 first:
;   - Bit 7 SET + (65-90 after mask) = uppercase → font_upper
;   - Bit 7 CLEAR + 65-90 = PETSCII lowercase → font_lower
;   - Bit 7 CLEAR + 97-122 = ASCII lowercase (compatibility) → font_lower
;   - 32-63 = basic symbols → font_basic

_get_font_ptr_asm:
        ; Save original to check bit 7
        tax                     ; X = original char

        ; Check if bit 7 is set (PETSCII uppercase)
        and #$80
        beq @check_petscii_lower  ; Bit 7 clear - check for PETSCII lowercase

        ; Bit 7 is SET - this is PETSCII uppercase (193-218)
        txa                     ; Restore original
        and #$7F                ; Mask off bit 7 to get 65-90
        ; Verify it's in range 65-90
        cmp #65
        bcc @upper_to_space
        cmp #91
        bcs @upper_to_space
        ; Map to font_upper: offset = (c - 65) * 8
        sec
        sbc #65
        asl a           ; * 2
        asl a           ; * 4
        asl a           ; * 8
        ; Add to font_upper base
        clc
        adc #<_font_upper
        sta FONT_PTR_LO
        lda #>_font_upper
        adc #0          ; Add carry
        sta FONT_PTR_HI
        jmp @copy_font

@upper_to_space:
        jmp @use_space

@check_petscii_lower:
        ; Bit 7 was CLEAR
        txa                     ; Restore original (no bit 7)

        ; Check for PETSCII lowercase (65-90, bit 7 clear)
        cmp #65
        bcc @check_basic        ; < 65, check for basic symbols
        cmp #91
        bcs @check_ascii_lower  ; >= 91, check for ASCII lowercase

        ; This is PETSCII lowercase (65-90 with bit 7 clear)
        ; Map to font_lower: offset = (c - 65) * 8
        sec
        sbc #65
        asl a           ; * 2
        asl a           ; * 4
        asl a           ; * 8
        ; Add to font_lower base
        clc
        adc #<_font_lower
        sta FONT_PTR_LO
        lda #>_font_lower
        adc #0          ; Add carry
        sta FONT_PTR_HI
        jmp @copy_font

@check_ascii_lower:
        ; Check for ^ (caret) character used as up-arrow in inventory
        cmp #94
        bne @not_caret
        ; Point to caret glyph (up-arrow, mirror of lowercase v)
        lda #<font_caret
        sta FONT_PTR_LO
        lda #>font_caret
        sta FONT_PTR_HI
        jmp @copy_font
@not_caret:
        ; Check for ASCII lowercase (97-122) - for compatibility
        cmp #97
        bcc @use_space          ; 91-96 (except 94) are special chars, use space
        cmp #123
        bcs @use_space          ; >= 123, use space

        ; ASCII lowercase: offset = (c - 97) * 8
        sec
        sbc #97
        asl a           ; * 2
        asl a           ; * 4
        asl a           ; * 8
        ; Add to font_lower base
        clc
        adc #<_font_lower
        sta FONT_PTR_LO
        lda #>_font_lower
        adc #0          ; Add carry
        sta FONT_PTR_HI
        jmp @copy_font

@check_basic:
        ; Check for basic chars 32-63
        cmp #32
        bcc @use_space
        cmp #64
        bcs @use_space

        ; Basic: offset = (c - 32) * 8
        sec
        sbc #32
        asl a           ; * 2
        asl a           ; * 4
        asl a           ; * 8

        ; Add to font_basic base
        clc
        adc #<_font_basic
        sta FONT_PTR_LO
        lda #>_font_basic
        adc #0          ; Add carry
        sta FONT_PTR_HI
        jmp @copy_font

@use_space:
        ; Default: point to space (font_basic[0])
        lda #<_font_basic
        sta FONT_PTR_LO
        lda #>_font_basic
        sta FONT_PTR_HI
        ; Fall through to copy_font

@copy_font:
        ; Copy font pointer to zero page for indirect addressing
        lda FONT_PTR_LO
        sta ZP_FONT_PTR
        lda FONT_PTR_HI
        sta ZP_FONT_PTR+1

        ; Copy 8 bytes from (ZP_FONT_PTR) to FONT_TMP
        ; Use Y as index
        ldy #0
@copy_loop:
        lda (ZP_FONT_PTR),y
        sta FONT_TMP,y
        iny
        cpy #8
        bne @copy_loop
        rts

; ============================================================================
; Set up string pointer from BT_STR_LO/HI at $09C1-$09C2
; NOTE: Moved from $CF11-$CF12 to avoid conflict with ACTOR_DRAW_* at $CF10-$CF17
; NOTE: Moved from $CF93-$CF94 to avoid conflict with verb_state at $CF95-$CF9F
; NOTE: Moved from $C001-$C002 to avoid conflict with mask buffer at $C000-$CBFF
; Copies values to ZP string pointer $A5-$A6
; ============================================================================
BT_STR_LO = $09C1
BT_STR_HI = $09C2

_setup_string_ptr:
        ; Copy BT_STR to ZP
        lda BT_STR_LO
        sta ZP_STR_PTR
        lda BT_STR_HI
        sta ZP_STR_PTR+1
        rts

; ============================================================================
; Read a byte from the string pointer
; Input: String pointer at $A5-$A6 (ZP)
; Output: A = byte read, X = 0 (high byte of fastcall return)
; ============================================================================
ZP_STR_PTR = $A5

; u8 __fastcall__ read_string_byte(void)
; Reads byte at (ZP_STR_PTR),Y and increments pointer
; Returns the byte in A (fastcall return value)
_read_string_byte:
        ; Read byte from ZP string pointer (don't increment - C code handles that via BT_STR)
        ldy #0
        lda (ZP_STR_PTR),y
        ldx #0          ; High byte of return is 0
        rts

; ============================================================================
; Set up bitmap pointer from BT_BMP_LO/HI at $09C3-$09C4
; NOTE: Moved from $CF13-$CF14 to avoid conflict with ACTOR_DRAW_* at $CF10-$CF17
; NOTE: Moved from $CF95-$CF96 to avoid conflict with verb_state at $CF95-$CF9F
; NOTE: Moved from $C003-$C004 to avoid conflict with mask buffer at $C000-$CBFF
; Copies values to ZP bitmap pointer $A7-$A8, adding $20 to high byte
; ============================================================================
BT_BMP_LO_ADDR = $09C3
BT_BMP_HI_ADDR = $09C4

.export _setup_bitmap_ptr

_setup_bitmap_ptr:
        ; Copy BT_BMP to ZP, add $20 to high byte for bitmap base
        lda BT_BMP_LO_ADDR
        sta ZP_BMP_PTR
        lda BT_BMP_HI_ADDR
        clc
        adc #$20        ; Add bitmap base $2000
        sta ZP_BMP_PTR+1
        rts

; ============================================================================
; Write font data from FONT_TMP to bitmap at ZP_BMP_PTR
; Also ORs with 0xAA background pattern
; Input: Bitmap pointer at $A7-$A8 (ZP)
; Output: None
; ============================================================================
ZP_BMP_PTR = $A7

; void write_font_to_bitmap(void)
; Writes 8 bytes from FONT_TMP to (ZP_BMP_PTR), OR'd with $AA
_write_font_to_bitmap:
        ldy #0
@write_loop:
        lda FONT_TMP,y
        ora #$AA        ; OR with background pattern
        sta (ZP_BMP_PTR),y
        iny
        cpy #8
        bne @write_loop
        rts

; ============================================================================
; Variable Substitution — render inline VM global as decimal number
;
; When text contains 0x01 <var_idx>, this renders the decimal value of
; VM global[var_idx] in place. Called from the bmptext string rendering loop.
; ============================================================================

; Working RAM for variable substitution ($09DE-$09E9)
VAR_IDX       = $09DE
VAR_VAL_LO    = $09DF
VAR_VAL_HI    = $09E0
VAR_DIGIT_CNT = $09E1
VAR_DIGITS    = $09E2   ; 5 bytes ($09E2-$09E6)
VAR_DIG_IDX   = $09E7
VAR_STARTED   = $09E8
VAR_TMP_DIG   = $09E9

; Addresses used by render loop
BT_COUNT_ADDR  = $09C0
BT_SCR_LO_A   = $09C5
BT_SCR_HI_A   = $09C6
BT_CX_ADDR    = $09C8
ROM_PARAM_CLR  = $CF06

VM_GLOBALS     = $CC20

; -----------------------------------------------------------------------
; void render_var_escape(void)
;
; Called when 0x01 detected in bmptext rendering loop.
; BT_STR points to the 0x01 byte (already read but not advanced).
; Advances past 0x01 + var_idx, looks up VM global, converts to decimal,
; renders each digit character, advances BMP/SCR/CX/COUNT pointers.
; -----------------------------------------------------------------------
.export _render_var_escape
_render_var_escape:
        ; Advance BT_STR past 0x01
        inc BT_STR_LO
        bne :+
        inc BT_STR_HI
:
        ; Read var_idx from string
        jsr _setup_string_ptr
        jsr _read_string_byte       ; A = var_idx

        ; Advance BT_STR past var_idx
        inc BT_STR_LO
        bne :+
        inc BT_STR_HI
:
        ; Convert variable value to decimal digits
        jsr _var_to_digits           ; fills VAR_DIGITS, sets VAR_DIGIT_CNT

        ; Render each digit
        lda #0
        sta VAR_DIG_IDX

@rve_loop:
        lda VAR_DIG_IDX
        cmp VAR_DIGIT_CNT
        bcs @rve_done

        ; Check screen column bounds
        lda BT_CX_ADDR
        cmp #40
        bcs @rve_done

        ; Load digit character and render font
        ldx VAR_DIG_IDX
        lda VAR_DIGITS,x
        jsr _get_font_ptr_asm        ; copies 8 bytes to FONT_TMP

        ; Draw to bitmap
        jsr _setup_bitmap_ptr
        jsr _write_font_to_bitmap

        ; Write $00 to screen RAM ($0400 + BT_SCR)
        lda BT_SCR_LO_A
        sta $FB
        lda BT_SCR_HI_A
        clc
        adc #$04
        sta $FC
        ldy #0
        lda #$00
        sta ($FB),y

        ; Write color to color RAM ($D800 + BT_SCR)
        lda BT_SCR_HI_A
        clc
        adc #$D8
        sta $FC
        lda ROM_PARAM_CLR
        and #$0F
        sta ($FB),y

        ; Advance bitmap pointer: +8 bytes per character
        lda BT_BMP_LO_ADDR
        clc
        adc #8
        sta BT_BMP_LO_ADDR
        bcc :+
        inc BT_BMP_HI_ADDR
:
        ; Advance screen pointer: +1
        inc BT_SCR_LO_A
        bne :+
        inc BT_SCR_HI_A
:
        ; Advance column counter and character count
        inc BT_CX_ADDR
        inc BT_COUNT_ADDR

        inc VAR_DIG_IDX
        jmp @rve_loop

@rve_done:
        rts


; -----------------------------------------------------------------------
; u8 __fastcall__ var_to_digits(u8 var_idx)
;
; Looks up VM global[var_idx], converts the 16-bit value to decimal,
; stores PETSCII digit characters in VAR_DIGITS buffer.
; Returns digit count in A (X=0). Also sets VAR_DIGIT_CNT.
; -----------------------------------------------------------------------
.export _var_to_digits
_var_to_digits:
        ; Read SCUMM64 Var[var_idx] ($CC20 + 2 * idx), the variable the escape
        ; names (scumm2mi64/util.py resolve_getint maps SCUMM's).  Until
        ; 2026-11-19 this read the PRINT handlers' snapshot (PRINT_CAPTURE,
        ; vm_rom.c) whatever the index said: dialogue choices and template
        ; prints never set it, so MI2's casino offered "I'd like 0 red."  A
        ; getInt of a script LOCAL still names that snapshot cell, which the
        ; converter emits as its operand (resolve_getint).
        sta VAR_IDX
        asl a
        tay
        bcs @vtd_hipage                 ; idx >= 128: second page
        lda VM_GLOBALS,y
        ldx VM_GLOBALS+1,y
        bcc @vtd_got                    ; always
@vtd_hipage:
        lda VM_GLOBALS+256,y
        ldx VM_GLOBALS+257,y
@vtd_got:
        sta VAR_VAL_LO
        stx VAR_VAL_HI

        ; Initialize output
        lda #0
        sta VAR_DIGIT_CNT
        sta VAR_STARTED

        ; Process each power of 10 (10000, 1000, 100, 10)
        ldx #0

@vtd_next_power:
        lda #0
        sta VAR_TMP_DIG

@vtd_sub_loop:
        ; Try: value -= pow10[x]
        sec
        lda VAR_VAL_LO
        sbc @pow10_lo,x
        tay                         ; save lo result
        lda VAR_VAL_HI
        sbc @pow10_hi,x
        bcc @vtd_sub_done           ; borrow: value was less than power
        ; Commit the subtraction
        sta VAR_VAL_HI
        sty VAR_VAL_LO
        inc VAR_TMP_DIG
        jmp @vtd_sub_loop

@vtd_sub_done:
        ; Emit digit if non-zero or if we've already started
        lda VAR_TMP_DIG
        bne @vtd_emit
        lda VAR_STARTED
        beq @vtd_skip

@vtd_emit:
        lda VAR_TMP_DIG
        clc
        adc #$30                    ; PETSCII '0'
        ldy VAR_DIGIT_CNT
        sta VAR_DIGITS,y
        inc VAR_DIGIT_CNT
        lda #1
        sta VAR_STARTED

@vtd_skip:
        inx
        cpx #4
        bne @vtd_next_power

        ; Ones digit — always emit
        lda VAR_VAL_LO
        clc
        adc #$30
        ldy VAR_DIGIT_CNT
        sta VAR_DIGITS,y
        inc VAR_DIGIT_CNT

        ; Return count
        lda VAR_DIGIT_CNT
        ldx #0                      ; high byte = 0 (cc65 u8 return)
        rts

; Powers of 10 table (embedded in CODE, readable from ROM)
@pow10_lo: .byte <10000, <1000, <100, <10
@pow10_hi: .byte >10000, >1000, >100, >10


; ============================================================================
; In-place variable substitution on BMPTEXT_STR_BUF ($037C)
;
; Called as a ROM function BEFORE the segment renderer.  Scans the buffer
; for 0x01 <var_idx> escapes, looks up the VM global, converts to decimal,
; and patches the buffer in-place (shifting the tail to accommodate the
; digit count which may differ from the 2-byte escape).
;
; This captures the variable value at COPY TIME (same VM tick as the STG
; that set it), avoiding race conditions with other VM slots.
; ============================================================================

; $037C, as rom/romcall_asm.s (which fills it) and gfx/proptext.s.  It said
; $0334 from 2026-04-10 (when the buffer moved) to 2026-11-20: SUBST
; scanned a stale area and expanded nothing.  The fixed renderer hid it (it
; expands escapes as it draws); proportional talk text (proptalk, which does
; not) printed MI2's alley number as "The winning number will be  red."
BMPTEXT_STR_BUF = $037C
SUB_POS         = $09E7         ; current scan position in buffer
SUB_TAIL_SRC    = $09E8         ; source offset for tail shift
SUB_TAIL_DST    = $09E9         ; dest offset for tail shift

.export _bmptext_subst_impl

_bmptext_subst_impl:
        lda #0
        sta SUB_POS

@sub_scan:
        ldx SUB_POS
        lda BMPTEXT_STR_BUF,x
        beq @sub_ret            ; null → done
        cmp #$01
        beq @sub_found
        inc SUB_POS
        jmp @sub_scan
@sub_ret:
        rts

@sub_found:
        ; X = position of 0x01, X+1 = var_idx
        lda BMPTEXT_STR_BUF+1,x ; A = var_idx
        jsr _var_to_digits       ; fills VAR_DIGITS[0..N-1], VAR_DIGIT_CNT = N

        ; Compute shift = N - 2 (escape was 2 bytes, digits are N bytes)
        ; If shift > 0: expand (move tail right)
        ; If shift < 0: shrink (move tail left)
        ; If shift == 0: just overwrite

        lda VAR_DIGIT_CNT
        sec
        sbc #2                  ; A = shift (signed)
        beq @sub_copy           ; shift == 0: just copy digits
        bpl @sub_expand         ; shift > 0: expand

        ; --- Shrink: move tail LEFT by |shift| ---
        ; shift is negative; negate: |shift| = 2 - N
        eor #$FF
        clc
        adc #1                  ; A = |shift|
        sta SUB_TAIL_SRC        ; save |shift|

        ldx SUB_POS
        txa
        clc
        adc VAR_DIGIT_CNT       ; dst = pos + N
        sta SUB_TAIL_DST
        txa
        clc
        adc #2                  ; src = pos + 2
        tax                     ; X = source
        ldy SUB_TAIL_DST        ; Y = dest
@shrink_loop:
        lda BMPTEXT_STR_BUF,x
        sta BMPTEXT_STR_BUF,y
        beq @sub_copy           ; copied the null terminator → done shifting
        inx
        iny
        bne @shrink_loop        ; always taken
        jmp @sub_copy

@sub_expand:
        ; --- Expand: move tail RIGHT by shift ---
        sta SUB_TAIL_SRC        ; save shift amount

        ; Find end of string from current position
        ldx SUB_POS
        txa
        clc
        adc #2                  ; start of tail (after escape)
        tax
@find_end:
        lda BMPTEXT_STR_BUF,x
        beq @found_end
        inx
        bne @find_end
@found_end:
        ; X = position of null terminator
        ; Move bytes [X..pos+2] right by shift amount
        ; New null at X + shift
        stx SUB_TAIL_DST        ; save end position
        txa
        clc
        adc SUB_TAIL_SRC        ; new end = old end + shift
        tay                     ; Y = destination
        ldx SUB_TAIL_DST        ; X = source (end)
@expand_loop:
        lda BMPTEXT_STR_BUF,x
        sta BMPTEXT_STR_BUF,y
        ; Stop when we've moved past the escape position + 2
        cpx SUB_POS
        beq @exp_check
        dex
        dey
        jmp @expand_loop
@exp_check:
        ; Check if we need one more (pos+1)
        dex
        dey
        cpx SUB_POS
        bcc @sub_copy           ; past the start
        lda BMPTEXT_STR_BUF,x
        sta BMPTEXT_STR_BUF,y
        jmp @sub_copy

@sub_copy:
        ; Copy VAR_DIGITS[0..N-1] to buffer at SUB_POS
        ldx SUB_POS
        ldy #0
@copy_digits:
        cpy VAR_DIGIT_CNT
        bcs @sub_next
        lda VAR_DIGITS,y
        sta BMPTEXT_STR_BUF,x
        inx
        iny
        bne @copy_digits

@sub_next:
        ; Advance scan past the inserted digits
        stx SUB_POS
        jmp @sub_scan


; ============================================================================
; Caret (^) glyph - vertical mirror of lowercase 'v'
; Used as up-arrow scroll indicator in inventory UI
; ============================================================================
.rodata
font_caret:
        .byte $00       ; ....  PX__
        .byte $30       ; .XX.  PX12
        .byte $30       ; .XX.  PX12
        .byte $C3       ; X..X  PX03
        .byte $C3       ; X..X  PX03
        .byte $C3       ; X..X  PX03
        .byte $00       ; ....  PX__
        .byte $00       ; ....  PX__
