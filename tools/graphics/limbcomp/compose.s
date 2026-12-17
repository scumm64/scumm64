; Runtime limb compositor — Phase 0 cell compositor spike
; (docs/archive/design_runtime_limb_compositor.md §6.3, §10).
;
; compose_cell builds ONE 12x21 (or X-expanded 24x21) multicolour sprite cell
; from the limb cels that touch it, in limb order (a later cel covers an
; earlier one), and copies it into a 64-byte sprite block.  Run under py65 by
; tools/graphics/limb_compositor.py, which pokes the tables and the jobs and checks the
; result against its own render.  Not linked into any cart yet.
;
; Cel record:  wb, h, rows (wb bytes each, 2 bpp, 4 game px per byte, pixel 0
;              in bits 7-6, %00 transparent).
; Cell job:    flags (bit 0 = X-expanded), ncel, then per cel: ptr.w, dx, dy
;              = cel left/top minus cell left/top, game px, signed.
;
; Canvas: a guard byte, then 21 rows of 3 data bytes + 1 guard.  A shifted
; cel row spills at most one byte past either side of the cell; the spill
; lands in a guard (the row's own, or the previous row's), so the inner loop
; never clips per byte.  The copy drops the guards.

        .setcpu "6502"

CANVAS  = $0340
CROW    = CANVAS + 1

; 256-byte tables, page aligned.  For phase p (cel offset within a byte):
; HIp[b] = b >> 2p, LOp[b] = b << (8 - 2p), MHp / MLp = the AND mask that
; clears the opaque pixels of HIp[b] / LOp[b].  M0[b] clears b's own.
; DECH / DECL: 4 game px -> 2 sprite px (left of a pair if opaque, else
; right) in the high / low nibble.
HI1     = $1000
LO1     = $1100
MH1     = $1200
ML1     = $1300
HI2     = $1400
LO2     = $1500
MH2     = $1600
ML2     = $1700
HI3     = $1800
LO3     = $1900
MH3     = $1A00
ML3     = $1B00
M0      = $1C00
DECH    = $1D00
DECL    = $1E00
HBUF    = $0600             ; decimated cel rows (<= 21 x 3 bytes, one page)

; zero page
SRC     = $D0
DST     = $D2
DST1    = $D4
JOBP    = $D6
OUTP    = $D8
CELP    = $DA
DVEC    = $DC
HP      = $DE
NCEL    = $E0
WB      = $E1
H       = $E2
ROWS    = $E3
JA      = $E4
JE1     = $E5
FLG     = $E6
DX      = $E7
DY      = $E8
Y0      = $E9
R0      = $EA
K0      = $EB
TMP     = $EC
HWB     = $ED
JOBY    = $F1
TMP2    = $F2
ROWSV   = $F3

        .segment "CODE"
        .export compose_cell, blit_cel, blit_xexp, dec_w1, blit_rows, rows_p0, rows_p1, rows_p2, rows_p3

; in: JOBP -> cell job, OUTP -> 64-byte sprite block
compose_cell:
        lda #0
        .repeat 21, r
        sta CROW + r * 4
        sta CROW + r * 4 + 1
        sta CROW + r * 4 + 2
        .endrep
        ldy #0
        lda (JOBP),y
        sta FLG
        iny
        lda (JOBP),y
        sta NCEL
        beq @copy
        iny
@cel:   lda (JOBP),y
        sta CELP
        iny
        lda (JOBP),y
        sta CELP+1
        iny
        lda (JOBP),y
        sta DX
        iny
        lda (JOBP),y
        sta DY
        iny
        sty JOBY
        jsr blit_cel
        ldy JOBY
        dec NCEL
        bne @cel
@copy:
        .repeat 21, r
        .repeat 3, b
        ldy #r * 3 + b
        lda CROW + r * 4 + b
        sta (OUTP),y
        .endrep
        .endrep
        rts

; One cel into the canvas: clip rows, then the normal or X-expanded path.
blit_cel:
        ldy #0
        lda (CELP),y
        sta WB
        iny
        lda (CELP),y
        sta H
        lda DY
        bpl @dypos
        eor #$FF
        clc
        adc #1                  ; -dy: first visible cel row
        cmp H
        bcs @none
        sta Y0
        lda #0
        sta R0
        beq @vdone
@dypos: cmp #21
        bcs @none
        sta R0
        lda #0
        sta Y0
@vdone: lda H
        sec
        sbc Y0
        sta ROWS
        lda #21
        sec
        sbc R0
        cmp ROWS
        bcs :+
        sta ROWS
:       clc                     ; SRC = CELP + 2 + y0 * wb
        lda CELP
        adc #2
        sta SRC
        lda CELP+1
        adc #0
        sta SRC+1
        ldx Y0
        beq @src
@mul:   clc
        lda SRC
        adc WB
        sta SRC
        bcc :+
        inc SRC+1
:       dex
        bne @mul
@src:   lda FLG
        lsr
        bcs blit_xexp
        lda DX
        jmp blit_rows
@none:  rts

