; Scroll ROM Module - Coarse scroll implementations
; Bank 8 - executes directly from ROM
;
; These routines shift 18 rows of bitmap (game area)
; when fine scroll wraps around (0->7 or 7->0)


; Define explicit ZP addresses for ROM code
; Using addresses $90-$9F which are KERNAL RS-232 area, safe for games
; These are completely separate from cc65 runtime ZP variables
ptr1   = $90      ; 2 bytes ($90-$91)
ptr2   = $92      ; 2 bytes ($92-$93)
tmp1   = $94
tmp2   = $95

; Memory addresses
BITMAP_ADDR = $2000
SCREEN_RAM  = $0400
COLOR_RAM   = $D800

.include "game_limits.inc"      ; GAME_VSP / GAME_UI_GAP
.include "scroll_speed_addr.inc" ; SPEED_LEFT / SPEED_RIGHT (bank 4, generated)

.segment "CODE"

; ============================================================================
; Row base addresses (pre-computed for 18 rows)
; ============================================================================

; Bitmap rows: base + row * 320
bmp_row_lo:
    .byte <($2000+0*320), <($2000+1*320), <($2000+2*320), <($2000+3*320)
    .byte <($2000+4*320), <($2000+5*320), <($2000+6*320), <($2000+7*320)
    .byte <($2000+8*320), <($2000+9*320), <($2000+10*320), <($2000+11*320)
    .byte <($2000+12*320), <($2000+13*320), <($2000+14*320), <($2000+15*320)
    .byte <($2000+16*320), <($2000+17*320)

bmp_row_hi:
    .byte >($2000+0*320), >($2000+1*320), >($2000+2*320), >($2000+3*320)
    .byte >($2000+4*320), >($2000+5*320), >($2000+6*320), >($2000+7*320)
    .byte >($2000+8*320), >($2000+9*320), >($2000+10*320), >($2000+11*320)
    .byte >($2000+12*320), >($2000+13*320), >($2000+14*320), >($2000+15*320)
    .byte >($2000+16*320), >($2000+17*320)

; Screen/Color rows: base + row * 40
scr_row_lo:
    .byte <($0400+0*40), <($0400+1*40), <($0400+2*40), <($0400+3*40)
    .byte <($0400+4*40), <($0400+5*40), <($0400+6*40), <($0400+7*40)
    .byte <($0400+8*40), <($0400+9*40), <($0400+10*40), <($0400+11*40)
    .byte <($0400+12*40), <($0400+13*40), <($0400+14*40), <($0400+15*40)
    .byte <($0400+16*40), <($0400+17*40)

scr_row_hi:
    .byte >($0400+0*40), >($0400+1*40), >($0400+2*40), >($0400+3*40)
    .byte >($0400+4*40), >($0400+5*40), >($0400+6*40), >($0400+7*40)
    .byte >($0400+8*40), >($0400+9*40), >($0400+10*40), >($0400+11*40)
    .byte >($0400+12*40), >($0400+13*40), >($0400+14*40), >($0400+15*40)
    .byte >($0400+16*40), >($0400+17*40)

col_row_lo:
    .byte <($D800+0*40), <($D800+1*40), <($D800+2*40), <($D800+3*40)
    .byte <($D800+4*40), <($D800+5*40), <($D800+6*40), <($D800+7*40)
    .byte <($D800+8*40), <($D800+9*40), <($D800+10*40), <($D800+11*40)
    .byte <($D800+12*40), <($D800+13*40), <($D800+14*40), <($D800+15*40)
    .byte <($D800+16*40), <($D800+17*40)

col_row_hi:
    .byte >($D800+0*40), >($D800+1*40), >($D800+2*40), >($D800+3*40)
    .byte >($D800+4*40), >($D800+5*40), >($D800+6*40), >($D800+7*40)
    .byte >($D800+8*40), >($D800+9*40), >($D800+10*40), >($D800+11*40)
    .byte >($D800+12*40), >($D800+13*40), >($D800+14*40), >($D800+15*40)
    .byte >($D800+16*40), >($D800+17*40)

; ============================================================================
; Coarse shifts (rebased from scroll_speedcode_WIP.patch, then made
; row by row).  The whole shift — per row: bitmap 312 B, screen and
; colour 39 B each, top to bottom — is bank 4 speedcode (gfx/scroll_speed.s),
; reached through the bank-hop stub h_spd_* in the RAM helper.  The edge
; column (39 going left, 0 going right) is never written; the caller's column
; load refills it, as with the old per-row shift.
; ============================================================================

; camera right: content moves left, column 39 is the new one
_scroll_coarse_left_impl  = h_spd_l
; camera left: content moves right, column 0 is the new one
_scroll_coarse_right_impl = h_spd_r

