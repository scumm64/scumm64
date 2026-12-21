; ============================================================================
; ui_verbimg.s — image verbs (SCUMM VerbOps SO_VERB_IMAGE), plan_loom_ega_v3.md
; M5.1.  Assembled only for games with image verbs (GAME_HAS_IMAGE_VERBS,
; generated from game.json "verb_slots.image_verbs"); MI1 links nothing here.
;
; svc_verbimg is MAINCALL vector 7 (rom/romcall_asm.s).  Bank 17's OP_VERB_OPS
; arm calls it after every verb sub-op the Bank-18 handler (vm/conv_vmops.c)
; has applied to the verb table, with the sub-op still staged:
;   VOPS_SUBOP $CFFE, VOPS_SLOT $CFFF ($FF = no slot), VOPS_B2/B3 $03AE/$03AF.
; It does what ScummVM does around o5_verbOps:
;   - Image(obj) (sub $01, obj = B2|B3<<8) / Image(Var[gid]) (sub $21,
;     gid = B2): setVerbObject binds the image only when the object belongs to
;     the CURRENT room (ScummVM verbs.cpp, GF_OLD_BUNDLE path); otherwise the
;     slot keeps the image it had.  Bound = VERB_TABLE_TEXT[slot] = catalog
;     entry number + 1, FLAGS |= VERB_FLAG_IMAGE.
;   - drawVerb(slot): an image verb that is ON is blitted at its (X, Y)
;     (drawVerbBitmap) and remembered as drawn; one that is OFF and was drawn
;     has that rectangle cleared to the verb-screen background
;     (restoreVerbBG; bitpair 00 = $D021, as the UI text clears its cells).
;     ScummVM runs drawVerb once per VerbOps instruction; SCUMM64 emits one
;     opcode per sub-op, so this runs after each — the same picture, because
;     the scripts set SetXY / Image before On.
;
; Image catalog (tools/build/build_crt.py, tools/build/build_verb_images.py): bank 8 ROMH
; $BF00 holds {bank u8, addr u16} of the index ($FF = no catalog); the index
; is count u8, then per entry { obj u16, room u8, w u8, h u8, bank u8,
; addr u16 } (8 B); an image is w*h*8 bitmap bytes (row-major, a row of w
; cells contiguous, as in the C64 bitmap), then w*h screen, then w*h colour.
; X/Y are SCUMM pixels: cell column = X>>3, cell row = Y>>3 (every Loom verb
; coordinate is a multiple of 8).
;
; Runs in LOWCODE: it maps cart banks, so it must not execute from
; $8000-$BFFF.  Entered from the MAINCALL trampoline: SEI, cart off,
; $01=$35; it leaves the cart off and $01=$35, and the trampoline restores
; bank 17 / 16K / $01=$37 (shadows first).  No calls out while mapped.
; ============================================================================
        .include "game_limits.inc"

.if GAME_HAS_IMAGE_VERBS
        .export svc_verbimg
        .export _verbimg_find
        .export _verbimg_flush
        .segment "LOWCODE"

VOPS_SUBOP   = $CFFE
VOPS_SLOT    = $CFFF
VOPS_B2      = $03AE
VOPS_B3      = $03AF
ACTOR_ROOM_TABLE = $CEE6        ; [0] = current room mirror
GLOBALS      = $CC20            ; SCUMM Var[] (16-bit lo/hi pairs)
VI_PTR       = $BF00            ; bank 8 ROMH (build_crt.py VI_PTR_OFF)

VERB_FLAG_ON    = $01
VERB_FLAG_IMAGE = $04
VERB_FLAG_DRAWN = $08           ; image currently on screen (restoreVerbBG)
SUB_IMAGE       = $01
SUB_IMAGE_VAR   = $21

EF_BANK_SHADOW = $DF00
EF_MODE_SHADOW = $DF01

; zero page: $22-$32 is transient scratch (objimg_draw.s uses it the same
; way, never live across a VM tick); $FB-$FE are the C64 spare pointers.
SRC   = $FD
DST   = $FB
vi_slot   = $22
vi_obj    = $23                 ; 2 B
vi_w      = $25
vi_h      = $26
vi_bank   = $27
vi_cnt    = $28
vi_n      = $29
vi_ci     = $2A                 ; 2 B: cell index row*40+col
vi_len    = $2C                 ; bytes per row of the current pass
vi_stride = $2D                 ; 2 B: destination stride per row
vi_rows   = $2F
vi_fill   = $30                 ; 0 = copy from SRC, else write zeros
vi_img    = $31                 ; 2 B: image start

svc_verbimg:
        ldx     VOPS_SLOT
        cpx     #$FF
        bne     :+
        rts                     ; no slot: nothing to bind or draw
:       stx     vi_slot
        lda     #$37
        sta     $01             ; cart ROM visible while mapped
        lda     VOPS_SUBOP
        cmp     #SUB_IMAGE
        beq     @lit
        cmp     #SUB_IMAGE_VAR
        bne     redraw
        lda     VOPS_B2         ; Var[gid], 16 bit
        asl
        tay
        bcs     @hivar
        lda     GLOBALS,y
        sta     vi_obj
        lda     GLOBALS+1,y
        sta     vi_obj+1
        jmp     @bind
@hivar: lda     GLOBALS+256,y
        sta     vi_obj
        lda     GLOBALS+257,y
        sta     vi_obj+1
        jmp     @bind
@lit:   lda     VOPS_B2
        sta     vi_obj
        lda     VOPS_B3
        sta     vi_obj+1
@bind:  jsr     map_index       ; SRC = first entry, vi_cnt = count; C=1 none
        bcs     redraw
        ldx     #0              ; X = entry number
        ldy     #0              ; Y = entry offset in SRC's current page
