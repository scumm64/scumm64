; =============================================================================
; lc_bank.s — runtime limb compositor, the code of a compositor bank
; (docs/archive/design_runtime_limb_compositor.md).  Linked at $8000-$8DFF
; (lc/lc_bank.cfg); build_crt.py copies the binary into every compositor bank,
; ahead of the tables ($8E00) and the costume data ($9E00) that
; tools/graphics/limb_compositor.py emits there (format: its "Bank emitter" comment).
;
; Entered through the $0200 trampoline (do_rom_call): SEI, $01=$37, this
; bank mapped in 16K mode, $CF07 = function id.  Nothing game-specific lives
; here: the costume, the chores and the sprite blocks come from the caller.
;
; LC_FUNC_COMPOSE (0) — one frame of one composited actor, SCUMM's order:
;   the scripts' posts, then draw, then animateCostume (increaseAnims).
;   in:  LC_IN_COSTUME; LC_IN_FLAGS (LC_F_RESET: reset the limbs first;
;        LC_F_FORCE: recompose even if the pose is unchanged; LC_F_STEP: step
;        the limbs after drawing); LC_IN_NCHORE + LC_IN_CHORES, posted in
;        order (startAnimActor / costumeDecodeData; chore 1 resets);
;        LC_IN_SET (which sprites and blocks: spr_set / blk_set);
;        LC_IN_X / LC_IN_Y (the actor's position, game px).
;   state: the limb state (LC_STATE, lc_ram.inc) persists between calls;
;        the caller swaps a second actor's in and out.
;   out: the cells composed into the set's blocks when the pose changed
;        (LC_RES_DIRTY = 1), and placed every call: the set's sprites'
;        X/Y, colour, pointer, $D010/$D01D/$D015 bits (the set's other bits
;        cleared).  A pose missing from the layout table reuses the last
;        layout (clipped).
; =============================================================================

        .setcpu "6502"
        .include "../game/game_limits.inc"
        .include "lc_ram.inc"

FUNC_ID  = $CF07

LC_TABLES = $8E00               ; page tables, tools/graphics/limb_compositor.py LC_TABLE_ORDER
HI1     = LC_TABLES + $000
LO1     = LC_TABLES + $100
MH1     = LC_TABLES + $200
ML1     = LC_TABLES + $300
HI2     = LC_TABLES + $400
LO2     = LC_TABLES + $500
MH2     = LC_TABLES + $600
ML2     = LC_TABLES + $700
HI3     = LC_TABLES + $800
LO3     = LC_TABLES + $900
MH3     = LC_TABLES + $A00
ML3     = LC_TABLES + $B00
M0      = LC_TABLES + $C00
DECH    = LC_TABLES + $D00
DECL    = LC_TABLES + $E00
PEARSON = LC_TABLES + $F00
LC_HDR  = $9E00                 ; 'L' 'C' format n, n x (costume, block.w)

NOT_DRAWN = $7B                 ; CODE_NOTHING
SCROLL_X  = $CFEA               ; u16, game px (romcall.h)
SPR_PTRS  = $07F8               ; screen $0400's sprite pointers (game.c SPRITE_PTRS)
VIC_SPR_X   = $D000
VIC_SPR_MSB = $D010
VIC_SPR_EN  = $D015
VIC_SPR_XX  = $D01D
VIC_SPR_COL = $D027

; Canvas: a guard byte, then 21 rows of 3 data bytes + 1 guard (a shifted
; row spills at most one byte past either side, into a guard).  Decimation
; buffer after it, to the end of the $0340-$03BF scratch.
CANVAS  = $0340                 ; .. $03BF (128 B)
CROW    = CANVAS + 1
HBUF    = CANVAS + 1 + 21 * 4   ; $0395
HBUF_SIZE = 128 - 1 - 21 * 4    ; 43 B
; Staging for all but the last cell of a recompose (commit copies them into
; the blocks with the last one, straight from the canvas): the bottom half of
; the hardware stack page.  Only inside this SEI'd call, whose stack stays
; near the top of the page (the main loop calls in shallow); entry asserts it.
STG     = $0100                 ; 2 x 64 B, $0100-$017F

; ZP window $B0-$BF, saved / restored around every call
ZP_BASE = $B0
SRC     = $B0
DST     = $B2
DST1    = $B4
CELP    = $B6
CSRC    = $B8
HP      = $BA
P       = $BC
JA      = $BE
JE1     = $BF

        .segment "CODE"

; $8000: the trampoline's JSR target
entry:
        lda FUNC_ID
        bne @rts                ; LC_FUNC_COMPOSE is the only function
        tsx                     ; STG (the stack page's bottom half) must be
        cpx #$A0                ;   well clear of the stack: else skip the
        bcc @rts                ;   frame (the main loop calls in shallow)
        ldx #15
@sv:    lda ZP_BASE,x
        sta LC_ZPSAVE,x
        dex
        bpl @sv
        ldy LC_IN_SET
        lda mul3,y
        sta LC_SOFF
        jsr compose
        jsr place
        ldx #15
@rs:    lda LC_ZPSAVE,x
        sta ZP_BASE,x
        dex
        bpl @rs
@rts:   rts

; -----------------------------------------------------------------------------
compose:
        lda #0
        sta LC_RES_DIRTY
        ; Find the costume's block: the one baked for LC_IN_FACING (block +1),
        ; else its first (a costume baked for one facing — the fighters —
        ; matches whatever the actor faces).  limb_compositor.py BankReader.
        lda #0
        sta P+1                 ; P+1 = 0: no block yet
        ldx LC_HDR+3            ; blocks in this bank
        beq @none
        ldy #0
@find:  lda LC_HDR+4,y
        cmp LC_IN_COSTUME
        bne @next
        lda LC_HDR+5,y
        sta SRC
        lda LC_HDR+6,y
        sta SRC+1
        lda P+1
        bne :+                  ; keep the first match
        lda SRC
        sta P
        lda SRC+1
        sta P+1
:       sty LC_TMP
        ldy #1
        lda (SRC),y             ; this block's facing
        ldy LC_TMP
        cmp LC_IN_FACING
        bne @next
        lda SRC                 ; exact facing: take it
        sta P
        lda SRC+1
        sta P+1
        bne @found              ; always (blocks live at $9Exx+)
@next:  iny
        iny
        iny
        dex
        bne @find
        lda P+1
        bne @found
@none:  lda #0                  ; not in this bank: place nothing
        sta LC_LAY+1
        rts
@found:
        ldy #2
        lda (P),y
        sta LC_INK
        iny
        lda (P),y
        sta LC_NDRAWN
        clc
        adc #4
        tay                     ; -> nbody
        lda (P),y
        sta LC_NBODY
        iny
        tya
        clc
        adc P
        sta LC_PBODY
        lda P+1
        adc #0
        sta LC_PBODY+1
        tya
        clc
        adc LC_NBODY
        tay                     ; -> chores.w cmds.w celdir.w hash.w
        ldx #0
@ptrs:  lda (P),y
        sta LC_PCH,x
        iny
        inx
        cpx #8
        bne @ptrs

        lda LC_IN_FLAGS
        and #LC_F_RESET
        beq :+
        jsr limb_reset
        lda #0
        sta LC_LAY+1            ; no layout yet
:       lda #0
        sta LC_CHI
@post:  ldx LC_CHI
        cpx LC_IN_NCHORE
        beq @posted
        lda LC_IN_CHORES,x
        jsr limb_decode
        inc LC_CHI
        bne @post
@posted:
        jsr draw_key            ; A = 0 when the pose did not change
        bne @look
        lda LC_IN_FLAGS
        and #LC_F_FORCE
        beq @step
@look:  jsr lookup              ; a miss keeps the previous layout
        lda LC_LAY+1
        beq @step               ; never had one

        lda LC_LAY
        sta P
        lda LC_LAY+1
        sta P+1
        ldy #0
        lda (P),y
        sta LC_NCELL
        lda #0
        sta LC_CELLI
@cell:  lda LC_CELLI
        cmp LC_NCELL
        beq @done
        asl
        asl
        tay
        iny                     ; 1 + 4 * cell
        lda (P),y
        sta LC_CDX
        iny
        lda (P),y
        sta LC_CDY
        iny
        lda (P),y
        sta LC_FLG
        iny
        lda (P),y
        sta LC_CMASK
        jsr compose_cell
        inc LC_CELLI
        bne @cell
@done:  jsr commit
        lda #1
        sta LC_RES_DIRTY
@step:  lda LC_IN_FLAGS
        and #LC_F_STEP
        beq :+
        jsr limb_step
:       rts

; -----------------------------------------------------------------------------
; The new cells into the set's blocks in one burst, once the raster is clear
; of the actor's rows, so the place that follows moves the sprites in the same
; few raster lines: a screen never shows new images at the old layout's
; positions.  Band waited out: raster lines [y + 50 - 120, y + 50 + 8] (the
; figure stands at most ~72 lines tall above its feet, plus the ~40 lines the
; copies and place take).  Lines past 255 are always clear (bottom border).
commit:
        lda LC_IN_Y
        sec
        sbc #70                 ; y + 50 - 120
        bcs :+
        lda #0
:       sta LC_TMP
        lda LC_IN_Y
        clc
        adc #58                 ; y + 50 + 8
        bcc :+
        lda #$FF
:       sec
        sbc LC_TMP
        sta LC_TMP2             ; band height
@wait:  lda $D011
        bmi @go                 ; raster line >= 256
        lda $D012
        sec
        sbc LC_TMP
        cmp LC_TMP2
        bcc @wait
@go:    lda #0
        sta LC_CELLI
@stg:   jsr cell_blk            ; DST = this cell's block
        ldx LC_CELLI
        inx
        cpx LC_NCELL
        beq @last
        dex
        txa
        lsr
        ror
        ror
        sta CSRC
        lda #>STG
        sta CSRC+1
        ldy #62
:       lda (CSRC),y
        sta (DST),y
        dey
        bpl :-
        inc LC_CELLI
        bne @stg
@last:  lda DST
        sta SRC
        lda DST+1
        sta SRC+1
        jmp copy_canvas

; DST = the block of cell LC_CELLI of the set, * 64.
cell_blk:
        lda LC_CELLI
        clc
        adc LC_SOFF
        tax
        lda blk_set,x
        sta DST
        lda #0
        .repeat 6
        asl DST
        rol a
        .endrep
        sta DST+1
        rts

; -----------------------------------------------------------------------------
; Every call: the current layout's cells onto the set's hardware sprites.
; sprite x = ((LC_IN_X + dx - scroll_x) << 1) + 24, y = LC_IN_Y + dy + 50; a
; cell off the 9-bit x range stays hidden.  Lower sprite numbers draw on top
; (the layouts put the X-expanded cell last).
place:
        lda #0
        sta LC_PEN
        sta LC_PXX
        sta LC_PMSB
        sta LC_NCELL
        sta LC_CELLI
        lda LC_LAY+1
        bne :+
        jmp @apply              ; no layout
:       sta P+1
        lda LC_LAY
        sta P
        ldy #0
        lda (P),y
        sta LC_NCELL
@cell:  lda LC_CELLI
        cmp LC_NCELL
        bne :+
        jmp @apply
:       asl
        asl
        tay
        iny                     ; 1 + 4 * cell: dx
        ldx #0
        lda (P),y
        bpl :+
        dex
:       clc
        adc LC_IN_X
        sta LC_PX
        txa
        adc LC_IN_X+1
        sta LC_PX+1
        sec
        lda LC_PX
        sbc SCROLL_X
        sta LC_PX
        lda LC_PX+1
        sbc SCROLL_X+1
        sta LC_PX+1
        asl LC_PX
        rol LC_PX+1
        clc
        lda LC_PX
        adc #24
        sta LC_PX
        bcc :+
        inc LC_PX+1
:       iny                     ; dy
        lda (P),y
        clc
        adc LC_IN_Y
        clc
        adc #50
        sta LC_PY
        iny                     ; flags: bit 0 = X-expanded
        lda (P),y
        sta LC_TMP
        lda LC_CELLI
        clc
        adc LC_SOFF
        tax                     ; X = set entry
        ldy spr_set,x           ; Y = sprite
        lsr LC_TMP
        bcc :+
        lda bitmask,y
        ora LC_PXX
        sta LC_PXX
:       lda LC_PX+1
        cmp #2
        bcs @next
        lsr
        bcc :+
        lda bitmask,y
        ora LC_PMSB
        sta LC_PMSB
:       lda bitmask,y
        ora LC_PEN
        sta LC_PEN
        lda LC_INK
        sta VIC_SPR_COL,y
        lda blk_set,x
        sta SPR_PTRS,y
        tya
        asl
        tay
        lda LC_PX
        sta VIC_SPR_X,y
        lda LC_PY
        sta VIC_SPR_X+1,y
@next:  inc LC_CELLI
        jmp @cell
@apply: ldx LC_IN_SET
        lda set_mask,x
        eor #$FF
        sta LC_TMP
        lda VIC_SPR_MSB
        and LC_TMP
        ora LC_PMSB
        sta VIC_SPR_MSB
        lda VIC_SPR_XX
        and LC_TMP
        ora LC_PXX
        sta VIC_SPR_XX
        lda VIC_SPR_EN
        and LC_TMP
        ora LC_PEN
        sta VIC_SPR_EN
        rts

; -----------------------------------------------------------------------------
; Limb engine: SCUMM startAnimActor / costumeDecodeData over the drawn limbs.

limb_reset:
        lda #0
        sta LC_STOP
        lda #$FF
        ldx LC_NDRAWN
        beq @r
@l:     dex
        sta LC_CUR,x
        bne @l
@r:     rts

; A = chore.  The init chore (1) resets the costume first (startAnimActor).
limb_decode:
        cmp #1
        bne @go
        pha
        jsr limb_reset
        pla
@go:    sta LC_TMP
        lda LC_PCH
        sta P
        lda LC_PCH+1
        sta P+1
        ldy #0
        lda (P),y               ; chores in the table
        tax
        beq @ret
        iny
@scan:  lda (P),y
        cmp LC_TMP
        beq @hit
        iny
        iny
        iny
        dex
        bne @scan
@ret:   rts
@hit:   iny
        lda (P),y
        pha
        iny
        lda (P),y
        sta P+1
        pla
        sta P
        ldy #0
        lda (P),y
        sta LC_ENTN
        beq @ret
        iny
@ent:   lda (P),y               ; op << 5 | limb index
        tax
        and #7
        sta LC_IDX
        txa
        lsr
        lsr
        lsr
        lsr
        lsr
        sta LC_OP
        iny
        ldx LC_IDX
        cmp #2
        bcs @other
        lda (P),y               ; set: cur = start = a, end = b
        sta LC_CUR,x
        sta LC_START,x
        iny
        lda (P),y
        sta LC_END,x
        iny
        lda LC_OP
        sta LC_ONCE,x
        jmp @next
@other: iny
        iny
        cmp #2
        bne @stop
        lda #$FF                ; hide
        sta LC_CUR,x
        bne @next
@stop:  lda bitmask,x
        ldx LC_OP
        cpx #3
        bne @unstop
        ora LC_STOP
        sta LC_STOP
        jmp @next
@unstop:
        eor #$FF
        and LC_STOP
        sta LC_STOP
@next:  dec LC_ENTN
        bne @ent
        rts

; LC_CODE[i] = the cel code limb i draws, or NOT_DRAWN.  Out: A = number of
; limbs whose code changed (0 = same pose as the last call).
draw_key:
        lda LC_PCMD
        sta P
        lda LC_PCMD+1
        sta P+1
        lda #0
        sta LC_TMP2
        ldx #0
@k:     cpx LC_NDRAWN
        beq @d
        ldy LC_CUR,x
        cpy #$FF
        beq @nd
        lda LC_STOP
        and bitmask,x
        bne @nd
        lda (P),y
        and #$7F
        bpl @set                ; (always)
@nd:    lda #NOT_DRAWN
@set:   cmp LC_CODE,x
        beq @n
        sta LC_CODE,x
        inc LC_TMP2
@n:     inx
        bne @k
@d:     lda LC_TMP2
        rts

; SCUMM increaseAnims: every limb with a command (stopped ones too) moves on
; one command; a looping limb wraps to its start, a play-once limb holds at
; its end; commands $78 (sound) / $7C are stepped over unless start == end.
limb_step:
        lda LC_PCMD
        sta P
        lda LC_PCMD+1
        sta P+1
        ldx LC_NDRAWN
@l:     dex
        bmi @r
        lda LC_CUR,x
        cmp #$FF
        beq @l
        tay
        lda #0
        sta LC_TMP              ; 256-pass guard (ScummVM loops until a non-skip)
@adv:   lda LC_ONCE,x
        bne @once
        tya
        cmp LC_END,x
        bcc @inc
        lda LC_START,x          ; looping: past the end -> start
        tay
        jmp @chk
@inc:   iny
        jmp @chk
@once:  tya
        cmp LC_END,x
        beq @chk
        iny
@chk:   lda (P),y
        cmp #$7C
        beq @skip
        cmp #$78
        bne @put
@skip:  lda LC_START,x
        cmp LC_END,x
        beq @put
        dec LC_TMP
        bne @adv
@put:   tya
        sta LC_CUR,x
        jmp @l
@r:     rts

; Body key -> layout record (two Pearson hashes, CHD displacement).
; Out: C=0 and LC_LAY, or C=1 on a miss.
lookup:
        lda LC_PHASH
        sta P
        lda LC_PHASH+1
        sta P+1
        ldy #2
        lda (P),y
        sta LC_H1
        iny
        lda (P),y
        sta LC_H2
        lda LC_PBODY
        sta CSRC
        lda LC_PBODY+1
        sta CSRC+1
        ldy #0
@h:     cpy LC_NBODY
        beq @hd
        lda (CSRC),y            ; body limb index
        tax
        lda LC_CODE,x           ; key byte
        sta LC_TMP
        eor LC_H1
        tax
        lda PEARSON,x
        sta LC_H1
        lda LC_TMP
        eor LC_H2
        tax
        lda PEARSON,x
        sta LC_H2
        iny
        bne @h
@hd:    ldy #0
        lda (P),y               ; bmask
        and LC_H1
        clc
        adc #6
        tay
        lda (P),y               ; disp[h1 & bmask]
        eor LC_H2
        ldy #1
        and (P),y               ; & mmask = slot
        asl
        sta LC_TMP              ; 2 * slot (mmask <= 127)
        ldy #0
        lda (P),y
        clc
        adc #7                  ; slots = hash + 6 + bmask + 1
        adc P
        sta CSRC
        lda P+1
        adc #0
        sta CSRC+1
        ldy LC_TMP
        lda (CSRC),y
        cmp LC_H1
        bne @miss
        iny
        lda (CSRC),y            ; layout index
        cmp #$FF
        beq @miss
        sta LC_TMP
        ldy #4
        lda (P),y
        sta LC_LAY
        iny
        lda (P),y
        sta LC_LAY+1
        lda #0                  ; LC_LAY += index * 13 (= x4 + x8 + x1)
        sta LC_T4+1
        lda LC_TMP
        asl
        rol LC_T4+1
        asl
        rol LC_T4+1
        sta LC_T4
        clc
        adc LC_TMP
        sta LC_ACC
        lda LC_T4+1
        adc #0
        sta LC_ACC+1
        asl LC_T4
        rol LC_T4+1
        clc
        lda LC_ACC
        adc LC_T4
        sta LC_ACC
        lda LC_ACC+1
        adc LC_T4+1
        sta LC_ACC+1
        clc
        lda LC_LAY
        adc LC_ACC
        sta LC_LAY
        lda LC_LAY+1
        adc LC_ACC+1
        sta LC_LAY+1
        clc
        rts
@miss:  sec
        rts

; X = limb index, A = code -> C=0 and CELP = cel record, or C=1.
find_cel:
        sta LC_TMP
        lda LC_PCEL
        sta CSRC
        lda LC_PCEL+1
        sta CSRC+1
@walk:  cpx #0
        beq @here
        ldy #1
        lda (CSRC),y            ; count
        asl
        clc
        adc #2
        adc CSRC
        sta CSRC
        bcc :+
        inc CSRC+1
:       dex
        jmp @walk
@here:  ldy #0
        lda LC_TMP
        sec
        sbc (CSRC),y            ; code - first
        bcc @none
        iny
        cmp (CSRC),y
        bcs @none
        asl
        clc
        adc #2
        tay
        lda (CSRC),y
        sta CELP
        iny
        lda (CSRC),y
        sta CELP+1
        ora CELP
        beq @none
        clc
        rts
@none:  sec
        rts

; -----------------------------------------------------------------------------
; One cell: every limb in the cell's limb mask, positioned the SCUMM way
; (accumulated moves over the drawn limbs), into the canvas; then the canvas
; into the cell's sprite block.
compose_cell:
        lda #0
        ldx #21 * 4 - 1         ; the guards too: blits only OR into them
@clr:   sta CROW,x
        dex
        bpl @clr
        sta LC_ACCX
        sta LC_ACCY
        sta LC_LIMB
@limb:  ldx LC_LIMB
        cpx LC_NDRAWN
        beq @copy
        lda LC_CODE,x
        cmp #NOT_DRAWN
        beq @next
        jsr find_cel
        bcs @next
        ldy #2
        lda (CELP),y            ; rel_x
        clc
        adc LC_ACCX
        sta LC_DX
        iny
        lda (CELP),y            ; rel_y
        clc
        adc LC_ACCY
        sta LC_DY
        iny
        lda (CELP),y            ; move_x
        clc
        adc LC_ACCX
        sta LC_ACCX
        iny
        lda (CELP),y            ; move_y
        clc
        adc LC_ACCY
        sta LC_ACCY
        ldx LC_LIMB
        lda bitmask,x
        and LC_CMASK
        beq @next
        lda LC_DX
        sec
        sbc LC_CDX
        sta LC_DX
        lda LC_DY
        sec
        sbc LC_CDY
        sta LC_DY
        jsr blit_cel
@next:  inc LC_LIMB
        bne @limb
@copy:  ldx LC_CELLI          ; the last cell stays in the canvas (commit)
        inx
        cpx LC_NCELL
        beq @kept
        dex
        txa                     ; else into its staging slot, STG + 64 * cell
        lsr
        ror
        ror
        sta SRC
        lda #>STG
        sta SRC+1
        jmp copy_canvas
@kept:  rts

; The canvas rows (minus their guards) into a 63-byte cell at SRC.
copy_canvas:
        ldx #20 * 4
        ldy #20 * 3
@row:   lda CROW,x
        sta (SRC),y
        iny
        lda CROW+1,x
        sta (SRC),y
        iny
        lda CROW+2,x
        sta (SRC),y
        tya
        sec
        sbc #5
        tay
        txa
        sec
        sbc #4
        tax
        bpl @row
        rts

; -----------------------------------------------------------------------------
; One cel into the canvas at (LC_DX, LC_DY) relative to the cell: clip rows,
; then the normal or X-expanded path.
blit_cel:
        ldy #0
        lda (CELP),y
        sta LC_WB
        iny
        lda (CELP),y
        sta LC_H
        lda LC_DY
        bpl @dypos
        eor #$FF
        clc
        adc #1                  ; first visible cel row
        cmp LC_H
        bcs @none
        sta LC_Y0
        lda #0
        sta LC_R0
        beq @vdone
@dypos: cmp #21
        bcs @none
        sta LC_R0
        lda #0
        sta LC_Y0
@vdone: lda LC_H
        sec
        sbc LC_Y0
        sta LC_ROWS
        lda #21
        sec
        sbc LC_R0
        cmp LC_ROWS
        bcs :+
        sta LC_ROWS
:       clc                     ; SRC = CELP + 6 + y0 * wb
        lda CELP
        adc #6
        sta SRC
        lda CELP+1
        adc #0
        sta SRC+1
        ldx LC_Y0
        beq @src
@mul:   clc
        lda SRC
        adc LC_WB
        sta SRC
        bcc :+
        inc SRC+1
:       dex
        bne @mul
@src:   lda LC_FLG
        lsr
        bcc :+
        jmp blit_xexp
:       lda LC_DX
        jmp blit_rows
@none:  rts

; X-expanded cell: decimate the cel's visible rows (2 game px -> 1 sprite
; px; a pair keeps its left pixel if opaque, else its right; pairs on the
; cell's grid, so an odd dx shifts each row one game px first) into HBUF, a
; chunk of rows at a time, and blit each chunk at sprite-px floor(dx / 2).
blit_xexp:
        lda SRC
        sta CSRC
        lda SRC+1
        sta CSRC+1
        lda LC_ROWS
        sta LC_ROWSV
        ldx LC_WB
        lda LC_DX
        lsr
        bcs @odd
        txa                     ; even: (wb + 1) / 2 bytes
        adc #1
        lsr
        sta LC_HWB
        lda decw_l-1,x
        sta LC_DVEC
        lda decw_h-1,x
        sta LC_DVEC+1
        jmp @go
@odd:   txa                     ; odd: (wb + 2) / 2 bytes (carry set)
        adc #1
        lsr
        sta LC_HWB
        lda deco_l-1,x
        sta LC_DVEC
        lda deco_h-1,x
        sta LC_DVEC+1
@go:    ldx LC_HWB
        lda chunk_rows-1,x
        sta LC_CAP
        lda LC_DX
        cmp #$80
        ror
        sta LC_QOFF
@chunk: lda LC_ROWSV
        cmp LC_CAP
        bcc :+
        lda LC_CAP
:       sta LC_ROWSD
        sta LC_NCH
        sta LC_ROWS
        lda #<HBUF
        sta HP
        lda #>HBUF
        sta HP+1
        jsr @call
        lda #<HBUF
        sta SRC
        lda #>HBUF
        sta SRC+1
        lda LC_HWB
        sta LC_WB
        lda LC_QOFF
        jsr blit_rows
        lda LC_R0
        clc
        adc LC_NCH
        sta LC_R0
        lda LC_ROWSV
        sec
        sbc LC_NCH
        sta LC_ROWSV
        bne @chunk
        rts
@call:  jmp (LC_DVEC)

; Decimate LC_ROWSD rows of n source bytes (CSRC, stride n) into HP (stride
; (n+1)/2).  HBUF lies in one page, so HP never carries.
.macro DECW n
.local row
row:
        .repeat (n + 1) / 2, h
        ldy #2 * h
        lda (CSRC),y
        tax
        lda DECH,x
        .if 2 * h + 1 < n
        sta LC_TMP
        ldy #2 * h + 1
        lda (CSRC),y
        tax
        lda DECL,x
        ora LC_TMP
        .endif
        ldy #h
        sta (HP),y
        .endrep
        clc
        lda CSRC
        adc #n
        sta CSRC
        bcc :+
        inc CSRC+1
        clc
:       lda HP
        adc #(n + 1) / 2
        sta HP
        dec LC_ROWSD
        beq :+
        jmp row
:       rts
.endmacro

; Odd dx: the row shifted right one game px is s[j] = HI1[b[j]] | LO1[b[j-1]]
; (j = 0..n, b[-1] = b[n] = 0); out[h] = DECH[s[2h]] | DECL[s[2h+1]].
.macro SHIFTED j, n
        .if j < n
        ldy #j
        lda (CSRC),y
        tax
        lda HI1,x
        .if j > 0
        sta LC_TMP2
        .endif
        .endif
        .if j > 0 && j - 1 < n
        ldy #j - 1
        lda (CSRC),y
        tax
        lda LO1,x
        .if j < n
        ora LC_TMP2
        .endif
        .endif
.endmacro

.macro DECWO n
.local row
row:
        .repeat (n + 2) / 2, h
        SHIFTED 2 * h, n
        tax
        lda DECH,x
        .if 2 * h + 1 <= n
        sta LC_TMP
        SHIFTED 2 * h + 1, n
        tax
        lda DECL,x
        ora LC_TMP
        .endif
        ldy #h
        sta (HP),y
        .endrep
        clc
        lda CSRC
        adc #n
        sta CSRC
        bcc :+
        inc CSRC+1
        clc
:       lda HP
        adc #(n + 2) / 2
        sta HP
        dec LC_ROWSD
        beq :+
        jmp row
:       rts
.endmacro

dec_w1: DECW 1
dec_w2: DECW 2
dec_w3: DECW 3
dec_w4: DECW 4
dec_w5: DECW 5
dec_w6: DECW 6
dec_o1: DECWO 1
dec_o2: DECWO 2
dec_o3: DECWO 3
dec_o4: DECWO 4
dec_o5: DECWO 5
dec_o6: DECWO 6

; -----------------------------------------------------------------------------
; Blit LC_ROWS rows of LC_WB bytes from SRC (stride LC_WB) into canvas row
; LC_R0 at pixel offset A (signed; game px, or sprite px for an X-expanded
; row).  dst = (dst & MHp[b]) | HIp[b] and (dst+1 & MLp[b]) | LOp[b].
blit_rows:
        sta LC_TMP
        and #3
        tax                     ; phase
        lda LC_TMP
        cmp #$80
        ror
        cmp #$80
        ror
        sta LC_K0               ; floor(offset / 4)
        lda LC_R0
        asl
        asl
        clc
        adc #<CROW
        sta DST
        lda #>CROW
        adc #0
        sta DST+1
        lda LC_K0
        bpl :+
        dec DST+1
:       clc
        adc DST
        sta DST
        bcc :+
        inc DST+1
:       lda #3                  ; JE1 = min(wb, 3 - k0)
        sec
        sbc LC_K0
        bmi @none
        cmp LC_WB
        bcc :+
        lda LC_WB
:       sta JE1
        lda LC_K0               ; JA = max(0, -k0) (phase 0) / max(0, -1-k0)
        eor #$FF
        cpx #0
        bne :+
        clc
        adc #1
:       cmp #$80                ; (cpx set the flags, not A)
        bcc :+
        lda #0
:       sta JA
        cmp JE1
        bcs @none
        lda DST
        clc
        adc #1
        sta DST1
        lda DST+1
        adc #0
        sta DST1+1
        lda @jl,x
        sta LC_TMP
        lda @jh,x
        pha
        lda LC_TMP
        pha
        rts
@none:  rts
@jl:    .byte <(rows_p0-1), <(rows_p1-1), <(rows_p2-1), <(rows_p3-1)
@jh:    .byte >(rows_p0-1), >(rows_p1-1), >(rows_p2-1), >(rows_p3-1)

.macro NEXTROW loop
        dec LC_ROWS
        beq :+++
        clc
        lda SRC
        adc LC_WB
        sta SRC
        bcc :+
        inc SRC+1
:       clc
        lda DST
        adc #4
        sta DST
        bcc :+
        inc DST+1
:       clc
        lda DST1
        adc #4
        sta DST1
        bcc loop
        inc DST1+1
        jmp loop
:       rts
.endmacro

rows_p0:
@row:   ldy JA
@byte:  lda (SRC),y
        beq @skip
        tax
        lda (DST),y
        and M0,x
        ora (SRC),y
        sta (DST),y
@skip:  iny
        cpy JE1
        bne @byte
        NEXTROW @row

.macro ROWS_P hi, lo, mh, ml
.local row, byte, skip
row:    ldy JA
byte:   lda (SRC),y
        beq skip
        tax
        lda (DST),y
        and mh,x
        ora hi,x
        sta (DST),y
        lda (DST1),y
        and ml,x
        ora lo,x
        sta (DST1),y
skip:   iny
        cpy JE1
        bne byte
        NEXTROW row
.endmacro

rows_p1: ROWS_P HI1, LO1, MH1, ML1
rows_p2: ROWS_P HI2, LO2, MH2, ML2
rows_p3: ROWS_P HI3, LO3, MH3, ML3

; -----------------------------------------------------------------------------
        .segment "RODATA"
bitmask:    .byte $01, $02, $04, $08, $10, $20, $40, $80
mul3:       .byte 0, 3, 6
; Sprite sets (LC_IN_SET), cells in priority order.  Set 0 = the ego's
; sprites 1, 2 (blocks 33, 34) + NPC slot 1's sprite 5 (block 37); set 1 =
; NPC slot 0's 3, 4 (35, 36) + slot 1's 6 (38).  game.c ACTOR_SPR_* /
; NPC*_SPR_*; lc_draw.s set_owned must match set_mask.
spr_set:    .byte 1, 2, 5,  3, 4, 6
blk_set:    .byte 33, 34, 37,  35, 36, 38
set_mask:   .byte %00100110, %01011000
chunk_rows: .byte HBUF_SIZE / 1, HBUF_SIZE / 2, HBUF_SIZE / 3, HBUF_SIZE / 4
decw_l:     .byte <dec_w1, <dec_w2, <dec_w3, <dec_w4, <dec_w5, <dec_w6
decw_h:     .byte >dec_w1, >dec_w2, >dec_w3, >dec_w4, >dec_w5, >dec_w6
deco_l:     .byte <dec_o1, <dec_o2, <dec_o3, <dec_o4, <dec_o5, <dec_o6
deco_h:     .byte >dec_o1, >dec_o2, >dec_o3, >dec_o4, >dec_o5, >dec_o6
