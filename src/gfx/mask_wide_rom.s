; ============================================================================
; mask_wide_rom.s — wide-room z-mask window loader (Bank 18 ROML)
;
; The cart stores a wide room's mask per byte-column (tools/build/mask_columns.py):
;
;   y_start, y_end (clamped to 144 rows), fill      ; fill = majority run value
;   col_off[bpr] u16 LE                              ; from the mask start
;   per column: top_len, top_val, mid_len, bot_val, mid[mid_len]
;               bot_len = rows - top_len - mid_len
;
; The $C000 buffer is a ROLLING window of 20 columns: mask column c lives at
; buffer column c mod 20, so when the camera moves one mask byte (8 px) only
; the column that entered the window is decoded; the reader (gfx/mask_sprite.s,
; Bank 4) derives the same mapping from scroll_x.  A full rebuild (room entry,
; camera jump, after the fullscreen dialogue menu) pre-fills the rows with
; `fill` and decodes the 20 columns, skipping runs of that value.
;
; Call: ROOMLOAD_FUNC_MASK_WIDE through rom_mask_load_wide(new, enable, bank,
; old) — PARAM_A new window offset (mask byte column of screen px 0), PARAM_B
; enable, PARAM_C the mask's EF bank, PARAM_X_LO the offset the buffer holds
; ($FF = none).  MASK_BPR / MASK_OFFSET_HI / MASK_BASE_HI are set by
; game/load_wide_mask.s.  Runs inside the dispatcher's SID-IRQ
; window: every bank store below writes the EF shadow first (efshadow.inc).
;
; ROM reads of the mask need the mask bank mapped over this code, so they go
; through a 62-byte RAM helper (helper_img) — a strided copy "X bytes from
; (MH_SRC) in bank MH_BANK to (MH_DST), destination stride MH_STRIDE" — that
; this module installs at MASK_HELPER on first use and re-checks on every
; call.  Everything else (ring arithmetic, fills, the skip) runs from ROM.
; ============================================================================
.export _mask_wide_load_impl

PARAM_X_LO      = $CF00         ; old window offset ($FF = buffer holds no usable window)
PARAM_A         = $CF04         ; new window offset
PARAM_B         = $CF05         ; enable (0 = masking off)
PARAM_C         = $CF06         ; EF bank of the mask
MASK_ACTIVE     = $CF0C
MASK_BPR        = $CFE0         ; mask byte columns (room table mask_bpr)
MASK_OFFSET_HI  = $CFE1         ; mask page offset within its half
MASK_BASE_HI    = $CFE9         ; $80 (ROML) or $A0 (ROMH)

MASK_BUFFER     = $C000         ; y_start, y_end
MASK_DATA       = $C002         ; rows x 20 B, to $CB41 at most
WINDOW          = 20

EASYFLASH_BANK    = $DE00
EASYFLASH_CONTROL = $DE02
EF_BANK_SHADOW    = $DF00       ; rom/efshadow.inc rule 1: shadow FIRST
EF_MODE_SHADOW    = $DF01
EF_16K_MODE       = $07
BANK_SELF         = 18

