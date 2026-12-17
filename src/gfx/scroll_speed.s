; ============================================================================
; Scroll speedcode — bank 4 ROML (linked with the bmpactor module),
; reached from bank 8's coarse shift through the bank-hop stub in the scroll
; RAM helper ($0A00, gfx/scroll_rom.s h_spd_*).  Rebased from the
; parked scroll_speedcode_WIP.patch, whose bank 8 ROMH home has since filled.
;
; ROW BY ROW.  Each of the 18 view rows is moved whole — its
; bitmap (312 B), then its screen (39 B) and colour (39 B) bytes — before the
; next row starts.  The first rebase moved each plane as ONE linear run across
; all rows: the bitmap alone took ~4 frames, during which every cell showed its
; neighbour's pixels in its own old colours (blocks flashing), and each row's
; run dragged the next row's first cell into the edge column (a column
; flashing in place).  Per row, pixels and colours are out of step only for
; one row copy, and the edge column is never written: it keeps its old cell,
; exactly as the plain per-row shift left it until the column load.
;
; The coarse shift's bitmap plane is 5,752 bytes moved by 8 on every column
; step, and it is 34% of walking time in a wide room (priced by building a
; cart with the shift stubbed out).  The generic mover in scroll_rom.s runs it
; at ~13.8 cyc/B:
;
;       lda (ptr1),y / sta (ptr2),y / iny      = 5(+1) + 6 + 2
;
; Displacement-unrolled absolute indexing runs the same move at 10.375 cyc/B:
;
;       lda SRC+k,x  / sta DST+k,x             = 4 + 5,  X advanced once per 8
;
; `sta abs,x` costs 5 cycles whether or not it crosses a page, so only the
; SOURCE needs page-aligning — hence SPLIT_UP/SPLIT_DN cut each row's run at
; page boundaries, so no load ever crosses a page and the +1 is gone.
;
; ORDER IS LOAD-BEARING.  Source and destination overlap by 8, so every read
; of a byte must happen before the write that destroys it.  Ascending, in
; blocks that are themselves ascending, is what guarantees that.  Do NOT
; rewrite this as a stride-256 interleaved unroll (the form that is ~53 B per
; 2 KB instead of 57 B per 256 B): with an 8-byte overlap, pair p writes
; pS+0..7 at iterations 0..7 while pair p-1 reads those same addresses at
; iterations S-8..S-1 — i.e. after the write.  It corrupts exactly 8 bytes per
; pair and NO timing measurement shows it; it only shows as a smeared column.
;
; COST: 57 bytes per block (each row is 2-3 blocks + a 22-byte screen/colour
; loop).  An 8-pair unroll is the sweet
; spot — 16 pairs is 9.69 cyc/B for 105 B/block (nearly double the bytes for
; 7% more speed), 4 pairs is 11.75 cyc/B for 33 B/block (a straight linear
; trade, no advantage).  The blocks are independent straight-line code, so if
; the free ROMH run is ever too small the sequence can be SPLIT across runs
; and chained with a 3-byte jmp — fragmentation costs 3 B per hop, not a
; redesign.
; ============================================================================

.export _scroll_speed_left
.export _scroll_speed_right

BITMAP = $2000
SCREEN_RAM = $0400
COLOR_RAM = $D800
ROWS   = 18

; ---------------------------------------------------------------------------
; BLK_UP: move `n` bytes ascending from `base` to `base-8`, 8 pairs per pass.
;   n must be a multiple of 8 and <= 256, and base..base+n-1 must sit in ONE
;   page so no load crosses (SPLIT_UP guarantees both).
; X is the running offset; A and X are clobbered, Y is untouched.
; ---------------------------------------------------------------------------
.macro BLK_UP base, n
    .local loop
    ldx #0
loop:
    .repeat 8, k
    lda base+k,x
    sta base-8+k,x
    .endrepeat
    txa
    clc
    adc #8
    tax
    .if n = 256
    bne loop            ; X wrapped 248 -> 0: block done
    .else
    cpx #n
    bne loop
    .endif
.endmacro

; ---------------------------------------------------------------------------
; BLK_DN: move `n` bytes DESCENDING from `base` to `base+8`, 8 pairs per pass.
;   Same page rule as BLK_UP.  Groups run high-to-low, so the 8-byte overlap
;   is safe: group X writes base+X+8..15, the source bytes of group X+8, which
;   was already read.  X counts n-8 .. 0; at X=0 the sbc borrows and `bcs`
;   exits after exactly n/8 passes.
; ---------------------------------------------------------------------------
.macro BLK_DN base, n
    .local loop
    ldx #(n - 8)
