; ============================================================================
; load_wide_mask.s — void load_wide_mask(u8 byte_offset, u8 enable)
;
; Hand-written 6502, to save MAIN space:
;
;   info = get_room_info(current_room)
;   if info and !(info->flags & ROOM_FLAG_HAS_MASK):
;       rom_mask_load_wide(0, 0, 0, 0); wide_mask_slice_off = $FF;
;       mask_buf_valid = 0; return
;   MASK_BPR       = info ? (info->mask_bpr or 40) : 40
;   MASK_OFFSET_HI = info ? info->mask_offset_hi : 0
;   MASK_BASE_HI   = (info && flags & ROOM_FLAG_MASK_IN_ROMH) ? $A0 : $80
;   rom_mask_load_wide(byte_offset, enable, info ? (info->mask_bank or 11) : 11,
;                      mask_buf_valid ? wide_mask_slice_off : $FF)
;   wide_mask_slice_off = enable ? byte_offset : $FF
;   mask_buf_valid = enable
;
; The old offset lets Bank 18's loader (gfx/mask_wide_rom.s) roll one column
; instead of rebuilding the window; $FF forces a rebuild (room entry sets
; wide_mask_slice_off = $FF, dlg_bg.s clears mask_buf_valid).
;
; cc65 fastcall: enable in A, byte_offset pushed.  Callers: main_loop.s (scroll
; path, camera jump, post-message) and game_change_room.s (room entry) — all
; MAIN-side.  byte_offset/enable are staged in PARAM_A/PARAM_B, which the
; rom_mask_load_wide wrapper rewrites with the same values and the loader
; leaves alone, so they are read back after the call.
; ============================================================================
.export _load_wide_mask
.import _get_room_info, _rom_mask_load_wide, popa, pusha
.import _current_room, _wide_mask_slice_off, _mask_buf_valid
.importzp ptr1

PARAM_A         = $CF04         ; byte_offset (staged)
PARAM_B         = $CF05         ; enable (staged)
MASK_BPR        = $CFE0
MASK_OFFSET_HI  = $CFE1
MASK_BASE_HI    = $CFE9

RI_MASK_BANK    = 4             ; RoomInfo field offsets (game.c)
RI_MASK_BPR     = 5
RI_FLAGS        = 6
RI_MASK_OFFSET_HI = 7
ROOM_FLAG_HAS_MASK     = $02
ROOM_FLAG_MASK_IN_ROMH = $10
DEFAULT_BANK    = 11            ; BANK_WIDE_MASK (rom/romcall.h), historical
DEFAULT_BPR     = 40

.segment "CODE"

.proc _load_wide_mask
        sta     PARAM_B                 ; enable
        jsr     popa
        sta     PARAM_A                 ; byte_offset
        lda     _current_room
        jsr     _get_room_info          ; A:X = RoomInfo* or 0:0
        sta     ptr1
        stx     ptr1+1
        ora     ptr1+1
        beq     @defaults

        ldy     #RI_FLAGS
        lda     (ptr1),y
        and     #ROOM_FLAG_HAS_MASK
        bne     @has_mask
        ; no mask in this room: masking off, and forget the window
        lda     #0
        jsr     pusha                   ; byte_offset
        lda     #0
        jsr     pusha                   ; enable
        lda     #0
        jsr     pusha                   ; bank
        lda     #0                      ; old offset (don't care)
        jsr     _rom_mask_load_wide
        lda     #$FF
        sta     _wide_mask_slice_off
        lda     #0
        sta     _mask_buf_valid
        rts

@has_mask:
        ldy     #RI_MASK_BPR
        lda     (ptr1),y
        bne     :+
        lda     #DEFAULT_BPR
:       sta     MASK_BPR
        ldy     #RI_MASK_OFFSET_HI
        lda     (ptr1),y
        sta     MASK_OFFSET_HI
        ldx     #$80                    ; ROML
        ldy     #RI_FLAGS
        lda     (ptr1),y
        and     #ROOM_FLAG_MASK_IN_ROMH
        beq     :+
        ldx     #$A0                    ; ROMH
:       stx     MASK_BASE_HI
        ldy     #RI_MASK_BANK
        lda     (ptr1),y
        bne     @load                   ; A = bank
        lda     #DEFAULT_BANK
        bne     @load                   ; always

@defaults:
        lda     #DEFAULT_BPR
        sta     MASK_BPR
        lda     #0
        sta     MASK_OFFSET_HI
        lda     #$80
        sta     MASK_BASE_HI
        lda     #DEFAULT_BANK

@load:
        ; rom_mask_load_wide(byte_offset, enable, bank, old): push three,
        ; the fourth in A
        pha                             ; bank
        lda     PARAM_A
        jsr     pusha                   ; byte_offset (pusha keeps X, not Y)
        lda     PARAM_B
        jsr     pusha                   ; enable
        pla
        jsr     pusha                   ; bank
        lda     #$FF                    ; old = $FF unless the buffer is valid
        ldx     _mask_buf_valid
        beq     :+
        lda     _wide_mask_slice_off
:       jsr     _rom_mask_load_wide
        ; the wrapper re-staged PARAM_A/PARAM_B from the pushed values
        ldx     #$FF
        lda     PARAM_B
        sta     _mask_buf_valid
        beq     @store                  ; disabled: no window
        ldx     PARAM_A
@store:
        stx     _wide_mask_slice_off
        rts
.endproc