@scan:  lda     (SRC),y         ; (Loom's SC_008 binds Image(Var[104]) on
        cmp     vi_obj          ; every hover pass: keep the miss path short)
        beq     @lo
@next:  tya
        clc
        adc     #8
        tay
        bcc     :+
        inc     SRC+1
:       inx
        cpx     vi_cnt
        bne     @scan
        beq     redraw          ; not in this room: the slot keeps its image
@lo:    iny
        lda     (SRC),y
        cmp     vi_obj+1
        bne     @miss1
        iny
.if GAME_VERB_MIXED
        jmp     @found          ; v5: the sub-op names the room, any room binds
.else
        lda     (SRC),y
        cmp     ACTOR_ROOM_TABLE  ; [0] = current room
        beq     @found
        dey
.endif
@miss1: dey
        jmp     @next
@found: inx                     ; TEXT = entry + 1
        txa
        ldx     vi_slot
        sta     VERB_TABLE_TEXT,x
        lda     VERB_TABLE_FLAGS,x
        ora     #VERB_FLAG_IMAGE
        sta     VERB_TABLE_FLAGS,x
        ; fall through
redraw:
        ldx     vi_slot
        lda     VERB_TABLE_FLAGS,x
        and     #VERB_FLAG_IMAGE
        beq     @done_j
.if GAME_VERB_MIXED
        lda     _ui_cmd_visible ; strip hidden, or this verb saved: nothing on
        beq     @done_j         ;  screen to touch; ui_draw repaints later
        lda     VERB_TABLE_HICOLOR,x
        and     #$F0
        bne     @done_j
.endif
        lda     VERB_TABLE_FLAGS,x
        and     #VERB_FLAG_ON
        bne     @draw_j
        lda     VERB_TABLE_FLAGS,x
        and     #VERB_FLAG_DRAWN
        bne     @off            ; off and not drawn: nothing to restore
@done_j:
        jmp     @done
@draw_j:
        jmp     @draw
@off:
        lda     VERB_TABLE_FLAGS,x
        and     #<~VERB_FLAG_DRAWN
        sta     VERB_TABLE_FLAGS,x
        cpx     vi_clean
        bne     @erase
        ; Off on the image drawn last and untouched since: defer the erase
        ; (see "Deferred erase" below).  load_entry only for the size.
        stx     rec_slot
        lda     VERB_TABLE_TEXT,x
        sta     rec_text
        lda     VERB_TABLE_X,x
        sta     rec_x
        lda     VERB_TABLE_Y,x
        sta     rec_y
        jsr     load_entry
        lda     vi_w
        sta     rec_w
        lda     vi_h
        sta     rec_h
        bcc     @done
        lda     #$FF            ; no catalog entry: nothing on screen
        sta     rec_slot
        bne     @done           ; always
@erase: jsr     vi_flush
        lda     #1              ; erase
        bne     @go
@draw:  lda     VERB_TABLE_FLAGS,x
        ora     #VERB_FLAG_DRAWN
        sta     VERB_TABLE_FLAGS,x
        cpx     rec_slot        ; On again, same image at the same place, as
        bne     @redo           ; it was deferred: the pixels never left
        lda     VERB_TABLE_TEXT,x
        cmp     rec_text
        bne     @redo
        lda     VERB_TABLE_X,x
        cmp     rec_x
        bne     @redo
        lda     VERB_TABLE_Y,x
        cmp     rec_y
        bne     @redo
        lda     #$FF
        sta     rec_slot        ; vi_clean stays this slot
        bne     @done           ; always
@redo:  jsr     vi_flush
        ldx     vi_slot
        stx     vi_clean
        lda     #0              ; draw
@go:    sta     vi_fill
        ldx     vi_slot
        jsr     load_entry
        bcs     @done
        jsr     blit
@done:  lda     #$04
        sta     EF_MODE_SHADOW
        sta     $DE02           ; cart off (the trampoline remaps bank 17)
        lda     #$35
        sta     $01
        rts

; ---------------------------------------------------------------------------
; map_index — map the catalog index.  Out: SRC = first entry, vi_cnt = count,
; C=0; C=1 if this cart has no catalog (pointer still $FF) or it is empty.
; ---------------------------------------------------------------------------
map_index:
        lda     #8
        jsr     map_bank
        lda     VI_PTR
        cmp     #$FF
        beq     @none
        pha
        lda     VI_PTR+1
        sta     SRC
        lda     VI_PTR+2
        sta     SRC+1
        pla
        jsr     map_bank
        ldy     #0
        lda     (SRC),y
        sta     vi_cnt
        beq     @none
        inc     SRC             ; entries start after the count byte
        bne     :+
        inc     SRC+1
:       clc
        rts
@none:  sec
        rts

; map_bank — A = EF bank, 16K mode (shadows first).
map_bank:
        sta     EF_BANK_SHADOW
        sta     $DE00
        lda     #$07
        sta     EF_MODE_SHADOW
        sta     $DE02
        rts

; ---------------------------------------------------------------------------
; Deferred erase (Loom: SC_008 runs on every pass while the cursor rests on
; an object, and erases the icon, erases its 80x40 box and draws the same
; icon again.  The original composes that off screen; drawn straight to the
; visible bitmap the icon flashed whenever the raster caught the gap).
;
; vi_clean = the image slot blitted last, with nothing drawn since ($FF =
; none).  An Off on that slot does not erase: it records the slot, image,
; position and size in rec_*.  Then:
;   - an On of the same slot, image and position just marks it drawn again;
;   - a drawBox in the background colour erases around the recorded cells
;     (svc_box), since the erase they would get is still owed;
;   - anything else that draws (another blit or erase, a glyph, a coloured
;     box), a room load and the end of the VM tick (vm_msg_tick.s, verbimg_flush)
;     first pays the erase: vi_flush.
; The screen after a tick is what the immediate erase gave; only the
; intermediate frames differ.
; ---------------------------------------------------------------------------
vi_clean:  .byte $FF
rec_slot:  .byte $FF
rec_text:  .byte 0
rec_x:     .byte 0
rec_y:     .byte 0
rec_w:     .byte 0
rec_h:     .byte 0