; ============================================================================
; _scroll_update_impl: Update scroll state based on actor position
; param_x ($CF00-$CF01) = actor_x (16-bit)
; param_y ($CF02-$CF03) = room_width (16-bit)
; param_a ($CF04) = scroll_enabled (if 0, just return)
; Returns: result ($CF08) = fine scroll value (0-7)
;
; Scroll state stored in fixed RAM:
;   $CFEA-$CFEB = scroll_x (16-bit)
; ============================================================================
.export _scroll_update_impl

; Parameter locations
PARAM_X_LO   = $CF00
PARAM_X_HI   = $CF01
PARAM_Y_LO   = $CF02      ; room_width
PARAM_Y_HI   = $CF03
PARAM_A      = $CF04      ; scroll_enabled
RESULT       = $CF08

; Scroll state in RAM
SCROLL_X_LO  = $CFEA
SCROLL_X_HI  = $CFEB
PREV_COARSE  = $CFDA      ; Previous scroll_x >> 2 (character column)

; Additional result values
RESULT2      = $CF09      ; Coarse scroll direction: 0=none, 1=left(load right), 2=right(load left)
RESULT3      = $CF0A      ; Column number to load (0-79)

; VIC register
VIC_CTRL2    = $D016

.proc _scroll_update_impl
    ; Check if scroll enabled
    lda PARAM_A
    bne @scroll_active
    jmp @done_no_scroll
@scroll_active:
    ; Clear coarse scroll result (0 = no coarse scroll needed)
    lda #0
    sta RESULT2

    ; Calculate target_x = actor_x - 80
    ; target in tmp1:tmp2 (lo:hi)
    sec
    lda PARAM_X_LO
    sbc #80
    sta tmp1
    lda PARAM_X_HI
    sbc #0
    sta tmp2

    ; If target < 0, clamp to 0
    bpl @check_max
    lda #0
    sta tmp1
    sta tmp2
    jmp @do_smooth

@check_max:
    ; Check if target > room_width - 160
    ; max_scroll = room_width - 160 (40 columns × 4 multicolor pixels visible)
    sec
    lda PARAM_Y_LO
    sbc #160            ; 160 multicolor pixels visible
    sta ptr1            ; max_scroll lo
    lda PARAM_Y_HI
    sbc #0
    sta ptr1+1          ; max_scroll hi

    ; If target > max_scroll, clamp
    ; Compare target (tmp1:tmp2) with max (ptr1:ptr1+1)
    lda tmp2
    cmp ptr1+1
    bcc @do_smooth      ; target_hi < max_hi, no clamp
    bne @clamp_max      ; target_hi > max_hi, clamp
    lda tmp1
    cmp ptr1
    bcc @do_smooth      ; target_lo < max_lo
    beq @do_smooth      ; equal is ok
@clamp_max:
    lda ptr1
    sta tmp1
    lda ptr1+1
    sta tmp2

@do_smooth:
    ; SCUMM-faithful scroll: 4 multicolor pixels/frame (= 8 hires = 1 char cell)
    ; This matches ScummVM's camera._cur.x ± 8 per frame.
    ; With step=4, fine scroll is always 0. Coarse scroll detection uses
    ; character column (scroll_x >> 2) comparison instead of fine wrap.

    ; Save previous coarse column for change detection
    ; MUST NOT touch tmp1/tmp2 (they hold the target)
    ; scroll_x max ~320, so HI is 0 or 1.
    ; (scroll_x >> 2) = (LO >> 2) + (HI ? 64 : 0)
    lda SCROLL_X_LO
    lsr
    lsr                 ; A = LO >> 2
    ldx SCROLL_X_HI
    beq :+
    clc
    adc #64             ; HI=1 contributes 256/4=64
:   sta PREV_COARSE

    ; Compare scroll_x with target
    lda SCROLL_X_HI
    cmp tmp2
    bcc @scroll_up      ; scroll_hi < target_hi
    bne @scroll_down    ; scroll_hi > target_hi
    lda SCROLL_X_LO
    cmp tmp1
    bcc @scroll_up      ; scroll_lo < target_lo
    bne @scroll_down    ; scroll_lo > target_lo
    jmp @no_move        ; equal, no change needed

@scroll_down:
    ; scroll_x -= 4 (SCUMM-faithful: 1 char cell per frame)
    sec
    lda SCROLL_X_LO
    sbc #4
    sta SCROLL_X_LO
    lda SCROLL_X_HI
    sbc #0
    sta SCROLL_X_HI
    bcc @snap_to_target ; Underflow — snap to target

    ; Check if we went below target
    lda SCROLL_X_HI
    cmp tmp2
    bcc @snap_to_target ; scroll_hi < target_hi
    bne @check_coarse
    lda SCROLL_X_LO
    cmp tmp1
    bcs @check_coarse   ; scroll_lo >= target_lo