; X-expanded cell: decimate the cel's visible rows into HBUF (2 game px ->
; 1 sprite px; a pair keeps its left pixel if opaque, else its right), then
; blit HBUF once at sprite-px offset floor(dx / 2).  Pairs follow the cell's
; grid: at an odd dx a cel's pairs are (px -1, 0), (1, 2), ... — the odd
; decimators shift each row right one game px (HI1 / LO1) on the way.
blit_xexp:
        lda #<HBUF
        sta HP
        lda #>HBUF
        sta HP+1
        lda ROWS
        sta ROWSV
        ldx WB
        lda DX
        lsr
        bcs @odd
        txa                     ; even: (wb + 1) / 2 bytes
        adc #1
        lsr
        sta HWB
        lda @vl-1,x
        sta DVEC
        lda @vh-1,x
        sta DVEC+1
        jmp @go
@odd:   txa                     ; odd: (wb + 2) / 2 bytes (2 wb + 1 sprite px)
        adc #1                  ; carry set: + 2
        lsr
        sta HWB
        lda @ol-1,x
        sta DVEC
        lda @oh-1,x
        sta DVEC+1
@go:    jsr @call
        lda #<HBUF
        sta SRC
        lda #>HBUF
        sta SRC+1
        lda HWB
        sta WB
        lda DX
        cmp #$80
        ror
        jmp blit_rows
@call:  jmp (DVEC)
@vl:    .byte <dec_w1, <dec_w2, <dec_w3, <dec_w4, <dec_w5, <dec_w6
@vh:    .byte >dec_w1, >dec_w2, >dec_w3, >dec_w4, >dec_w5, >dec_w6
@ol:    .byte <dec_o1, <dec_o2, <dec_o3, <dec_o4, <dec_o5, <dec_o6
@oh:    .byte >dec_o1, >dec_o2, >dec_o3, >dec_o4, >dec_o5, >dec_o6

; Decimate ROWSV rows of n source bytes (SRC, stride n) into HP (stride
; (n+1)/2).  HBUF fits one page, so HP never carries.
.macro DECW n
.local row
row:
        .repeat (n + 1) / 2, h
        ldy #2 * h
        lda (SRC),y
        tax
        lda DECH,x
        .if 2 * h + 1 < n
        sta TMP
        ldy #2 * h + 1
        lda (SRC),y
        tax
        lda DECL,x
        ora TMP
        .endif
        ldy #h
        sta (HP),y
        .endrep
        clc
        lda SRC
        adc #n
        sta SRC
        bcc :+
        inc SRC+1
        clc
:       lda HP
        adc #(n + 1) / 2
        sta HP
        dec ROWSV
        bne row
        rts
.endmacro

dec_w1: DECW 1
dec_w2: DECW 2
dec_w3: DECW 3
dec_w4: DECW 4
dec_w5: DECW 5
dec_w6: DECW 6

; Odd dx: the row shifted right one game px is s[j] = HI1[b[j]] | LO1[b[j-1]]
; (j = 0..n, b[-1] = b[n] = 0); out[h] = DECH[s[2h]] | DECL[s[2h+1]].
.macro SHIFTED j, n
        .if j < n
        ldy #j
        lda (SRC),y
        tax
        lda HI1,x
        .if j > 0
        sta TMP2
        .endif
        .endif
        .if j > 0 && j - 1 < n
        ldy #j - 1
        lda (SRC),y
        tax
        lda LO1,x
        .if j < n
        ora TMP2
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
        sta TMP
        SHIFTED 2 * h + 1, n
        tax
        lda DECL,x
        ora TMP
        .endif
        ldy #h
        sta (HP),y
        .endrep
        clc
        lda SRC
        adc #n
        sta SRC
        bcc :+
        inc SRC+1
        clc
:       lda HP
        adc #(n + 2) / 2
        sta HP
        dec ROWSV
        beq :+
        jmp row
:       rts
.endmacro

dec_o1: DECWO 1
dec_o2: DECWO 2
dec_o3: DECWO 3
dec_o4: DECWO 4
dec_o5: DECWO 5
dec_o6: DECWO 6

; Blit ROWS rows of WB bytes from SRC (stride WB) into canvas row R0 at
; pixel offset A (signed; game px, or sprite px for an X-expanded row).
blit_rows:
        sta TMP
        and #3
        tax                     ; phase
        lda TMP
        cmp #$80
        ror
        cmp #$80
        ror
        sta K0                  ; floor(offset / 4)
        lda R0
        asl
        asl
        clc
        adc #<CROW
        sta DST
        lda #>CROW
        adc #0
        sta DST+1
        lda K0
        bpl :+
        dec DST+1
:       clc
        adc DST
        sta DST
        bcc :+
        inc DST+1
:       lda #3                  ; JE1 = min(wb, 3 - k0)
        sec
        sbc K0
        bmi @none
        cmp WB
        bcc :+
        lda WB
:       sta JE1
        lda K0                  ; JA = max(0, -k0) (phase 0) / max(0, -1-k0)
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
        sta TMP
        lda @jh,x
        pha
        lda TMP
        pha
        rts
@none:  rts
@jl:    .byte <(rows_p0-1), <(rows_p1-1), <(rows_p2-1), <(rows_p3-1)
@jh:    .byte >(rows_p0-1), >(rows_p1-1), >(rows_p2-1), >(rows_p3-1)

.macro NEXTROW loop
        dec ROWS
        beq :+++
        clc
        lda SRC
        adc WB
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