.if GAME_VERB_MIXED
; void __fastcall__ verbimg_draw_slot(u8 slot) — main loop, a personality's
; repaint after it cleared the strip.  Saves what redraw's exit overwrites.
        .import _ui_cmd_visible
        .export _verbimg_draw_slot
_verbimg_draw_slot:
        sta     vi_slot
        php
        sei
        lda     $01
        pha
        lda     EF_BANK_SHADOW
        pha
        lda     EF_MODE_SHADOW
        pha
        lda     #$37
        sta     $01
        jsr     redraw
        pla
        sta     EF_MODE_SHADOW
        sta     $DE02
        pla
        sta     EF_BANK_SHADOW
        sta     $DE00
        pla
        sta     $01
        plp
        rts
.endif

; void verbimg_flush(void) — main loop, after the VM tick.
_verbimg_flush:
        lda     rec_slot
        cmp     #$FF
        beq     vf_none
        ; fall through
; vi_flush — pay a deferred erase, if any; vi_clean = none.  Callable with
; $01 = $35 or $37 and the cart in any state: restores $01 and leaves the
; cart as it was.  Clobbers A, X, Y and the vi_* zero page.
vi_flush:
        lda     #$FF
        sta     vi_clean
        ldx     rec_slot
        cpx     #$FF
        beq     vf_none
        sta     rec_slot
        php
        sei
        lda     $01
        pha
        lda     #$35
        sta     $01
        lda     rec_w
        sta     vi_w
        lda     rec_h
        sta     vi_h
        ldy     rec_y
        lda     rec_x
        jsr     set_ci
        lda     #1
        sta     vi_fill         ; erase: the bitmap only, no cart read
        jsr     blit_dst
        pla
        sta     $01
        plp
vf_none:
        rts

; set_ci — vi_ci = (Y>>3)*40 + (A>>3) for SCUMM pixel coordinates A, Y.
; Preserves X.
set_ci:
        lsr
        lsr
        lsr
.if GAME_VERB_MIXED
        cmp     #8              ; VERB_TABLE_X is a byte.  A mixed-verb game's
        bcs     :+              ;  images sit at x >= 144 (MI2 SC_51: 144..280),
        ora     #32             ;  so x < 64 is a wrapped 256..319: column + 32
:
.endif
        sta     vi_ci           ; col
        lda     #0
        sta     vi_ci+1
        tya
        lsr
        lsr
        lsr                     ; row (<= 24)
        tay
@r40:   dey                     ; vi_ci += row*40
        bmi     @done
        lda     vi_ci
        clc
        adc     #40
        sta     vi_ci
        bcc     @r40
        inc     vi_ci+1
        bne     @r40            ; always
@done:  rts

; ---------------------------------------------------------------------------
; load_entry — X = slot.  Reads catalog entry TEXT[slot]-1: vi_w, vi_h,
; vi_bank, vi_img; vi_ci = (Y>>3)*40 + (X>>3).  C=1 if there is none.
; ---------------------------------------------------------------------------
load_entry:
        lda     VERB_TABLE_Y,x
        tay
        lda     VERB_TABLE_X,x
        jsr     set_ci
        lda     VERB_TABLE_TEXT,x
        beq     @bad
        sta     vi_n
        jsr     map_index
        bcs     @bad
        lda     vi_cnt
        cmp     vi_n
        bcc     @bad            ; n > count
        lda     vi_n            ; SRC += (n-1)*8 (vi_n becomes the hi byte)
        sec
        sbc     #1
        ldy     #0
        sty     vi_n
        asl
        rol     vi_n
        asl
        rol     vi_n
        asl
        rol     vi_n
        clc
        adc     SRC
        sta     SRC
        lda     vi_n
        adc     SRC+1
        sta     SRC+1
        ldy     #3
        lda     (SRC),y
        sta     vi_w
        iny
        lda     (SRC),y
        sta     vi_h
        iny
        lda     (SRC),y
        sta     vi_bank
        iny
        lda     (SRC),y
        sta     vi_img
        iny
        lda     (SRC),y
        sta     vi_img+1
        clc
        rts
@bad:   sec
        rts

; ---------------------------------------------------------------------------
; blit — draw (vi_fill=0) or erase (vi_fill<>0) the loaded image.
; Draw = three passes (bitmap, screen, colour); erase = bitmap only, zeroed.
; ---------------------------------------------------------------------------
blit:
        lda     vi_bank
        jsr     map_bank
        lda     vi_img
        sta     SRC
        lda     vi_img+1
        sta     SRC+1
blit_dst:
        ; bitmap: DST = $2000 + ci*8, len = w*8, stride 320
        lda     vi_ci
        sta     DST
        lda     vi_ci+1
        asl     DST
        rol
        asl     DST
        rol
        asl     DST
        rol
        clc
        adc     #$20
        sta     DST+1
        lda     vi_w
        asl
        asl
        asl
        sta     vi_len
        lda     #<320
        sta     vi_stride
        lda     #>320
        sta     vi_stride+1
        jsr     copy_rows
        lda     vi_fill
        bne     @out            ; erase: bitpair 00 everywhere is enough
        ; screen: DST = $0400 + ci, len = w, stride 40
        lda     #$04
        jsr     cell_dst
        jsr     copy_rows
        ; colour: DST = $D800 + ci
        lda     #$D8
        jsr     cell_dst
        jsr     copy_rows
