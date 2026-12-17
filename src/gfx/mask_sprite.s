; mask_sprite.s — z-mask an actor sprite cell in place (ROM Bank 4).
; Reads the 1-bit mask at the sprite's position, shifts it to the sprite's X
; and clears the sprite pixels where the mask is 1.

.include "game_limits.inc"
.if GAME_TALL
.include "tall.inc"
.endif

.export _mask_sprite_impl
.export _mask_init_impl

; Zero page temporaries (use cc65's register area)
.importzp sp, ptr1, ptr2, ptr3, ptr4, tmp1, tmp2, tmp3, tmp4

; Mask buffer: must be at $C000, which is RAM in every cart mode (ROMH
; shadows $A000-$BFFF in 16K mode).
MASK_BUFFER     = $C000
MASK_Y_START    = $C000         ; First byte = y_start
MASK_Y_END      = $C001         ; Second byte = y_end
MASK_DATA       = $C002         ; Row data starts here (20 bytes per row)

; Parameters from ROM call interface ($CF00)
ROM_PARAM_X_LO  = $CF00
ROM_PARAM_X_HI  = $CF01
ROM_PARAM_Y_LO  = $CF02
ROM_PARAM_Y_HI  = $CF03
ROM_PARAM_A     = $CF04         ; sprite_addr low
ROM_PARAM_B     = $CF05         ; sprite_addr high
ROM_PARAM_C     = $CF06         ; GAME_TALL: <> 0 = rows shown twice
ROM_PARAM_D     = $CF07         ; function ID

MASK_ACTIVE     = $CF0C         ; 1 if mask loaded, 0 if no mask
SCROLL_X_LO     = $CFEA         ; camera x, game px (rom/romcall.h)
SCROLL_X_HI     = $CFEB
; Rolling-buffer indices, set per sprite.
MASK_RING_P0    = $CF10         ; buffer column of logical window byte 0
MASK_NVALID     = $CF11         ; logical bytes inside the window (1..20)

; Single-room mask source page-hi, set by mask_load_view() before each load:
; $94 (ROML) or $B4 (ROMH), + view_offset_hi + weld pages.  Shares $CFE9 with
; the wide-mask base (MASK_BASE_HI): both are written just before each load,
; and a room is never both single and wide.  It must not be a byte room load
; clears (such as $CFEB, scroll_x_hi).
SINGLE_MASK_BASE_HI = $CFE9

; Local variables in zero page
sprite_ptr      = ptr1          ; Pointer to sprite data (2 bytes)
mask_row_ptr    = ptr2          ; Pointer to current mask row (2 bytes)
shift_amount    = tmp1          ; Bit shift amount (0-7)
sprite_row      = tmp2          ; Current sprite row (0-20)
mask_y          = tmp3          ; Current Y in mask coordinates
byte_x          = tmp4          ; Starting byte X in mask

; Temporaries for mask bytes and shifted result
m0              = ptr3          ; Mask byte 0
m1              = ptr3+1        ; Mask byte 1
m2              = ptr4          ; Mask byte 2
; Buffer columns of window bytes 1 and 2 ($FF = reads as 0), set per call.
rp1             = tmp4          ; (byte_x is dead by then)
rp2             = ptr4+1

.segment "CODE"

; ============================================================================
; mask_init_impl - Initialize masking system
; ============================================================================
_mask_init_impl:
        lda #0
        sta MASK_ACTIVE
        rts

; ============================================================================
; mask_load_data_impl - Load mask data from view bank to RAM buffer
;
; Parameters:
;   ROM_PARAM_A = the view's EF bank
;   ROM_PARAM_B = 0 to disable masking (no load), 1 to load
;
; Copies the loader stub to RAM at LOADER_STUB and runs it there: the stub
; maps the view bank over this code.
; ============================================================================
.export _mask_load_data_impl

; Must be below $8000 and outside the stack page: at $0180 a deep call stack
; (room 53's fight cutscene) had its return addresses overwritten by the copy.
LOADER_STUB = $18AE         ; after BOX_FLAGS ($186E-$18AD), below str29_buf ($1900)

_mask_load_data_impl:
        ; Check if we should disable masking
        lda ROM_PARAM_B
        bne @do_load
        ; Disable masking
        lda #0
        sta MASK_ACTIVE
        rts

@do_load:
        ; Copy loader stub to RAM
        ldx #0
@copy_stub:
        lda loader_stub_code,x
        sta LOADER_STUB,x
        inx
        cpx #loader_stub_end - loader_stub_code
        bne @copy_stub

        ; Set the bank number in the stub (self-modify)
        lda ROM_PARAM_A
        sta LOADER_STUB + 1     ; Patch the LDA #bank instruction

        ; Only the copy loop's source needs the base: its first two bytes
        ; rewrite MASK_Y_START/END, so the stub's fixed $9400 header reads
        ; do not matter.
        lda SINGLE_MASK_BASE_HI
        sta STUB_SRC_HI         ; copy-loop source high byte (label-derived)

        ; Jump to RAM stub - it handles all bank switching and re-enables Bank 4 before RTS
        jsr LOADER_STUB

        ; Check if valid mask data was loaded
        lda MASK_Y_START
        cmp #$FF
        beq @invalid
        lda MASK_Y_END
        cmp MASK_Y_START
        bcc @invalid

        ; Valid mask data
        lda #1
        sta MASK_ACTIVE
        rts

@invalid:
        lda #0
        sta MASK_ACTIVE
        rts

; Loader stub, run from RAM at LOADER_STUB.  Self-modified: the bank at +1
; and the copy loop's source/dest high bytes (located by label).
; IRQ-transparent: every $DE00/$DE02 store writes the EF shadow first
; (rom/efshadow.inc rule 1), so the music IRQ may land anywhere in this
; ~42 ms copy; MASK_FUNC_LOAD_DATA runs inside the IRQ window
; (rom/rom_dispatch.s).
STUB_SRC_HI = LOADER_STUB + (stub_src_hi - loader_stub_code)  ; copy-loop source hi
STUB_DST_HI = LOADER_STUB + (stub_dst_hi - loader_stub_code)  ; copy-loop dest hi
EF_BANK_SHADOW = $DF00          ; rom/efshadow.inc (ROM module: not .include'd)
EF_MODE_SHADOW = $DF01

loader_stub_code:
        lda #$01                ; +0: Bank number (patched at +1 before call)
        sta EF_BANK_SHADOW      ; shadow first (efshadow.inc rule 1)
        sta $DE00               ; Select view bank
        lda #$07                ; 16K mode (maps ROML $8000-$9FFF AND ROMH
        sta EF_MODE_SHADOW      ; $A000-$BFFF; source hi $94=ROML / $B4=ROMH)
        sta $DE02

        ; Copy y_start and y_end from mask header
        lda $9400               ; Mask data starts at $9400 (offset $1400 in bank)
        sta MASK_Y_START
        lda $9401
        sta MASK_Y_END

        ; Copy 10 pages (2560 bytes) from $9400 to $C000
        ldx #0                  ; Page counter
stub_page_loop:
        ldy #0                  ; Byte counter
stub_byte_loop:
        lda $9400,y             ; Source (high byte patched via STUB_SRC_HI)
stub_src_hi = * - 1
        sta $C000,y             ; Dest (high byte patched via STUB_DST_HI)
stub_dst_hi = * - 1
        iny
        bne stub_byte_loop
        ; Increment high bytes using explicit RAM addresses
        inc STUB_SRC_HI
        inc STUB_DST_HI
        inx
        cpx #10                 ; 10 pages
        bne stub_page_loop

        ; Reset self-modified addresses for next time
        lda #$94
        sta STUB_SRC_HI
        lda #$C0
        sta STUB_DST_HI

        ; Re-enable Bank 4 in 16K mode so we can return to ROM (shadow first)
        lda #4
        sta EF_BANK_SHADOW
        sta $DE00
        lda #$07
        sta EF_MODE_SHADOW
        sta $DE02
        rts
loader_stub_end:

; Wide-room masks are loaded by gfx/mask_wide_rom.s (Bank 18), driven by
; game/load_wide_mask.s.

; ============================================================================
; mask_sprite_impl - Apply mask to sprite data
;
; Parameters (in ROM_PARAM area):
;   param_x (16-bit): sprite LEFT edge, screen game px (may be negative)
;   param_y (16-bit): sprite TOP y, game px
;   param_a: sprite data address low byte
;   param_b: sprite data address high byte
;
; The sprite data is modified in place.
; Sprite format: 21 rows × 3 bytes = 63 bytes
; ============================================================================
_mask_sprite_impl:
        ; Quick check: is masking active?
        lda MASK_ACTIVE
        bne @active
        rts
@active:
        ; Set up sprite pointer
        lda ROM_PARAM_A
        sta sprite_ptr
        lda ROM_PARAM_B
        sta sprite_ptr+1

.if GAME_TALL
        ; A tall figure's body cells show each row twice (game/tall.inc): every
        ; cell but the head's ($0340) of a frame whose shape byte is not 0.
        lda sprite_ptr+1
        eor #>TEMP_HEAD
        bne @cell               ; A <> 0: the T's third cell
        lda sprite_ptr
        eor #<TEMP_HEAD
        beq @cell               ; A = 0: the head
        lda TEMP_SHAPE          ; a lower cell: doubled by the shape
@cell:  sta ROM_PARAM_C
        ; A top at -64..-1 (a head above row 0): no early-out, and the row loop
        ; skips rows above 0.
        lda ROM_PARAM_Y_HI
        bmi @not_below
        lda ROM_PARAM_C
        cmp #1                  ; C = doubled
        lda ROM_PARAM_Y_LO
        bcc :+
        clc
        adc #21
:
.else
        ; Check Y bounds: sprite_top_y to sprite_top_y+20 vs mask range
        ; Get sprite top Y (low byte sufficient for 0-143 range)
        lda ROM_PARAM_Y_LO
.endif

        ; Check if sprite bottom (Y+20) < mask_y_start
        clc
        adc #20
        cmp MASK_Y_START
        bcs @not_above          ; Branch if >= (sprite may overlap)
        rts                     ; Sprite entirely above mask
@not_above:

        ; Check if sprite top > mask_y_end
        lda ROM_PARAM_Y_LO
        cmp MASK_Y_END
        bcc @not_below          ; Branch if < (sprite may overlap)
        beq @not_below          ; Equal is OK (touching)
        rts                     ; Sprite entirely below mask
@not_below:

        ; Window px = screen px + (scroll_x & 7): the buffer holds the mask
        ; from byte column scroll_x >> 3, which starts (scroll_x & 7) px LEFT
        ; of screen px 0 (the coarse scroll moves in 4-px steps, so 0 or 4;
        ; single rooms have scroll_x = 0).
        lda SCROLL_X_LO
        and #$07
        clc
        adc ROM_PARAM_X_LO      ; <= 159 + 7
        tax                     ; X = window px, low byte
        lda ROM_PARAM_X_HI
        adc #0
        beq @x_positive         ; window px 0..255
        bmi @x_left
        rts                     ; >= 256: off the right edge
        ; Sprite partly off the LEFT edge (an actor at x < 6): mask from
        ; window byte 0, shifting the mask RIGHT by n = -window px; the n px
        ; off screen get zero bits.  shift_amount = $80|n flags this.
@x_left:
        txa
        eor #$FF                ; n - 1
        cmp #11
        bcc :+
        rts                     ; n >= 12: the whole sprite is off screen
:       adc #$81                ; C=0: $80 | n
        sta shift_amount
        lda #0
        sta byte_x
        beq @x_have_byte        ; always
@x_positive:
        txa
        pha
        and #$07
        sta shift_amount        ; shift = window x & 7
        pla
        lsr a                   ; / 2
        lsr a                   ; / 4
        lsr a                   ; / 8
        sta byte_x              ; logical window byte, 0..20

        ; Check if byte_x is in valid range (0-19 valid for 160-pixel screen)
        ; Mask reading code handles out-of-bounds reads (byte 20+) by returning 0
        cmp #20                 ; Reject only byte_x >= 20 (completely off-screen)
        bcc @x_valid
        rts                     ; Sprite too far right
@x_valid:
@x_have_byte:
        ; Rolling buffer: mask column c sits at buffer column c mod 20
        ; (mask_wide_rom.s), so logical window byte j is at
        ; buffer column (scroll_x >> 3 + j) mod 20.  Precompute the buffer
        ; column of byte 0 and how many logical bytes the window has left.
        lda SCROLL_X_HI         ; scroll_x >> 3 in 8 bits (rooms < 2048 px)
        asl a
        asl a
        asl a
        asl a
        asl a
        sta MASK_RING_P0
        lda SCROLL_X_LO
        lsr a
        lsr a
        lsr a
        clc
        adc MASK_RING_P0        ; A = window offset
@ring_mod:
        cmp #20
        bcc @ring_ok
        sbc #20
        bcs @ring_mod           ; always
@ring_ok:
        clc
        adc byte_x
        cmp #20
        bcc @p0_ok
        sbc #20
@p0_ok:
        sta MASK_RING_P0
        lda #20
        sec
        sbc byte_x
        sta MASK_NVALID         ; 1..20

        ; ---- Per-call set-up for the row loop ----
        ; The sprite's 12 game px need mask bits s..s+11 of the window bytes
        ; from byte_x on: bytes 0 and 1 always, byte 2 only when s >= 5.  rp1
        ; and rp2 are their buffer columns, $FF = the byte reads as 0 (past
        ; the window, or not needed).
        ldx MASK_RING_P0
        inx
        cpx #20
        bcc :+
        ldx #0
:       lda MASK_NVALID
        cmp #2
        bcs :+
        ldx #$FF
:       stx rp1
        ldy #$FF
        lda shift_amount
        cmp #5
        bcc @no2                ; s 0..4: two bytes
        cmp #8
        bcs @no2                ; $80|n, the left edge: two bytes
        eor #$07                ; s 5..7: shift RIGHT by r = 8 - s instead,
        adc #$41                ; C=0: $40 | r (bit 6 = right shift)
        sta shift_amount
        lda MASK_NVALID
        cmp #3
        bcc @no2
        ldy rp1
        iny
        cpy #20
        bcc @no2
        ldy #0
@no2:   sty rp2
        lda #0
        sta sprite_row
        sta mask_row_ptr+1      ; 0 = row pointer not computed yet
        lda ROM_PARAM_Y_LO
        sta mask_y
        jmp @row_test

@done:  rts

@next_row:
        inc sprite_row
        lda sprite_row
        cmp #21                 ; 21 rows per sprite
        bcs @done
        inc mask_y
.if GAME_TALL
        lda ROM_PARAM_C
        beq @row_test
        inc mask_y
.endif
@row_test:
        lda mask_y
.if GAME_TALL
        cmp #$C0                ; above row 0
        bcs @next_row
.endif
        cmp MASK_Y_START
        bcc @next_row           ; above the mask
        cmp MASK_Y_END
        beq :+
        bcs @done               ; below it, and so is every later row
:
        ; Row pointer: MASK_DATA + (mask_y - y_start) * 20 once, at the first
        ; row inside the mask, then + 20 a mask row (rows inside are contiguous).
        ldx mask_row_ptr+1
        beq @ptr_first
        lda mask_row_ptr
        clc
        adc #20
.if GAME_TALL
        ldx ROM_PARAM_C         ; doubled rows step two mask rows
        beq :+
        bcc @tall2
        inc mask_row_ptr+1
        clc
@tall2: adc #20
:
.endif
        sta mask_row_ptr
        bcc @ptr_ok
        inc mask_row_ptr+1
        bne @ptr_ok             ; always ($C0..)
@ptr_first:
        sec
        sbc MASK_Y_START        ; row index r
        sta m0
        stx mask_row_ptr+1      ; X = 0
        asl a
        rol mask_row_ptr+1
        asl a
        rol mask_row_ptr+1      ; r * 4, C = 0
        adc m0
        bcc :+
        inc mask_row_ptr+1      ; r * 5
:       asl a
        rol mask_row_ptr+1
        asl a
        rol mask_row_ptr+1      ; r * 20, C = 0
        adc #<MASK_DATA
        sta mask_row_ptr
        lda mask_row_ptr+1
        adc #>MASK_DATA
        sta mask_row_ptr+1
@ptr_ok:
        ; Mask bytes 0..2 of this row (buffer columns wrap at 20, see rp1/rp2).
        ldy MASK_RING_P0
        lda (mask_row_ptr),y
        sta m0
        lda #0
        ldy rp1
        bmi :+
        lda (mask_row_ptr),y
:       sta m1
        lda #0
        ldy rp2
        bmi :+
        lda (mask_row_ptr),y
:       sta m2
        ora m1
        ora m0
        bne @align
        jmp @next_row           ; nothing in front of this row: untouched
@align:

        ; Align: after this m0 holds mask bits s..s+7, m1's high nibble s+8..s+11.
        ldx shift_amount
        beq @apply
        bmi @edge
        cpx #$40
        bcs @right
@lsh:   asl m1                  ; s 1..4: left by s
        rol m0
        dex
        bne @lsh
        beq @apply              ; always
@right: txa                     ; s 5..7: m0:m1:m2 right by 8 - s, whose
        and #$07                ; bytes 1 and 2 are the aligned pair
        tax
@rsh3:  lsr m0
        ror m1
        ror m2
        dex
        bne @rsh3
        lda m1
        sta m0
        lda m2
        sta m1
        jmp @apply
        ; Off the left edge: shift right by n (1..11); only m0 and m1's high
        ; nibble are used below.
@edge:  txa
        and #$7F
        tax
@rsh2:  lsr m0
        ror m1
        dex
        bne @rsh2

@apply:
        ; Sprites are hires: 8 VIC pixels = 4 game pixels per sprite byte, so
        ; each mask nibble expands to one sprite byte (mask_clear: 1 bits of
        ; the mask clear the pixel pair).
        lda sprite_row
        asl a
        adc sprite_row          ; * 3 (C = 0: row < 128)
        tay
        lda m0
        lsr a
        lsr a
        lsr a
        lsr a
        tax
        lda mask_clear,x
        and (sprite_ptr),y
        sta (sprite_ptr),y
        iny
        lda m0
        and #$0F
        tax
        lda mask_clear,x
        and (sprite_ptr),y
        sta (sprite_ptr),y
        iny
        lda m1
        lsr a
        lsr a
        lsr a
        lsr a
        tax
        lda mask_clear,x
        and (sprite_ptr),y
        sta (sprite_ptr),y
        jmp @next_row

; ============================================================================
; AND masks for one mask nibble: each mask bit (game pixel) covers 2 sprite
; bits (VIC pixels), and a 1 bit CLEARS them.  bit 3 -> bits 7,6; bit 2 ->
; bits 5,4; bit 1 -> bits 3,2; bit 0 -> bits 1,0.
; ============================================================================
mask_clear:
        .byte $FF, $FC, $F3, $F0, $CF, $CC, $C3, $C0
        .byte $3F, $3C, $33, $30, $0F, $0C, $03, $00