@snap_to_target:
    lda tmp1
    sta SCROLL_X_LO
    lda tmp2
    sta SCROLL_X_HI
    jmp @check_coarse

@scroll_up:
    ; scroll_x += 4 (SCUMM-faithful: 1 char cell per frame)
    clc
    lda SCROLL_X_LO
    adc #4
    sta SCROLL_X_LO
    lda SCROLL_X_HI
    adc #0
    sta SCROLL_X_HI

    ; Check if we went above target
    lda SCROLL_X_HI
    cmp tmp2
    bcc @check_coarse   ; scroll_hi < target_hi, ok
    bne @snap_to_target2
    lda SCROLL_X_LO
    cmp tmp1
    bcc @check_coarse   ; scroll_lo < target_lo, ok
    beq @check_coarse   ; equal, ok
@snap_to_target2:
    lda tmp1
    sta SCROLL_X_LO
    lda tmp2
    sta SCROLL_X_HI

@check_coarse:
    ; Compute new coarse column = scroll_x >> 2
    lda SCROLL_X_HI
    lsr
    sta tmp1
    lda SCROLL_X_LO
    ror
    lsr                 ; A = new coarse column

    ; Compare with previous coarse column
    cmp PREV_COARSE
    beq @no_move        ; Same column — no coarse scroll needed

    ; Coarse column changed — determine direction
    bcs @coarse_right   ; new > prev: scrolled right (camera panning right)

    ; Scrolled left (camera panning left): bitmap shifts right, load left column
    jsr _scroll_coarse_right_impl
    lda #2
    sta RESULT2
    ; Column to load = new scroll_x >> 2
    lda SCROLL_X_HI
    lsr
    sta tmp1
    lda SCROLL_X_LO
    ror
    lsr
    sta RESULT3
    jmp @apply_scroll

@coarse_right:
    ; Scrolled right (camera panning right): bitmap shifts left, load right column
    jsr _scroll_coarse_left_impl
    lda #1
    sta RESULT2
    ; Column to load = (scroll_x >> 2) + 39
    lda SCROLL_X_HI
    lsr
    sta tmp1
    lda SCROLL_X_LO
    ror
    lsr
    clc
    adc #39
    sta RESULT3
    jmp @apply_scroll

@no_move:
    ; No scroll change this frame
    lda #0
    sta RESULT2

@apply_scroll:
    ; Fine scroll is always 0 with step=4 (full character steps)
    lda #0
    sta RESULT
    ; (No $D016 write: switch_to_bitmap sets $18 every main-loop pass.  This
    ; used to store $10 -- 38 columns -- at whatever raster line it ran.)
    rts

@done_no_scroll:
    ; scroll disabled, return 0 for both results
    ; CRITICAL: Must also clear RESULT2 (coarse scroll direction) to prevent
    ; stale non-zero values from triggering rom_scroll_load_wide_col after
    ; transitioning from a wide room to a single-screen room.
    ; The column loader calls the RAM helper at $0A00 which is overwritten
    ; by load_view's decompression buffer — executing stale data causes JAM.
    lda #0
    sta RESULT
    sta RESULT2
    rts
.endproc

; ============================================================================
; _scroll_load_wide_col_impl: Load column from wide view ROM to screen
; param_a ($CF04) = wide column (0-79)
; param_b ($CF05) = screen column (0-39)
;
; CRITICAL: Cannot switch banks while executing from ROM!
; This function sets up parameters, then calls a RAM helper at $0280
; that does the actual bank switching and copying.
; ============================================================================
.export _scroll_load_wide_col_impl
.export _scroll_install_helper