@out:   rts

; cell_dst — DST = (A<<8) + vi_ci; vi_len = w; stride 40.
cell_dst:
        clc
        adc     vi_ci+1
        sta     DST+1
        lda     vi_ci
        sta     DST
        lda     vi_w
        sta     vi_len
        lda     #40
        sta     vi_stride
        lda     #0
        sta     vi_stride+1
        rts

; copy_rows — vi_h rows of vi_len bytes: (SRC) -> (DST) (or zeros when
; vi_fill <> 0); SRC advances by vi_len per row, DST by vi_stride.
;
; ---------------------------------------------------------------------------
; u8 __fastcall__ verbimg_find(u16 col_row) — ScummVM findVerbAtPos for image verbs: the HIGHEST slot that
; is ON, has an image, and whose drawn rectangle contains cell (A=col, X=row:
; the cc65 fastcall u16 = col | row<<8).
; Returns A = its verb id (slot mapped back through GAME_VERB_RANGES), or 0.
; Called from MAIN (the Loom personality's ui_handle_click), cart off: it
; maps the catalog under SEI and unmaps before returning (its caller may sit
; in $8000-$BFFF).  Clobbers A, X, Y, the vi_* scratch.
; ---------------------------------------------------------------------------
vf_col = vi_fill                ; reuse: no draw is in flight
vf_row = vi_rows
_verbimg_find:
        sta     vf_col
        stx     vf_row
        php
        sei
        lda     $01
        pha
        lda     #$37
        sta     $01
        ldx     #GAME_VERB_SLOT_COUNT-1
@slot:  stx     vi_slot
        lda     VERB_TABLE_FLAGS,x
        and     #(VERB_FLAG_ON | VERB_FLAG_IMAGE)
        cmp     #(VERB_FLAG_ON | VERB_FLAG_IMAGE)
        bne     @next
        jsr     load_entry      ; vi_w / vi_h (and maps banks)
        bcs     @next
        ldx     vi_slot
        lda     VERB_TABLE_X,x
        lsr
        lsr
        lsr                     ; col0
        jsr     @inside_c       ; C=1 if col0 <= vf_col < col0+w
        bcc     @next
        lda     VERB_TABLE_Y,x
        lsr
        lsr
        lsr                     ; row0
        sta     vi_n
        lda     vf_row
        sec
        sbc     vi_n
        bcc     @next
        cmp     vi_h
        bcs     @next
        ; found: slot -> verb id (id = slot + off for the range that holds it)
        ldy     #0
@rng:   lda     vi_slot
        clc
        adc     vf_ranges+2,y
        cmp     vf_ranges,y
        bcc     @rnext
        cmp     vf_ranges+1,y
        bcc     @out            ; A = verb id
@rnext: iny
        iny
        iny
        cpy     #GAME_VERB_RANGE_COUNT*3
        bne     @rng
@next:  ldx     vi_slot
        dex
        bpl     @slot
        lda     #0
@out:   tax                     ; keep the id across the unmap
        lda     #$04
        sta     EF_MODE_SHADOW
        sta     $DE02           ; cart off before returning into CODE
        pla
        sta     $01
        plp
        txa
        ldx     #0
        rts
@inside_c:                      ; A = col0 -> C = (col0 <= vf_col < col0+w)
        sta     vi_n
        lda     vf_col
        sec
        sbc     vi_n
        bcc     :+              ; vf_col < col0
        cmp     vi_w            ; C=1 if >= w
        bcs     :++
        sec
        rts
:       clc
        rts
:       clc
        rts

vf_ranges:                      ; MAIN copy of the Bank-17 table (lo, end, off)
        GAME_VERB_RANGES

copy_rows:
        lda     vi_h
        sta     vi_rows
@row:   ldy     #0
        lda     vi_fill         ; two inner loops: no per-byte test (Loom's
        bne     @z              ; SC_008 erases and redraws its icon on every
@byte:  lda     (SRC),y         ; hover pass)
        sta     (DST),y
        iny
        cpy     vi_len
        bne     @byte
        beq     @adv            ; always
@z:     lda     #0
@zb:    sta     (DST),y
        iny
        cpy     vi_len
        bne     @zb
@adv:   lda     SRC
        clc
        adc     vi_len
        sta     SRC
        bcc     :+
        inc     SRC+1
:       lda     DST
        clc
        adc     vi_stride
        sta     DST
        lda     DST+1
        adc     vi_stride+1
        sta     DST+1
        dec     vi_rows
        bne     @row
        rts

.if GAME_HAS_LABEL_FONT
; ===========================================================================
; svc_glyph / svc_box — OP_PRINT_GLYPH / OP_DRAW_BOX renderer, plan M5.4/M5.5
; (MAINCALL vector 7 via obj_class.s svc_mc7, Y = 2 / 3).  Operands staged
; by vm/vm_slot_helpers.s vm_print_glyph / vm_draw_box in the name buffer.
;
; Labels draw in the game's own charset (game.json "label_font"; src/
; build_crt.py packs it and stores {bank, addr} at bank 8 ROMH $BF03): v3
; layout, num at +4, widths at +6, 8 rows of 1-bpp per glyph after them.
; Only SET pixels are drawn (ScummVM drawBits1), each SCUMM pixel x landing
; on fat pixel x>>1 of the multicolour bitmap; Loom erases a glyph by
; printing it again in colour 0.  A pixel takes the cell's bitpair that
; already holds its colour ($D021 = 00, screen hi = 01, screen lo = 10,
; colour RAM = 11); otherwise the first slot no pixel of the cell uses is
; set to the colour; with none free, colour RAM is overwritten (a clash the
; C64 cannot avoid).  drawBox fills an inclusive rectangle the same way.
;
; Entered from MAINCALL: SEI, cart off, $01=$35.  The font is copied out one
; glyph at a time with the cart mapped, so every plot (and the text read,
; which for getName can sit anywhere in RAM) runs unmapped.
; ===========================================================================
        .export svc_glyph, svc_box
        .import _obj_get_name

