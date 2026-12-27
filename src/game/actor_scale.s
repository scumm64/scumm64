; =============================================================================
; actor_scale.s — perspective actor scale: which pre-baked SIZE an actor draws at
;
; SCUMM shrinks an actor as it walks upstage.  The size is room DATA, not script
; data: each walkbox carries a scale (a literal, or "use ramp slot N"), and the
; room's ramp slots are a linear scale-by-Y.  The build resolves both onto the
; engine's pre-baked tier ladder and emits the RS table (build_crt.py), so this
; routine is compares only — no divide, no per-frame arithmetic on the ramp.
;
; RS ($AC00, bank 8 ROMH):
;   'RS' | ver | n_rooms | per room:
;        room | n_boxes | n_ramps | ramp[n_ramps] | box_tier[n_boxes]
;   ramp = 3 Y breakpoints ASCENDING + dir (0 = scale grows with Y, 1 = falls)
;   box_tier = 0..3 fixed tier, or $80|slot = evaluate that ramp at the actor's Y
;
; A room with nothing scaled has NO row: the scan misses and everything renders
; at tier 0, which is byte-for-byte today's rendering.  No room, box or costume
; id is named here — the engine only knows "tier".
;
; Must be in LOWCODE: reads bank 8 ROMH at $AC00, and 16K cart mode shadows
; $8000-$BFFF.
; =============================================================================

.export _actor_scale_tier, rs_tier_mapped
.import _current_room
.import _scale_probe_box, _scale_probe_y

.segment "LOWCODE"

EASYFLASH_BANK = $DE00
EASYFLASH_CTRL = $DE02
RS_BASE        = $AC00          ; bank 8 ROMH
NO_BOX         = $FF

; ZP, in the BASIC-workspace scratch block ($22-$3F) that sprite_rom.s and
; others share one call at a time from the main loop.  Chosen so that the NPC
; pool path (sprite_rom.s npc_pool_body) can call rs_tier_mapped in the middle
; of its own work: room is its latched NPC_ROOM, box/y sit in NPC_OFF_LO/HI and
; the scratch in NPC_CNT/NPC_SPR, all free until its CP scan; the row pointer
; is DST_PTR, which the pool path never uses.
SRC       = $24                 ; 2-byte row pointer
AST_ROOM  = $27                 ; = sprite_rom NPC_ROOM
AST_CNT   = $29
AST_TMP   = $2A
AST_BOX   = $2C
AST_Y     = $2D

; -----------------------------------------------------------------------------
; actor_scale_tier() -> A = tier (0 = full size, 1..3 = progressively smaller)
;
; Inputs (set by the caller BEFORE the call, because this maps the cart over
; high RAM where cc65 globals live): _scale_probe_box = the actor's walkbox
; ($FF = none), _scale_probe_y = its Y.  cc65 __fastcall__, X = 0 on return.
; -----------------------------------------------------------------------------
_actor_scale_tier:
        lda _scale_probe_box    ; latch inputs BEFORE mapping (cc65 BSS/DATA can
        sta AST_BOX             ;   sit in the $E000 high-RAM image)
        lda _scale_probe_y
        sta AST_Y
        lda _current_room
        sta AST_ROOM

        php                     ; preserve caller's I flag
        sei
        lda $01
        pha
        lda #$37
        sta $01
        lda #8
        sta EASYFLASH_BANK
        lda #$07
        sta EASYFLASH_CTRL      ; bank 8, 16K mode -> RS at $AC00
        jsr rs_tier_mapped
        tax
        lda #$04
        sta EASYFLASH_CTRL
        pla
        sta $01
        plp                     ; restore caller's I flag
        txa
        ldx #0
        rts

; -----------------------------------------------------------------------------
; rs_tier_mapped — the RS walk, for a caller that already has bank 8 mapped in
; 16K mode.  In: AST_ROOM, AST_BOX ($FF = no box -> tier 0), AST_Y.
; Out: A = tier 0..3 (Z set for 0).  Clobbers X, Y, SRC, AST_CNT, AST_TMP.
; -----------------------------------------------------------------------------
rs_tier_mapped:
        lda AST_BOX
        cmp #NO_BOX
        beq @zero

        ; 'R','S' magic; absent = no scaled room at all.  Compare against RAW
        ; ASCII: ca65 runs character literals through the C64 mapping, so #'R'
        ; would assemble as PETSCII $D2 and never match the table's $52.
        lda RS_BASE
        cmp #$52                ; 'R'
        bne @zero
        lda RS_BASE+1
        cmp #$53                ; 'S'
        bne @zero
        lda RS_BASE+3           ; n_rooms
        sta AST_CNT
        lda #<(RS_BASE+4)
        sta SRC
        lda #>(RS_BASE+4)
        sta SRC+1