; EasyFlash registers
EASYFLASH_BANK    = $DE00
EASYFLASH_CONTROL = $DE02
EF_8K_MODE        = $06
EF_16K_MODE       = $07
EF_BANK_SHADOW    = $DF00   ; rom/efshadow.inc (ROM module: not .include'd)
EF_MODE_SHADOW    = $DF01
EF_KILL           = $04

; ZP locations for this function - use $F0-$F5 (RS-232 area, safe for games)
; Avoids cc65 runtime ($02-$0D) and ptr1/ptr2 ($FB-$FE)
ZP_SRC_LO   = $F1       ; Source pointer in ROM
ZP_SRC_HI   = $F2
ZP_BANK     = $F3       ; Bank number (9 or 10)

PARAM_B     = $CF05
PARAM_C     = $CF06         ; param_c (also used as PARAM_BASE_BANK)
PARAM_D     = $CF07         ; param_d
PARAM_BASE_BANK = $CF06     ; Base bank for wide view (9 for dock, 12 for archway)

; RAM helper location
; CRITICAL: Must NOT overlap with:
;   - Mask buffer at $C000-$CC1F
;   - Actor state at $CB80-$CBC7, VM globals at $CC20-$CE1F
;   - Actor save buffers at $C900-$CC1F
;   - Room bundle at $CC20+
; Place helpers at $0A00 (after used sprites, above sprite block writes)
; load_view's ROM copier buffer historically claimed $0B00-$1CFF (today's
; sweep writes $0B40-$1C3F) — helpers should stay below $0B00.  The mask
; helper VIOLATES this: it spans $0AC2-$0B3E, so its last 63 bytes sit in
; the claimed zone (clear of today's $0B40 sweep by one byte, with no
; margin for any future $0B00+ writer).  The wide-mask RAM helper that lived
; there is Bank 18's now (gfx/mask_wide_rom.s) and ends below $0B40.
; Sprite blocks 32-38 ($0800-$09BF) are used by the game. Block 39 ($09C0)
; gets overwritten by sprite operations, so helpers must start at $0A00.
RAM_HELPER  = $0A00
; Lights mask (rom/romcall.h LIGHTS_MASK, docs/archive/plan_lights.md): the last
; byte before MASK_HELPER.  $FF = lit, $00 = dark; the column helper and
; objimg_draw AND every screen/colour byte with it.  game/lights.s keeps it
; in step with VAR_CURRENT_LIGHTS.
LIGHTS_MASK = $0AC1
; The lit rectangle (rom/romcall.h): world columns [FL_WC0, FL_WC1) x rows
; [FL_R0, FL_R1).  Lit room: 0,$FF,0,25; dark: empty; flashlight: the
; window.  Set by the helper install (from Var[9]) and game/lights.s.
FL_WC0      = $0B3C
FL_WC1      = $0B3D
FL_R0       = $0B3E
FL_R1       = $0B3F
FL_COLONLY  = $0B3A   ; 1 = colour-only column load (rom/romcall.h)
FL_STUB     = $0B00   ; lights colour-only stub, $0B00-$0B1F (after the 59 B mask helper)

.proc _scroll_load_wide_col_impl
.if ::GAME_LIGHTS
    lda #0
    sta FL_COLONLY      ; a full column (bitmap too)
lc_entry:
.endif
    ; --- Table-driven column lookup ---
    ; Column index tables (populated by _scroll_load_col_index_impl at
    ; room load; RELOCATED $1B20/$1BC0 -> $172E/$17CE 2026-07-26,
    ; high-RAM step 3 — into the space DLG_DYN_TEXT vacated.  Still
    ; inside the rom_copier sweep zone like the old home: the expander
    ; repopulates them after every sweep, same as before.  The vacated
    ; $1B20-$1C5F now hosts the walkbox BFS scratch + obj-table reserve):
    ;   COL_BANK_TABLE[col] = bank number    (128 bytes at $172E)
    ;   COL_SLOT_TABLE[col] = slot 0-44      (128 bytes at $17AE; 512-px rooms max,
    ;   build_crt asserts it)
    ; Slot-to-offset tables (precomputed in ROM):
    ;   slot_offset_lo[slot], slot_offset_hi[slot]
    ;
    ; ROM address = $8000 + slot_offset[slot]

    COL_BANK_TABLE = $172E
    COL_SLOT_TABLE = $17AE

    ; Look up bank from column index table
    ldx PARAM_A                  ; wide_col (0-159)
    lda COL_BANK_TABLE,x
    sta ZP_BANK

    ; Look up slot, then convert to ROM address.
    lda COL_SLOT_TABLE,x
    tax                          ; X = slot
    ; Wide+fullscreen rooms pack columns at a 256-byte slot stride (250 B of
    ; data + 6 B pad), so slot→ROM offset is simply slot*256 → hi=slot, lo=0,
    ; no table needed.  Normal 18-row rooms use the precomputed slot*180 table.
    ; HELPER_ROWS (25 vs 18) selects which; it is set by load_wide_view before
    ; the column loop and matches the bank packing in build_crt.py.
    lda HELPER_ROWS
    cmp #25
    beq @fs_slot_offset
    lda slot_offset_lo,x
    sta ZP_SRC_LO
    lda slot_offset_hi,x
    clc
    adc #$80                     ; + $8000 ROM base
    sta ZP_SRC_HI
    jmp @setup_dest
@fs_slot_offset:
    lda #0                       ; slot*256 low byte = 0
    sta ZP_SRC_LO
    txa                          ; A = slot
    clc
    adc #$80                     ; slot*256 high byte ($00..$1F) + $8000 ROM base
    sta ZP_SRC_HI

@setup_dest:
    ; Get screen column for destination
    lda PARAM_B
    cmp #40
    bcc @col_ok
    rts                 ; Invalid screen column
@col_ok:
    ; The RAM helper walks the rows from this start cell (screen column,
    ; $0283, fixed RAM; the
    ; $0281-$0283 history: name_helper moved away 2026-05-11, $CFB0 collided
    ; with VM comm bytes, $02BD overwrote a trampoline).
    sta $0283