GLY_TEXT  = OBJ_NAME_BUFFER
GLY_X     = OBJ_NAME_BUFFER+10
GLY_Y     = OBJ_NAME_BUFFER+12
GLY_COL   = OBJ_NAME_BUFFER+13
GLY_FLAGS = OBJ_NAME_BUFFER+14
OBJ_NAME_BUFFER = $03C0
LF_PTR    = VI_PTR+3            ; {bank, addr u16} of the charset

g_x     = vi_slot               ; 2 B pen x, SCUMM pixels ($22/$23)
g_y     = vi_w                  ; $25
g_col   = vi_h                  ; $26 C64 colour
g_pet   = vi_bank               ; $27 1 = PETSCII text (object names)
g_i     = vi_cnt                ; $28 text index
g_r     = vi_n                  ; $29 glyph row
g_fx    = vi_ci                 ; $2A fat x (0..159)
g_py    = vi_ci+1               ; $2B y (0..199)
g_code  = vi_len                ; $2C bitpair code of the last plot
g_bits  = vi_stride             ; $2D glyph row bits
g_fx2   = vi_stride+1           ; $2E drawBox: last fat x
g_used  = vi_rows               ; $2F
CELL    = vi_img                ; $31/$32 screen / colour RAM cell pointer
p_tmp   = vi_fill               ; $30 (defined before use: zero-page operands)
p_tmp2  = vi_obj+1              ; $24
; box_bg_sub's rectangles: zero page box_bg and pix_addr never touch
bb_x1   = vi_h                  ; $26 (g_col, read before box_bg_sub)
bb_x2   = vi_bank               ; $27
bb_y1   = vi_cnt                ; $28
bb_y2   = vi_n                  ; $29
bb_my   = vi_len                ; $2C
ri_x1   = vi_stride             ; $2D
ri_x2   = vi_rows               ; $2F
ri_y1   = SRC                   ; $FD
ri_y2   = SRC+1                 ; $FE
bb_dhi  = vi_obj                ; $23 box_bg: DST+1 at the row's start
D021    = $D021

svc_glyph:
        jsr     vi_flush        ; a glyph may land on a deferred icon
        lda     GLY_FLAGS
        and     #2
        beq     @lit
        lda     GLY_TEXT        ; getName(obj)
        ldx     GLY_TEXT+1
        jsr     _obj_get_name   ; may reach $0200 (naked CLI)
        sei
        sta     SRC
        stx     SRC+1
        ora     SRC+1
        bne     :+
        rts                     ; no name
:       lda     #1
        bne     @pet            ; always
@lit:   lda     #<GLY_TEXT
        sta     SRC
        lda     #>GLY_TEXT
        sta     SRC+1
        lda     #0
@pet:   sta     g_pet
        lda     GLY_X
        sta     g_x
        lda     GLY_X+1
        sta     g_x+1
        lda     GLY_Y
        sta     g_y
        jsr     set_colour
        lda     GLY_FLAGS
        and     #1
        beq     @draw
        ; Center(): x is the string's centre (x -= width/2)
        lda     #0
        sta     g_i
        sta     g_r             ; width lo
        sta     g_bits          ; width hi
@wl:    jsr     next_char
        beq     @wd
        jsr     fetch_glyph     ; A = width
        clc
        adc     g_r
        sta     g_r
        bcc     @wl
        inc     g_bits
        bne     @wl             ; always
@wd:    lsr     g_bits
        ror     g_r
        sec
        lda     g_x
        sbc     g_r
        sta     g_x
        lda     g_x+1
        sbc     g_bits
        sta     g_x+1
        bmi     @clamp
        lda     g_x             ; even x: a glyph's doubled pixel pairs (the
        and     #$FE            ; recipe's label_font_glyphs) then halve onto
        sta     g_x             ; whole fat pixels; odd x draws them bold
        jmp     @draw
@clamp: lda     #0              ; clamp at the left edge
        sta     g_x
        sta     g_x+1
@draw:  lda     #0
        sta     g_i
@chr:   jsr     next_char
        bne     :+
        rts