@room_loop:
        lda AST_CNT
        beq @zero               ; room not scaled -> tier 0
        dec AST_CNT
        ldy #0
        lda (SRC),y
        cmp AST_ROOM
        beq @found
        iny                     ; skip this row: 3 + n_ramps*4 + n_boxes
        lda (SRC),y             ; n_boxes
        sta AST_TMP
        iny
        lda (SRC),y             ; n_ramps
        asl a
        asl a                   ; *4 (3 breakpoints + dir)
        clc
        adc AST_TMP
        adc #3
        clc
        adc SRC
        sta SRC
        bcc @room_loop
        inc SRC+1
        jmp @room_loop

@zero:  lda #0
        rts

@found:
        ; box_tier[box] sits at 3 + n_ramps*4 + box.  n_ramps <= 3 and box < 48,
        ; so the index stays well inside one page — no 16-bit add needed.
        ldy #2
        lda (SRC),y             ; n_ramps
        asl a
        asl a
        clc
        adc #3
        clc
        adc AST_BOX
        tay
        lda (SRC),y             ; the box's scale byte
        bmi @ramp
        and #$03                ; fixed tier
        rts

@ramp:  and #$03                ; ramp slot -> its 4-byte record
        asl a
        asl a
        clc
        adc #3
        tay
        ldx #0                  ; X = how many breakpoints the actor's Y passed
        lda AST_Y
        cmp (SRC),y
        bcc :+
        inx
:       iny
        cmp (SRC),y
        bcc :+
        inx
:       iny
        cmp (SRC),y
        bcc :+
        inx
:       iny
        lda (SRC),y             ; direction
        bne @falls
        stx AST_TMP             ; scale grows with Y: tier = 3 - passed
        lda #3
        sec
        sbc AST_TMP
        rts
@falls: txa                     ; scale falls with Y: tier = passed
        rts

; -----------------------------------------------------------------------------
; u8 __fastcall__ box_zmask(u8 box) — the z-plane mask of walkbox `box` in the
; current room: the low two bits of its STATIC flags byte in the bundle
; walkdata (build_room.py WalkBox.to_bytes; BOX_FLAGS_OFF = 8, BOX_SIZE = 17).
; ScummVM getMaskFromBox.  0 = an actor in this box is never clipped.
; Walkdata pointer at $CF1A/$CF1B -> {count, boxes_lo, boxes_hi}.
; MAIN (LOWCODE), to spare HITAIL; its caller, game.c ego_setup_scale
; (HICODE), may call into MAIN.  Clobbers A, X, Y, ptr1, tmp1.
; -----------------------------------------------------------------------------
.importzp ptr1, tmp1
.export _box_zmask, box_flags_raw
.segment "LOWCODE"
_box_zmask:
        jsr     box_flags_raw
        and     #$03
        ldx     #0
        rts

; box_flags_raw: A = box -> A = that box's whole runtime flags byte (the
; build_room.py WalkBox.to_bytes repack: mask, walk-direction code, flip,
; locked).  Shared by box_zmask above and game/facing_delta.s.  Clobbers A, X,
; Y, ptr1, tmp1.
box_flags_raw:
        sta     tmp1            ; box
        lda     $CF1A
        sta     ptr1
        lda     $CF1B
        sta     ptr1+1
        ldy     #2
        lda     (ptr1),y        ; boxes_hi
        tax
        dey
        lda     (ptr1),y        ; boxes_lo
        sta     ptr1
        stx     ptr1+1
        ; ptr1 += box * 16  (box < 64, so the hi part is box >> 4)
        lda     tmp1
        lsr     a
        lsr     a
        lsr     a
        lsr     a
        clc
        adc     ptr1+1
        sta     ptr1+1
        lda     tmp1
        asl     a
        asl     a
        asl     a
        asl     a
        clc                     ; the last asl leaves box bit 4 in C
        adc     ptr1
        sta     ptr1
        bcc     :+
        inc     ptr1+1
:       lda     tmp1            ; + box * 1  -> box * 17, then + 8 via Y
        clc
        adc     #8
        tay                     ; box + 8 < 72: one indexed read covers it
        lda     (ptr1),y
        rts