.if ::GAME_LIGHTS
    ; Lights: the column's screen/colour bytes are kept only if its WORLD
    ; column lies inside the lit rectangle [FL_WC0, FL_WC1) (world, so a
    ; column scrolled in mid-pass is judged against the window where it
    ; stands in the room).  The helper ANDs them with LIGHTS_MASK.
    ldx #0
    lda PARAM_A
    cmp FL_WC0
    bcc :+
    cmp FL_WC1
    bcs :+
    dex
:   stx LIGHTS_MASK
.endif

.if ::GAME_LIGHTS
    ; Rows: only [FL_R0, FL_R1) may show lit.  A column partly lit (the
    ; flashlight window) is written black whole, then its lit rows alone are
    ; copied in; a colour-only load (game/lights.s lighting a window column,
    ; the bitmap on screen being the room's already) copies just those rows.
    ; No cell outside the window is ever written lit, not even for an instant
    ; (copying every row and clearing the outside ones afterwards flashed a
    ; full-height column for a frame now and then).
    lda FL_COLONLY
    bne lc_rows
    lda LIGHTS_MASK
    beq lc_full             ; unlit column: the helper writes it black
    lda FL_R0
    bne lc_part
    jsr fl_r1e
    cmp HELPER_ROWS
    beq lc_full             ; every row lit
lc_part:
    lda #0
    sta LIGHTS_MASK         ; bitmap + black screen/colour
    lda ZP_SRC_LO
    pha
    lda ZP_SRC_HI
    pha
    jsr RAM_HELPER
    pla
    sta ZP_SRC_HI
    pla
    sta ZP_SRC_LO
    dec LIGHTS_MASK         ; $FF again: the lit rows
lc_rows:
    lda LIGHTS_MASK
    beq lc_ret              ; not a lit column
    jsr fl_r1e
    cmp FL_R0
    beq lc_ret              ; no lit rows
    bcc lc_ret
    ; source: past the HELPER_ROWS*8 bitmap bytes and the R0 unlit rows
    lda HELPER_ROWS
    asl a
    asl a
    asl a                   ; 144 or 200
    clc
    adc FL_R0               ; + R0 (<= 18): fits a byte
    jsr fl_src_add
    lda #>$0400
    jsr fl_rows
    ; colour bytes: past the rest of the screen bytes, then R0 again
    jsr fl_r1e
    eor #$FF
    sec
    adc HELPER_ROWS         ; HELPER_ROWS - r1
    clc
    adc FL_R0
    jsr fl_src_add
    lda #>$D800
    jsr fl_rows
lc_ret:
    rts
lc_full:
.endif
    ; Call RAM helper to do the actual bank switch and copy
    ; Parameters: ZP_SRC, ZP_BANK in ZP; screen_col in $0283
    jsr RAM_HELPER
    rts
.endproc

.if GAME_LIGHTS
; A = min(FL_R1, HELPER_ROWS): the end of the column's lit rows
fl_r1e:
    lda FL_R1
    cmp HELPER_ROWS
    bcc :+
    lda HELPER_ROWS
:   rts

; ZP_SRC += A
fl_src_add:
    clc
    adc ZP_SRC_LO
    sta ZP_SRC_LO
    bcc :+
    inc ZP_SRC_HI
:   rts

; A = page ($04 screen, $D8 colour): copy rows [FL_R0, r1e) of the column
; from ZP_SRC through the helper's byte loop (FL_STUB maps the bank).  The
; loop runs from row X until X == HELPER_ROWS, so that is r1e meanwhile.
; R0 < 18 (the window is clipped to the view), so no UI-gap row is skipped
; on the way to the start cell.
fl_rows:
    sta h_page+1
    lda HELPER_SCR_COL
    sta ZP_ROW_LO
    lda #0
    sta ZP_ROW_HI
    ldx FL_R0
    beq @go
@add:
    lda ZP_ROW_LO
    clc
    adc #40
    sta ZP_ROW_LO
    bcc :+
    inc ZP_ROW_HI
:   dex
    bne @add
@go:
    lda HELPER_ROWS
    pha
    jsr fl_r1e
    sta HELPER_ROWS
    ldx FL_R0
    jsr FL_STUB
    pla
    sta HELPER_ROWS
    rts
.endif


.if GAME_LIGHTS
; _scroll_light_col_impl (SCROLL8_FUNC_LIGHT_COL, slot 14): a column's screen
; + colour bytes only, through FL_STUB, under the same lit-rectangle rules.
.export _scroll_light_col_impl
_scroll_light_col_impl:
    lda #1
    sta FL_COLONLY
    jmp _scroll_load_wide_col_impl::lc_entry
.endif

; ============================================================================
; _scroll_install_helper: Install RAM helper at $0280
; Called once at startup from game code
; Helper computes row addresses on the fly (no tables) to stay small
; ============================================================================
.proc _scroll_install_helper
    ; Install scroll column helper
    ldx #0
@copy_scroll:
    lda helper_rom,x
    sta RAM_HELPER,x
    inx
    cpx #helper_end - helper_code
    bne @copy_scroll

    ; (the wide-mask RAM helper is installed by Bank 18 on first use)
.if ::GAME_LIGHTS
    ldx #fl_stub_end - fl_stub - 1
:   lda fl_stub_rom,x
    sta FL_STUB,x
    dex
    bpl :-
    ; Lights (docs/archive/plan_lights.md §4.8): every load_wide_view reinstalls
    ; the helper, after the room's entry scripts ran, so set the lit
    ; rectangle from VAR_CURRENT_LIGHTS here: a dark room paints black from
    ; its first column, with no lit frame.  Lit (bit 1, room_lights_on) =
    ; every cell; otherwise none -- game/lights.s adds the flashlight window
    ; on its next pass.
    lda #0
    sta FL_WC0
    sta FL_R0
    tax                 ; X = WC1 = R1 = 0: empty
    tay
    lda VAR_CURRENT_LIGHTS_ADDR
    and #2
    beq :+
    dex                 ; WC1 = $FF: every column
    ldy #25             ; R1 = 25: every row
:   stx FL_WC1
    sty FL_R1
.endif
    rts
.endproc

; RAM helper code - gets copied to $0280
; Reads from ZP_BANK, ZP_SRC_LO/HI (in ZP), and $0283/$0284 (fixed RAM)
; Computes row addresses on the fly (no tables)
;
; ZP usage: $F4-$F7 = row base and dest pointer (RS-232 area, safe for games)
; NO cc65 imports - all addresses explicit to avoid config mismatches
ZP_ROW_LO = $F4
ZP_ROW_HI = $F5
ZP_DST_LO = $F6
ZP_DST_HI = $F7

; Fixed RAM for parameters (set by ROM code).  Relocated 2026-05-13 from
; $CFB0-$CFB2 — the old home collided with VM comm-area slots
; VM_TALKCOLOR_VALUE / VM_STOP_WALK_ACTOR / VM_CLASSOFIS_OBJ_LO, so every
; scrolled column corrupted whichever VM write was pending at that frame.
; Lives in the name_helper's old turf (relocated 2026-05-11 to $1420), well
; below the KERNAL keyboard-decode vector at $028F-$0290.
HELPER_SCR_COL = $0283  ; start cell: the screen column
; Rows to copy per column: 18 (normal 144px room) or 25 (wide+fullscreen, 200px).
; Set by load_wide_view() from _room_fullscreen before the 40-column loop.  A
; 25-row column is 250 bytes (200 bitmap + 25 screen + 25 color); the source
; stream is read linearly so this count drives all three copy loops in lockstep
; with extract_column() in tools/build/build_room.py.
; WARNING: $0283-$0284 are owned by this column helper.  $0283 is
; recomputed by _scroll_load_wide_col_impl before every column load, but
; HELPER_ROWS ($0284) persists from load_wide_view between coarse scrolls.
; OP_DRAW_OBJECT used to alias $0281-$0285 here and its x_hi byte clobbered
; HELPER_ROWS -> next blit overran the bitmap into MAIN code (alley crash
; after the Fester cutscene).  Do NOT let any other subsystem
; share $0283-$0284.  drawObject now lives at $02BF-$02C3 (vm_fetch.s).
HELPER_ROWS    = $0284

helper_rom:                     ; the ROM copy; assembled to run at RAM_HELPER
.org RAM_HELPER
helper_code:
    ; Select source bank
    lda ZP_BANK
    sta EASYFLASH_BANK
    lda #EF_8K_MODE
    sta EASYFLASH_CONTROL

    ; Rows are walked by CELL index: cell = start + 40*row.  Bitmap =
    ; $2000 + 8*cell, screen = $0400 + cell, colour = $D800 + cell.  Source: HELPER_ROWS x 8 bitmap bytes, then
    ; HELPER_ROWS screen bytes, then HELPER_ROWS colour bytes.

    ; === bitmap: 8 bytes per row ===
    jsr h_cinit
h_bmp_loop:
    lda ZP_ROW_LO       ; DST = cell*8 + $2000 (cell < 1024: hi < $20)
    asl
    sta ZP_DST_LO
    lda ZP_ROW_HI
    rol
    asl ZP_DST_LO
    rol
    asl ZP_DST_LO
    rol
    ora #$20
    sta ZP_DST_HI
    ldy #7
h_copy8:
    lda (ZP_SRC_LO),y
    sta (ZP_DST_LO),y
    dey
    bpl h_copy8
    lda ZP_SRC_LO       ; source += 8
    clc
    adc #8
    sta ZP_SRC_LO
    bcc h_nc1
    inc ZP_SRC_HI
h_nc1:
    jsr h_cstep
    bne h_bmp_loop

    ; === screen RAM, then colour RAM: 1 byte per row ===
    lda #>$0400
    jsr h_bytes
    lda #>$D800
    jsr h_bytes

    ; Re-enable Bank 8 for return to ROM caller
h_tail:                         ; (lights stub tail-jumps here)
    lda #8
    sta EASYFLASH_BANK
    lda #EF_16K_MODE
    sta EASYFLASH_CONTROL
    rts

; ---- bank hop to the bank 4 shift speedcode (gfx/scroll_speed.s).  Bank 8
; ROML code cannot switch banks itself (it would unmap the code it runs), so
; the coarse shift jsr's here.  16K mode stays on; shadow first, as the IRQ
; epilogue restores the mapping from it (rom/efshadow.inc rule 1) — the
; shift runs with I=1 today, so this is belt and braces.
h_spd_l:
    lda #4
    sta EF_BANK_SHADOW
    sta EASYFLASH_BANK
    jsr SPEED_LEFT
    jmp h_spd_back
h_spd_r:
    lda #4
    sta EF_BANK_SHADOW
    sta EASYFLASH_BANK
    jsr SPEED_RIGHT
h_spd_back:
    lda #8
    sta EF_BANK_SHADOW
    sta EASYFLASH_BANK
    rts

; A = page of the base ($04 screen, $D8 colour)
h_bytes:
    sta h_page+1
    jsr h_cinit
h_byte_loop:
    lda ZP_ROW_LO
    sta ZP_DST_LO
    lda ZP_ROW_HI
    clc
h_page:
    adc #$04            ; (patched: base page)
    sta ZP_DST_HI
    ldy #0
    lda (ZP_SRC_LO),y
.if GAME_LIGHTS
    and LIGHTS_MASK     ; $00 while the room is dark (docs/archive/plan_lights.md)
.endif
    sta (ZP_DST_LO),y
    inc ZP_SRC_LO
    bne h_nc2
    inc ZP_SRC_HI
h_nc2:
    jsr h_cstep
    bne h_byte_loop
    rts

; cell = start cell, row counter X = 0
h_cinit:
    lda HELPER_SCR_COL
    sta ZP_ROW_LO
    lda #0
    sta ZP_ROW_HI
    tax
    rts
; cell += 40, X += 1; Z=1 when X == HELPER_ROWS
h_cstep:
    lda ZP_ROW_LO
    clc
    adc #40
    sta ZP_ROW_LO
    bcc h_cs1
    inc ZP_ROW_HI
h_cs1:
    inx
    cpx HELPER_ROWS
    rts
helper_end:
.reloc

.if GAME_LIGHTS
; The lights row stub: maps the column's bank and runs the helper's byte
; loop from row X (fl_rows sets ZP_SRC, ZP_ROW, h_page and HELPER_ROWS);
; returns through the helper's bank-8 tail.
fl_stub_rom:
.org FL_STUB
fl_stub:
    lda ZP_BANK
    sta EASYFLASH_BANK
    lda #EF_8K_MODE
    sta EASYFLASH_CONTROL
    jsr h_byte_loop
    jmp h_tail
fl_stub_end:
.reloc
.assert fl_stub_end <= FL_STUB + 32, error, "lights stub overflows $0B00-$0B1F"
.endif

; ============================================================================
; Wide-room z-mask loading left this bank on 2026-11-07: the column-format
; loader is gfx/mask_wide_rom.s in Bank 18 (ROOMLOAD_FUNC_MASK_WIDE), with a
; 62-byte RAM helper at MASK_HELPER.  The scroll helper above still has to
; stay below that slot.
; ============================================================================
MASK_HELPER = $0AC2
.assert (helper_end - helper_code) <= (MASK_HELPER - RAM_HELPER), error, "scroll RAM helper overflows into MASK_HELPER"
.if GAME_LIGHTS
.assert (helper_end - helper_code) <= (LIGHTS_MASK - RAM_HELPER), error, "scroll RAM helper overflows into LIGHTS_MASK"
.endif


; ============================================================================
; _scroll_load_col_index_impl: Load column index from bank 8 ROMH
; Reads compact range data from $A000 (ROMH of scroll ROM bank),
; expands to flat tables at COL_BANK_TABLE ($172E) and COL_SLOT_TABLE ($17CE)
; (relocated from $1B20/$1BC0 2026-07-26 — see the comment in
; _scroll_load_wide_col_impl).
;
; Input: PARAM_A ($CF04) = scumm_id of room to load
; Bank 8 ROMH data format:
;   For each room: scumm_id(1), num_ranges(1), [first_col(1), bank(1), first_slot(1)] × N
;   Terminator: scumm_id = 0
; ============================================================================
.export _scroll_load_col_index_impl
.proc _scroll_load_col_index_impl
    COL_BANK_TABLE = $172E
    COL_SLOT_TABLE = $17AE
    COL_INDEX_BASE = $A000       ; ROMH of bank 8

    ; We're already executing from bank 8 ROML in 16K mode,
    ; so bank 8 ROMH is visible at $A000.
    lda PARAM_A
    sta $F0                      ; target scumm_id

    ; Scan index for matching scumm_id
    lda #<COL_INDEX_BASE
    sta $F1
    lda #>COL_INDEX_BASE
    sta $F2                      ; $F1/$F2 = scan pointer

@scan:
    ldy #0
    lda ($F1),y                  ; read scumm_id
    beq @done                    ; terminator (0) = not found
    cmp $F0
    beq @found
    ; Skip this room: advance by 2 + num_ranges * 3
    iny
    lda ($F1),y                  ; num_ranges
    ; Compute skip = 2 + num_ranges * 3
    sta $F3                      ; temp = num_ranges
    asl                          ; * 2
    clc
    adc $F3                      ; + num_ranges = * 3
    clc
    adc #2                       ; + 2 (scumm_id + num_ranges bytes)
    ; Advance pointer
    clc
    adc $F1
    sta $F1
    bcc @scan
    inc $F2
    jmp @scan

@found:
    ; $F1/$F2 points to the matching room entry
    iny                          ; Y=1: num_ranges
    lda ($F1),y
    sta $F3                      ; num_ranges
    iny                          ; Y=2: first range

    ; Process each range: (first_col, bank, first_slot)
    ; Expand to flat tables at COL_BANK_TABLE and COL_SLOT_TABLE
@range_loop:
    lda $F3
    beq @done
    ; Read range entry
    lda ($F1),y                  ; first_col
    sta $F4                      ; range_start_col
    iny
    lda ($F1),y                  ; bank
    sta $F5                      ; range_bank
    iny
    lda ($F1),y                  ; first_slot
    sta $F6                      ; range_start_slot
    iny
    sty $F7                      ; save Y for next range

    ; Determine range end: peek at next range's first_col, or use 255 for last range
    dec $F3                      ; ranges_remaining - 1
    lda $F3
    beq @last_range
    ; Next range's first_col = ($F1),Y
    lda ($F1),y                  ; peek next first_col
    jmp @fill_range
@last_range:
    lda #128                     ; fill to max column (128 = 512-px rooms; MI1 max 504)

@fill_range:
    ; Fill tables from $F4 (start_col) to A-1 (end_col exclusive)
    sta $F8                      ; end_col (exclusive)
    ldx $F4                      ; X = current col
    lda $F6                      ; A = current slot
@fill_loop:
    cpx $F8
    bcs @fill_done
    sta COL_SLOT_TABLE,x         ; slot
    pha
    lda $F5
    sta COL_BANK_TABLE,x         ; bank
    pla
    clc
    adc #1                       ; next slot
    inx
    jmp @fill_loop
@fill_done:
    ldy $F7                      ; restore Y
    jmp @range_loop

@done:
    rts
.endproc


; ============================================================================
; Slot-to-offset lookup tables for column-level packing
; slot_offset = slot * 180, precomputed for slots 0-44
; ROM address = $8000 + slot_offset_hi:slot_offset_lo
; ============================================================================

.rodata

; Low bytes of (slot * 180) for slots 0-44
slot_offset_lo:
    .byte $00, $B4, $68, $1C, $D0  ; slots 0-4
    .byte $84, $38, $EC, $A0, $54  ; slots 5-9
    .byte $08, $BC, $70, $24, $D8  ; slots 10-14
    .byte $8C, $40, $F4, $A8, $5C  ; slots 15-19
    .byte $10, $C4, $78, $2C, $E0  ; slots 20-24
    .byte $94, $48, $FC, $B0, $64  ; slots 25-29
    .byte $18, $CC, $80, $34, $E8  ; slots 30-34
    .byte $9C, $50, $04, $B8, $6C  ; slots 35-39
    .byte $20, $D4, $88, $3C, $F0  ; slots 40-44

; High bytes of (slot * 180) for slots 0-44
slot_offset_hi:
    .byte $00, $00, $01, $02, $02  ; slots 0-4
    .byte $03, $04, $04, $05, $06  ; slots 5-9
    .byte $07, $07, $08, $09, $09  ; slots 10-14
    .byte $0A, $0B, $0B, $0C, $0D  ; slots 15-19
    .byte $0E, $0E, $0F, $10, $10  ; slots 20-24
    .byte $11, $12, $12, $13, $14  ; slots 25-29
    .byte $15, $15, $16, $17, $17  ; slots 30-34
    .byte $18, $19, $1A, $1A, $1B  ; slots 35-39
    .byte $1C, $1C, $1D, $1E, $1E  ; slots 40-44