loop:
    .repeat 8, k
    lda base+k,x
    sta base+8+k,x
    .endrepeat
    txa
    sec
    sbc #8
    tax
    bcs loop
.endmacro

; ---------------------------------------------------------------------------
; SPLIT_UP / SPLIT_DN: cover the source range [lo, hi) (< 3 pages long) with
; blocks that never cross a page.  UP runs the blocks low to high, DN high to
; low — the order the 8-byte overlap needs across blocks too.
; ---------------------------------------------------------------------------
.macro SPLIT_UP lo, hi
    .local p1, p2
    p1 = (lo & $FF00) + $100
    .if hi <= p1
        BLK_UP lo, (hi - lo)
    .else
        BLK_UP lo, (p1 - lo)
        p2 = p1 + $100
        .if hi <= p2
            BLK_UP p1, (hi - p1)
        .else
            BLK_UP p1, 256
            BLK_UP p2, (hi - p2)
        .endif
    .endif
.endmacro

.macro SPLIT_DN lo, hi
    .local q1, q2
    q1 = (hi - 1) & $FF00
    .if lo >= q1
        BLK_DN lo, (hi - lo)
    .else
        BLK_DN q1, (hi - q1)
        q2 = q1 - $100
        .if lo >= q2
            BLK_DN lo, (q1 - lo)
        .else
            BLK_DN q2, 256
            BLK_DN lo, (q2 - lo)
        .endif
    .endif
.endmacro

; ---------------------------------------------------------------------------
; One row, LEFT (camera pans right): cells 1..39 -> 0..38, cell 39 untouched.
;   bitmap  [R+8, R+320) -> R           screen/colour  [C+1, C+40) -> C
; ---------------------------------------------------------------------------
.macro ROW_L r
    .local lo, hi, txt
    lo = BITMAP + r * 320 + 8
    hi = BITMAP + r * 320 + 320
    SPLIT_UP lo, hi
    ldx #0
txt:
    lda SCREEN_RAM + r * 40 + 1,x
    sta SCREEN_RAM + r * 40,x
    lda COLOR_RAM + r * 40 + 1,x
    sta COLOR_RAM + r * 40,x
    inx
    cpx #39
    bne txt
.endmacro

; ---------------------------------------------------------------------------
; One row, RIGHT (camera pans left): cells 0..38 -> 1..39, cell 0 untouched.
;   bitmap  [R, R+312) -> R+8           screen/colour  [C, C+39) -> C+1
; ---------------------------------------------------------------------------
.macro ROW_R r
    .local lo, hi, txt
    lo = BITMAP + r * 320
    hi = BITMAP + r * 320 + 312
    SPLIT_DN lo, hi
    ldx #38
txt:
    lda SCREEN_RAM + r * 40,x
    sta SCREEN_RAM + r * 40 + 1,x
    lda COLOR_RAM + r * 40,x
    sta COLOR_RAM + r * 40 + 1,x
    dex
    bpl txt
.endmacro

.segment "CODE"

; Rows run top to bottom in both directions (rows never overlap each other).
;
; MUSIC PUMP BETWEEN ROWS.  The whole shift is ~76k cycles, about
; four PAL frames, and it runs under the $0200 trampoline's SEI, so the music
; raster IRQ could not deliver: snd_tick discards the backlog (never bursts),
; each column cost ~3 musical frames, and
; the music slowed ~18% while walking a scrolling room.  A pump after each row
; (~4.2k cycles apart) delivers on time without opening an IRQ window, so a
; row's pixels and colours still move as one unit.  Pump contract holds here:
; the h_spd_* hop stamped EF_BANK_SHADOW = 4 (mode stays $07, as stamped by
; the trampoline), $01 = $37, I = 1.  The pump clobbers A/X/Y; every row
; reloads X.  Surplus calls are cheap (snd_tick's elapsed == 0 guard).
.include "../snd/snd_state.inc"     ; SND_PUMP_VEC

pump:
    jmp (SND_PUMP_VEC)

_scroll_speed_left:
    .repeat ROWS, r
    ROW_L r
    .if r < ROWS - 1
    jsr pump
    .endif
    .endrepeat
    rts

_scroll_speed_right:
    .repeat ROWS, r
    ROW_R r
    .if r < ROWS - 1
    jsr pump
    .endif
    .endrepeat
    rts