:       jsr     fetch_glyph
        pha                     ; width
        sta     g_fx2           ; (drawBox's byte, free here: the bg pass bound)
        lda     GLY_FLAGS       ; flag 4: black behind the glyph's advance
        and     #4
        beq     @ink
        lda     g_col
        pha
        lda     #0              ; C64 black
        sta     g_col
        sta     g_r
@brow:  lda     g_r
        clc
        adc     g_y
        cmp     #200
        bcs     @bnext
        sta     g_py
        ldx     #0
@bpx:   cpx     g_fx2
        bcs     @bnext
        jsr     plot_sx
        inx
        bne     @bpx            ; always
@bnext: inc     g_r
        lda     g_r
        cmp     #8
        bne     @brow
        pla
        sta     g_col
@ink:   lda     #0
        sta     g_r
@row:   ldx     g_r
        lda     g_rows,x
        beq     @nrow
        sta     g_bits
        txa
        clc
        adc     g_y
        cmp     #200
        bcs     @nrow
        sta     g_py
        ldx     #0              ; X = pixel 0..7
@px:    asl     g_bits
        bcc     @npx
        jsr     plot_sx
@npx:   inx
        cpx     #8
        bne     @px
@nrow:  inc     g_r
        lda     g_r
        cmp     #8
        bne     @row
        pla                     ; advance the pen
        clc
        adc     g_x
        sta     g_x
        bcc     @chr
        inc     g_x+1
        bne     @chr            ; always

; plot_sx — plot SCUMM pixel x = g_x + X on row g_py (fat x = x >> 1;
; nothing at x >= 320).  Keeps X.
plot_sx:
        txa
        clc
        adc     g_x
        sta     g_fx
        lda     g_x+1
        adc     #0
        cmp     #>320
        bcc     :+
        bne     @off            ; >= 512
        lda     g_fx
        cmp     #<320
        bcs     @off
        lda     #1
:       lsr
        ror     g_fx
        txa
        pha
        jsr     plot
        pla
        tax
@off:   rts

; next_char — A = text[g_i++] (PETSCII names mapped back to ASCII), Z=1 at
; the terminator.
next_char:
        ldy     g_i
        lda     (SRC),y
        beq     @end
        inc     g_i
        ldx     g_pet
        beq     @nz
        cmp     #193
        bcc     :+
        cmp     #219
        bcs     @nz
        sbc     #127            ; C=0: 193..218 -> 65..90 ('A'..'Z')
        bne     @nz             ; always
:       cmp     #65
        bcc     @nz
        cmp     #91
        bcs     @nz
        adc     #32             ; C=0: 65..90 -> 97..122 ('a'..'z')
@nz:    ldx     #1              ; Z=0
@end:   rts

; fetch_glyph — A = char code.  Copies its 8 rows to g_rows (zeros for a code
; past the charset) and returns A = its width.  Maps the cart only inside.
fetch_glyph:
        pha
        lda     #$37
        sta     $01
        lda     #8
        jsr     map_bank
        lda     LF_PTR
        cmp     #$FF
        beq     @none_pla
        pha
        lda     LF_PTR+1
        sta     DST
        lda     LF_PTR+2
        sta     DST+1
        pla
        jsr     map_bank
        pla
        ldy     #4
        cmp     (DST),y         ; code >= num?
        bcs     @none
        pha
        clc                     ; width: DST[6 + code]
        adc     #6
        tay
        lda     (DST),y
        sta     g_used          ; (scratch: the width)
        ldy     #4              ; glyph base = DST + 6 + num
        lda     (DST),y
        clc
        adc     #6
        adc     DST
        sta     DST
        bcc     :+
        inc     DST+1
:       pla                     ; + code*8
        ldx     #0
        stx     g_code
        asl
        rol     g_code
        asl
        rol     g_code
        asl
        rol     g_code
        adc     DST             ; C=0 from the last rol
        sta     DST
        lda     g_code
        adc     DST+1
        sta     DST+1
        ldy     #7
:       lda     (DST),y
        sta     g_rows,y
        dey
        bpl     :-
        lda     g_used
        jmp     unmap
@none_pla:
        pla
@none:  ldy     #7
        lda     #0
:       sta     g_rows,y
        dey
        bpl     :-
        ; fall through with A = 0 (width)
unmap:  pha
        lda     #$04
        sta     EF_MODE_SHADOW
        sta     $DE02
        lda     #$35
        sta     $01
        pla
        rts

; set_colour — g_col = C64 colour of the staged SCUMM colour (v3 colour bits
; 4-7 ignored, plan M5.9).
set_colour:
        lda     GLY_COL
        and     #$0F
        tax
        lda     ega_c64,x
        sta     g_col
        rts

; plot — set fat pixel (g_fx, g_py) to g_col.  Leaves DST at the bitmap byte
; and g_code = the bitpair used.  Clobbers A, X, Y, CELL, p_tmp, p_tmp2,
; g_used (never the caller's g_r / g_bits / g_i / SRC).
plot:
        jsr     pix_addr
        jmp     plot_colour

; pix_addr — DST = bitmap byte of fat pixel (g_fx, g_py), CELL = cell index.
pix_addr:
        lda     g_py
        lsr
        lsr
        lsr
        tax                     ; row
        lda     g_fx
        lsr
        lsr                     ; col
        clc
        adc     row40_lo,x
        sta     CELL
        lda     row40_hi,x
        adc     #0
        sta     CELL+1          ; cell index (hi <= 3)
        lda     CELL            ; bitmap byte = $2000 + cell*8 + (py & 7)
        asl
        sta     DST
        lda     CELL+1
        rol
        asl     DST
        rol
        asl     DST
        rol
        adc     #$20            ; C=0: cell*8 < $2000
        sta     DST+1
        lda     g_py
        and     #7
        ora     DST
        sta     DST
        rts

plot_colour:
        ; which bitpair already holds g_col?
        lda     D021
        and     #$0F
        cmp     g_col
        bne     :+
        lda     #0
        beq     @have
:       jsr     scr_ptr
        lda     (CELL),y
        lsr
        lsr
        lsr
        lsr
        cmp     g_col
        bne     :+
        lda     #1
        bne     @have
:       lda     (CELL),y
        and     #$0F
        cmp     g_col
        bne     :+
        lda     #2
        bne     @have
:       jsr     colram_ptr
        lda     (CELL),y
        and     #$0F
        cmp     g_col
        beq     @c3
        ; not in the cell: claim a slot no pixel of the cell uses
        jsr     cell_used
        lda     g_used
        and     #2
        bne     @try2
        jsr     scr_ptr         ; screen hi nibble = bitpair 01
        lda     (CELL),y
        and     #$0F
        sta     p_tmp
        lda     g_col
        asl
        asl
        asl
        asl
        ora     p_tmp
        sta     (CELL),y
        lda     #1
        bne     @have
@try2:  lda     g_used
        and     #4
        bne     @c3set
        jsr     scr_ptr         ; screen lo nibble = bitpair 10
        lda     (CELL),y
        and     #$F0
        ora     g_col
        sta     (CELL),y
        lda     #2
        bne     @have
@c3set: jsr     colram_ptr      ; colour RAM = bitpair 11 (free or clashing)
        lda     g_col
        sta     (CELL),y
@c3:    lda     #3
@have:  sta     g_code
        tax
        lda     g_fx
        and     #3
        tay
        lda     pairmask,y
        and     codebits,x
        sta     p_tmp2          ; the new bitpair in place
        lda     pairmask,y
        eor     #$FF
        ldy     #0
        and     (DST),y
        ora     p_tmp2
        sta     (DST),y
        rts

; cell_used — g_used = bit (1 << code) for every bitpair code in the cell's
; 8 bitmap bytes (DST points at one of them; restored on exit).
cell_used:
        lda     #0
        sta     g_used
        lda     DST
        and     #7
        sta     p_tmp
        eor     DST             ; DST & $F8: the cell's first byte
        sta     DST
        ldy     #7
@b:     lda     (DST),y
        ldx     #4
@p:     pha
        and     #3
        stx     p_tmp2
        tax
        lda     bitof,x
        ora     g_used
        sta     g_used
        ldx     p_tmp2
        pla
        lsr
        lsr
        dex
        bne     @p
        dey
        bpl     @b
        lda     DST
        ora     p_tmp
        sta     DST
        rts

scr_ptr:                        ; CELL -> screen RAM cell, Y = 0
        lda     CELL+1
        and     #$03
        ora     #$04
        sta     CELL+1
        ldy     #0
        rts
colram_ptr:                     ; CELL -> colour RAM cell, Y = 0
        lda     CELL+1
        and     #$03
        ora     #$D8
        sta     CELL+1
        ldy     #0
        rts

; svc_box — drawBox(x1, y1, x2, y2, colour), inclusive (ScummVM drawBox
; increments x2/y2), clipped to 320x200.  Whole bitmap bytes inside the box
; are filled at once after their first pixel has resolved the bitpair.
svc_box:
        lda     GLY_COL         ; background colour?  (before vi_flush, which
        and     #$0F            ; clobbers the g_* zero page)
        tax
        lda     D021
        and     #$0F
        cmp     ega_c64,x
        beq     @bgcol
        jsr     vi_flush        ; a coloured box draws over the deferred icon
        jmp     @go
@bgcol: lda     rec_slot        ; a deferred erase: box_bg_sub erases around
        cmp     #$FF            ; the icon's cells, still owed their erase
        bne     @go
        sta     vi_clean        ; ($FF) the box may cover the clean image
@go:    jsr     set_colour
        lda     GLY_X+1         ; x1 >= 320: nothing
        beq     @x1ok
        cmp     #1
        bne     @x1off
        lda     GLY_X
        cmp     #<320
        bcc     @x1hi
@x1off: jmp     box_out
@x1hi:  lda     #1
@x1ok:  lsr
        lda     GLY_X
        ror
        sta     g_x             ; fat x1
        lda     GLY_TEXT+1      ; x2, clipped to 319
        beq     :+
        cmp     #1
        bne     @clip
        lda     GLY_TEXT
        cmp     #<320
        bcs     @clip
        lda     #1
:       lsr
        lda     GLY_TEXT
        ror
        bne     @fx2            ; (fat x2 0 is fine too: falls through)
        beq     @fx2
@clip:  lda     #159
@fx2:   sta     g_fx2
        lda     GLY_TEXT+2      ; y2, clipped to 199
        cmp     #200
        bcc     :+
        lda     #199
:       sta     g_y
        lda     GLY_Y
        sta     g_py
        lda     D021            ; the background colour: no slot logic,
        and     #$0F            ; bitpair 00 everywhere (Loom's erases)
        cmp     g_col
        bne     @row
        jmp     box_bg_sub
@row:   lda     g_py
        cmp     #200
        bcs     @out
        lda     g_y
        cmp     g_py
        bcc     @out            ; py > y2
        lda     g_x
        sta     g_fx
@col:   lda     g_fx
        cmp     g_fx2
        beq     :+
        bcs     @nrow           ; fx > fx2
:       lda     g_fx
        and     #3
        bne     @one
        lda     g_fx
        clc
        adc     #3
        cmp     g_fx2
        beq     @four
        bcc     @four
@one:   jsr     plot
        inc     g_fx
        jmp     @col
@four:  jsr     plot            ; resolves g_code, DST = the byte
        ldx     g_code
        lda     codebits,x
        ldy     #0
        sta     (DST),y
        lda     g_fx
        clc
        adc     #4
        sta     g_fx
        jmp     @col
@nrow:  inc     g_py
        bne     @row            ; always (py < 200)
@out:
box_out:
        rts

; box_bg / box_bg_sub live in HICODE (the $E000 image, c64_4000.cfg): reached
; only from svc_box, itself entered through the MAINCALL trampoline with
; $01=$35, and neither maps the cart (pix_addr, in LOWCODE, is a plain call).
        .segment "HICODE"

; box_bg — svc_box in the background colour (bitpair 00 = $D021 everywhere).
; SC_008 erases the 80x40 icon box on every pass while the cursor rests on an
; object, so this is the hover's hot path: the address and the two edge masks
; are computed once, then each row clears its first byte under a mask, stores
; 0 into the whole bytes between, masks the last one, and steps DST to the
; next pixel row (+1 inside a cell, +313 = 320-7 from a cell's last row).
; p_tmp / p_tmp2 = the first / last byte's KEEP mask, g_fx = bytes after the
; first (0 = the box is one byte wide: the two masks are merged).
box_bg:
        lda     g_x
        and     #3
        tax
        lda     startmask,x
        sta     p_tmp
        lda     g_fx2
        and     #3
        tax
        lda     endmask,x
        sta     p_tmp2
        lda     g_x
        sta     g_fx
        jsr     pix_addr        ; DST = first byte of row y1 (needs g_fx)
        lda     g_x
        lsr
        lsr
        sta     g_fx
        lda     g_fx2
        lsr
        lsr
        sec
        sbc     g_fx
        sta     g_fx            ; whole/last bytes after the first
        bne     :+
        lda     p_tmp           ; one byte wide: clear only the overlap
        and     p_tmp2
        sta     p_tmp
:       lda     p_tmp
        eor     #$FF
        sta     p_tmp           ; -> keep masks
        lda     p_tmp2
        eor     #$FF
        sta     p_tmp2
@row:   lda     g_py
        cmp     #200
        bcs     @out
        lda     g_y
        cmp     g_py
        bcc     @out            ; py > y2
        lda     DST+1           ; Y steps by 8 per byte: a row wider than
        sta     bb_dhi          ; 32 bytes carries into DST+1 (restored below)
        ldy     #0
        lda     (DST),y
        and     p_tmp
        sta     (DST),y
        ldx     g_fx
        beq     @next
        dex
        beq     @last
@mid:   tya
        clc
        adc     #8
        tay
        bcc     :+
        inc     DST+1
:       lda     #0
        sta     (DST),y
        dex
        bne     @mid
@last:  tya
        clc
        adc     #8
        tay
        bcc     :+
        inc     DST+1
:       lda     (DST),y
        and     p_tmp2
        sta     (DST),y
@next:  lda     bb_dhi
        sta     DST+1
        inc     g_py
        lda     DST
        and     #7
        cmp     #7
        beq     @cell
        inc     DST             ; row 0..6 of the cell: never carries
        bne     @row            ; always (DST lo is not $FF here)
@cell:  lda     DST
        clc
        adc     #<313
        sta     DST
        lda     DST+1
        adc     #>313
        sta     DST+1
        bne     @row            ; always (bitmap at $2000+)
@out:   rts

; box_bg_sub — box_bg minus the cells of a deferred image erase (rec_*):
; up to four pieces (above, below, left, right of it).  Without a deferral,
; or when the two do not meet, the whole box.
box_bg_sub:
        lda     rec_slot
        cmp     #$FF
        bne     :+
        jmp     box_bg
:       lda     g_x             ; the box, fat x / y, inclusive
        sta     bb_x1
        lda     g_fx2
        sta     bb_x2
        lda     g_py
        sta     bb_y1
        lda     g_y
        sta     bb_y2
        lda     rec_x           ; the icon: cell-aligned, fat x = (x>>3)*4
        lsr
        and     #$FC
        sta     ri_x1
        lda     rec_w
        asl
        asl
        clc
        adc     ri_x1
        sec
        sbc     #1
        sta     ri_x2
        lda     rec_y
        and     #$F8
        sta     ri_y1
        lda     rec_h
        asl
        asl
        asl
        clc
        adc     ri_y1
        sec
        sbc     #1
        sta     ri_y2
        lda     bb_x2           ; disjoint: the whole box
        cmp     ri_x1
        bcc     @whole
        lda     ri_x2
        cmp     bb_x1
        bcc     @whole
        lda     bb_y2
        cmp     ri_y1
        bcc     @whole
        lda     ri_y2
        cmp     bb_y1
        bcs     @top
@whole: jmp     box_bg
@top:   lda     bb_y1           ; rows above the icon
        cmp     ri_y1
        bcs     @bot
        ldx     ri_y1
        dex
        jsr     bb_rows_full
@bot:   lda     ri_y2           ; rows below it
        cmp     bb_y2
        bcs     @mid
        lda     ri_y2
        clc
        adc     #1
        ldx     bb_y2
        jsr     bb_rows_a
@mid:   lda     bb_y1           ; rows beside it: max(y1) .. min(y2)
        cmp     ri_y1
        bcs     :+
        lda     ri_y1
:       sta     bb_my
        lda     bb_y2
        cmp     ri_y2
        bcc     :+
        lda     ri_y2
:       sta     g_y
        lda     bb_x1           ; left of it
        cmp     ri_x1
        bcs     @right
        sta     g_x
        ldx     ri_x1
        dex
        stx     g_fx2
        lda     bb_my
        sta     g_py
        jsr     box_bg
@right: lda     ri_x2           ; right of it
        cmp     bb_x2
        bcs     @out
        adc     #1              ; C=0
        sta     g_x
        lda     bb_x2
        sta     g_fx2
        lda     bb_my
        sta     g_py
        jmp     box_bg
@out:   rts

; bb_rows_full — box_bg over the box's full width, rows bb_y1 .. X
; (bb_rows_a: rows A .. X).
bb_rows_full:
        lda     bb_y1
bb_rows_a:
        sta     g_py
        stx     g_y
        lda     bb_x1
        sta     g_x
        lda     bb_x2
        sta     g_fx2
        jmp     box_bg

startmask: .byte $FF, $3F, $0F, $03
endmask:   .byte $C0, $F0, $FC, $FF
        .segment "LOWCODE"

pairmask: .byte $C0, $30, $0C, $03
codebits: .byte $00, $55, $AA, $FF
bitof:    .byte 1, 2, 4, 8
g_rows:   .res 8
ega_c64:  .byte 0, 6, 5, 3, 2, 4, 9, 15, 11, 14, 13, 3, 10, 10, 7, 1
row40_lo: .repeat 25, I
            .byte <(I*40)
          .endrepeat
row40_hi: .repeat 25, I
            .byte >(I*40)
          .endrepeat
.endif
.endif