; Zero page: the old Bank 8 helper's footprint ($F0-$FC).  Nothing of MAIN's
; is live across this ROM call (cc65's own zero page is $02-$1F).
MW_T            = $F0           ; 16-bit scratch (x20 products)
MW_DPTR         = $F2           ; running buffer pointer of the column in hand
MH_SRC          = $F4           ; helper: source in the mask bank
MH_DST          = $F6           ; helper: destination
MH_BANK         = $F8           ; helper: bank to map
MH_STRIDE       = $F9           ; helper: destination stride (1 or 20)
MW_VAL          = $FA           ; fill value in flight

; RAM: the helper image and the loader's state share the historical mask
; helper slot $0AC2-$0B47 (lc/lc_ram.inc starts at $0B48).  Both end below
; $0B40, where the rom_copier view sweep begins, so neither is ever wiped —
; the first/last-byte check in ensure_helper is belt and braces.
MASK_HELPER     = $0AC2
MW_VARS         = $0B20
MW_BASE_HI      = MW_VARS+0     ; mask base page; base lo is 0
MW_BPR          = MW_VARS+1
MW_ROWS         = MW_VARS+2
MW_FILL         = MW_VARS+3
MW_SKIP         = MW_VARS+4     ; nonzero: runs of MW_FILL are skipped (rows pre-filled)
MW_OFF          = MW_VARS+5     ; new window offset
MW_COL          = MW_VARS+6     ; mask column being decoded
MW_J            = MW_VARS+7     ; full rebuild: window byte 0..19
MW_HDR          = MW_VARS+8     ; 3 B: y_start, y_end, fill (copied from ROM)
MW_REC          = MW_VARS+11    ; 2 B: column record offset
MW_TOP          = MW_VARS+13    ; 4 B: top_len, top_val, mid_len, bot_val
MW_U            = MW_VARS+17    ; 2 B: x20 scratch
MW_END          = MW_VARS+19
.assert MW_END <= $0B40, error, "mask loader state reaches the rom_copier sweep at $0B40"

.segment "CODE"

; ----------------------------------------------------------------------------
; _mask_wide_load_impl
; ----------------------------------------------------------------------------
.proc _mask_wide_load_impl
        lda PARAM_B
        bne @on
        lda #0
        sta MASK_ACTIVE
        rts
@on:
        jsr ensure_helper
        lda PARAM_C
        sta MH_BANK
        lda MASK_BPR
        sta MW_BPR
        lda MASK_OFFSET_HI
        clc
        adc MASK_BASE_HI
        sta MW_BASE_HI

        ; header: y_start, y_end, fill
        lda #0
        sta MH_SRC
        lda MW_BASE_HI
        sta MH_SRC+1
        lda #<MW_HDR
        sta MH_DST
        lda #>MW_HDR
        sta MH_DST+1
        lda #1
        sta MH_STRIDE
        ldx #3
        jsr MASK_HELPER
        lda MW_HDR
        sta MASK_BUFFER
        lda MW_HDR+1
        sta MASK_BUFFER+1
        sec
        sbc MW_HDR
        clc
        adc #1
        sta MW_ROWS             ; 1..144 (the encoder clamps y_end)
        lda MW_HDR+2
        sta MW_FILL

        lda PARAM_A
        sta MW_OFF
        lda #0
        sta MW_SKIP             ; a step writes its whole column

        lda PARAM_X_LO          ; the window the buffer holds
        cmp #$FF
        beq @full
        clc
        adc #1
        cmp MW_OFF
        bne @not_right
        ; moved right by one column: column off+19 enters at the right
        lda MW_OFF
        clc
        adc #WINDOW-1
        jsr decode_col
        jmp @done
@not_right:
        sec
        sbc #2                  ; A was old+1
        cmp MW_OFF
        bne @full
        ; moved left by one column: column off enters at the left
        lda MW_OFF
        jsr decode_col
        jmp @done

@full:
        jsr prefill
        lda #1
        sta MW_SKIP
        lda #0
        sta MW_J
@fl:
        lda MW_OFF
        clc
        adc MW_J
        jsr decode_col
        inc MW_J
        lda MW_J
        cmp #WINDOW
        bne @fl
@done:
        lda #1
        sta MASK_ACTIVE
        rts
.endproc

; ----------------------------------------------------------------------------
; decode_col — A = mask column index.  Writes that column into buffer column
; A mod 20 (rows MW_ROWS), honouring MW_SKIP.  A column past the mask (>= bpr)
; is a column of zeros.
; ----------------------------------------------------------------------------
.proc decode_col
        sta MW_COL
@mod:
        cmp #WINDOW
        bcc @mod_ok
        sbc #WINDOW             ; carry set
        bcs @mod                ; always
@mod_ok:
        clc
        adc #<MASK_DATA
        sta MW_DPTR
        lda #>MASK_DATA
        adc #0
        sta MW_DPTR+1

        lda MW_COL
        cmp MW_BPR
        bcc @have
        lda #0
        ldx MW_ROWS
        jmp fill_run
@have:
        ; col_off[col] at base + 3 + 2*col -> MW_REC
        asl a
        sta MH_SRC
        lda #0
        rol a
        sta MH_SRC+1
        lda MH_SRC
        clc
        adc #3
        sta MH_SRC
        lda MH_SRC+1
        adc MW_BASE_HI
        sta MH_SRC+1
        lda #<MW_REC
        sta MH_DST
        lda #>MW_REC
        sta MH_DST+1
        lda #1
        sta MH_STRIDE
        ldx #2
        jsr MASK_HELPER

        ; the record header (4 B) -> MW_TOP; MH_SRC then points at mid[0]
        lda MW_REC
        sta MH_SRC
        lda MW_REC+1
        clc
        adc MW_BASE_HI
        sta MH_SRC+1
        lda #<MW_TOP
        sta MH_DST
        lda #>MW_TOP
        sta MH_DST+1
        ldx #4
        jsr MASK_HELPER

        ; top run
        lda MW_TOP+1
        ldx MW_TOP
        jsr fill_run

        ; raw middle, stride 20 straight from the mask bank
        ldx MW_TOP+2
        beq @no_mid
        lda MW_DPTR
        sta MH_DST
        lda MW_DPTR+1
        sta MH_DST+1
        lda #WINDOW
        sta MH_STRIDE
        jsr MASK_HELPER
        lda MH_DST
        sta MW_DPTR
        lda MH_DST+1
        sta MW_DPTR+1
@no_mid:
        ; bottom run: rows - top - mid
        lda MW_ROWS
        sec
        sbc MW_TOP
        sbc MW_TOP+2
        beq @end
        tax
        lda MW_TOP+3
        jmp fill_run
@end:
        rts
.endproc

; ----------------------------------------------------------------------------
; fill_run — A = value, X = rows (0 = nothing).  Writes X rows of A at
; MW_DPTR, stride 20, advancing MW_DPTR.  With MW_SKIP set and A == MW_FILL
; the rows are already right (prefill): only the pointer advances.
; ----------------------------------------------------------------------------
.proc fill_run
        cpx #0
        beq @ret
        sta MW_VAL
        lda MW_SKIP
        beq @write
        lda MW_VAL
        cmp MW_FILL
        bne @write
        ; skip: MW_DPTR += 20 * X
        jsr mul20
        lda MW_DPTR
        clc
        adc MW_T
        sta MW_DPTR
        lda MW_DPTR+1
        adc MW_T+1
        sta MW_DPTR+1
        rts
@write:
        ldy #0
        lda MW_VAL
@w:
        sta (MW_DPTR),y
        lda MW_DPTR
        clc
        adc #WINDOW
        sta MW_DPTR
        bcc :+
        inc MW_DPTR+1
:       lda MW_VAL
        dex
        bne @w
@ret:
        rts
.endproc

; ----------------------------------------------------------------------------
; mul20 — MW_T = 20 * X  (X <= 144)
; ----------------------------------------------------------------------------
.proc mul20
        stx MW_T
        lda #0
        sta MW_T+1
        asl MW_T
        rol MW_T+1
        asl MW_T
        rol MW_T+1              ; 4X
        lda MW_T
        sta MW_U
        lda MW_T+1
        sta MW_U+1
        asl MW_T
        rol MW_T+1
        asl MW_T
        rol MW_T+1              ; 16X
        lda MW_T
        clc
        adc MW_U
        sta MW_T
        lda MW_T+1
        adc MW_U+1
        sta MW_T+1              ; 20X
        rts
.endproc

; ----------------------------------------------------------------------------
; prefill — rows x 20 B from MASK_DATA set to MW_FILL (only the mask's own
; rows: the fullscreen dialogue menu parks its colour block at $C9D8, past a
; short mask, while it is up).
; ----------------------------------------------------------------------------
.proc prefill
        ldx MW_ROWS
        jsr mul20               ; MW_T = byte count
        lda #<MASK_DATA
        sta MH_DST
        lda #>MASK_DATA
        sta MH_DST+1
        lda MW_FILL
        ldy #0
        ldx MW_T+1
        beq @tail
@page:
        sta (MH_DST),y
        iny
        bne @page
        inc MH_DST+1
        dex
        bne @page
@tail:
        ldx MW_T
        beq @done
@t:
        sta (MH_DST),y
        iny
        dex
        bne @t
@done:
        rts
.endproc

; ----------------------------------------------------------------------------
; ensure_helper — the RAM copy of helper_img is installed on first use; the
; first and last byte are re-checked on every call.
; ----------------------------------------------------------------------------
.proc ensure_helper
        lda MASK_HELPER
        cmp helper_img
        bne @copy
        lda MASK_HELPER + HELPER_LEN - 1
        cmp helper_img + HELPER_LEN - 1
        beq @ok
@copy:
        ldx #0
@c:
        lda helper_img,x
        sta MASK_HELPER,x
        inx
        cpx #HELPER_LEN
        bne @c
@ok:
        rts
.endproc

; ----------------------------------------------------------------------------
; helper_img — copied to MASK_HELPER.  Position-independent (no absolute
; references into itself).  X = byte count (1..255).
; ----------------------------------------------------------------------------
helper_img:
        lda MH_BANK
        sta EF_BANK_SHADOW
        sta EASYFLASH_BANK
        lda #EF_16K_MODE
        sta EF_MODE_SHADOW
        sta EASYFLASH_CONTROL
        ldy #0
@l:
        lda (MH_SRC),y
        sta (MH_DST),y
        inc MH_SRC
        bne :+
        inc MH_SRC+1
:       lda MH_DST
        clc
        adc MH_STRIDE
        sta MH_DST
        bcc :+
        inc MH_DST+1
:       dex
        bne @l
        lda #BANK_SELF
        sta EF_BANK_SHADOW
        sta EASYFLASH_BANK
        lda #EF_16K_MODE
        sta EF_MODE_SHADOW
        sta EASYFLASH_CONTROL
        rts
helper_end:
HELPER_LEN = helper_end - helper_img
.assert MASK_HELPER + HELPER_LEN <= MW_VARS, error, "mask RAM helper overlaps its state block"
; $0B00-$0B1F holds the lights colour-only stub (gfx/scroll_rom.s FL_STUB) in games with game.json "lights".
.assert MASK_HELPER + HELPER_LEN <= $0B00, error, "mask RAM helper overlaps the lights stub at $0B00 (gfx/scroll_rom.s FL_STUB)"
