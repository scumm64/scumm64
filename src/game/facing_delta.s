; facing_delta.s — actor facing direction from a coordinate delta.
;
; Hand-written 6502, converted from cc65 C to reclaim MAIN space.  Replaces:
;
;   static u8 facing_from_delta(int dx, int dy)
;   {
;       int adx, ady;
;       if (!dx && !dy) return 0xFF;
;       adx = dx < 0 ? -dx : dx;
;       ady = dy < 0 ? -dy : dy;
;       if (adx >= ady) return (dx > 0) ? 0 : 1;
;       return (dy > 0) ? 2 : 3;
;   }
;
; Direction codes returned are byte-identical to the C:
;   0 = dx>0 (east)   1 = dx<=0 (west)   2 = dy>0 (south)   3 = dy<=0 (north)
;   0xFF when dx==0 && dy==0.
;
; cc65 ABI: f(int dx, int dy) — the LAST arg (dy) arrives in A(lo)/X(hi); the
; first arg (dx) is on the cc65 C-stack, retrieved with popax.  u8 return in A
; (X=0).  popax touches only A/X/Y/sp — never ptr1/ptr2/tmp1/tmp2 — so staging
; dy in ptr2 before the call is safe.  Leaf otherwise → free to clobber scratch.
;
; Byte-faithfulness vs the C:
;   - Same branch structure and the same 0xFF / 0..3 outputs.
;   - |dx|,|dy| via 16-bit two's-complement negate.
;   - adx>=ady is an UNSIGNED 16-bit compare (lda/cmp/lda/sbc, carry is the
;     answer): magnitudes are non-negative, so unsigned matches the C's signed
;     compare of two non-negative ints — no V-correction needed.
;   - "dx>0" / "dy>0" are sign-bit tests, valid because each is only reached
;     when the value is provably non-zero: dx==dy==0 already returned $FF, and
;     the dy branch implies ady>adx>=0, hence dy!=0.

; BOX DIRECTION FLAGS (ScummVM Actor::remapDirection): the answer
; above is then remapped by the walker's current box.  build_room.py packs
; SCUMM's `flags & 7` into bits 2-4 of the box's runtime flags byte (bit 5 =
; flip): 1 = face E/W by the x movement, 2 = face N/S by the y movement, 3 W,
; 4 E, 5 N, 6 S, 0 = free.  Room 18 (the crack) locks every box to N/S, so
; its top-down figure walks with the 6/7-cel N/S cycles instead of the
; single-cel E/W ones; the village, hell-hall and church stairs lock theirs.
; Under code 1 (2) a frame with no x (y) movement answers $FF = keep the last
; facing, standing in for ScummVM's per-leg deltaXFactor sign.
;
; The box is WS_CURRENT_BOX, the walker working set's box: every caller runs
; right after rom_walk_update(slot) for the SAME walker, and the walker swaps
; a slot in lazily and leaves it loaded, so that byte is this walker's.  A
; caller that is not in that position must not rely on the remap.  NO_BOX
; (no walkdata, parked) leaves the delta answer alone.

.export _facing_from_delta
.import popax, box_flags_raw
.importzp ptr1, ptr2, tmp1, tmp2, tmp3, tmp4

WS_CURRENT_BOX = $CF7D          ; gfx/walkbox_asm.s
NO_BOX         = $FF

.segment "CODE"

_facing_from_delta:
        sta     ptr2            ; ptr2 = dy (lo)
        stx     ptr2+1          ;        dy (hi)
        jsr     popax           ; A/X = dx
        sta     ptr1            ; ptr1 = dx (lo)
        stx     ptr1+1          ;        dx (hi)

        ; if (dx==0 && dy==0) return 0xFF
        lda     ptr1
        ora     ptr1+1
        ora     ptr2
        ora     ptr2+1
        bne     @nz
        lda     #$FF
        ldx     #0
        rts
@nz:
        ; Stash original signs (bit7 of hi byte) before taking magnitudes.
        lda     ptr1+1
        sta     tmp1            ; tmp1<7> = dx sign
        lda     ptr2+1
        sta     tmp2            ; tmp2<7> = dy sign

        ; adx = |dx|
        bit     tmp1
        bpl     @adx_ok
        sec
        lda     #0
        sbc     ptr1
        sta     ptr1
        lda     #0
        sbc     ptr1+1
        sta     ptr1+1
@adx_ok:
        ; ady = |dy|
        bit     tmp2
        bpl     @ady_ok
        sec
        lda     #0
        sbc     ptr2
        sta     ptr2
        lda     #0
        sbc     ptr2+1
        sta     ptr2+1
@ady_ok:
        ; if (adx >= ady): unsigned 16-bit compare, C=1 => adx>=ady
        lda     ptr1
        cmp     ptr2
        lda     ptr1+1
        sbc     ptr2+1
        bcc     @dy_branch      ; adx < ady

        ; adx >= ady → (dx>0)?0:1   (dx!=0 here)
        bit     tmp1
        bmi     @west           ; dx negative
        lda     #0              ; east
        beq     @remap
@west:
        lda     #1
        bne     @remap

@dy_branch:
        ; (dy>0)?2:3   (dy!=0 here)
        bit     tmp2
        bmi     @north          ; dy negative
        lda     #2              ; south
        bne     @remap
@north:
        lda     #3

        ; ---- box direction remap (see header).  A = delta facing. ----
@remap:
        sta     tmp3            ; tmp3 = delta facing
        ; tmp4: bit0 dx==0, bit1 dy==0, bit2 dx<0, bit3 dy<0 (ptr1/ptr2 hold
        ; |dx|/|dy|, tmp1/tmp2 the signs; box_flags_raw clobbers ptr1/tmp1)
        lda     #0
        ldx     ptr1
        bne     :+
        ldx     ptr1+1
        bne     :+
        ora     #1
:       ldx     ptr2
        bne     :+
        ldx     ptr2+1
        bne     :+
        ora     #2
:       bit     tmp1
        bpl     :+
        ora     #4
:       bit     tmp2
        bpl     :+
        ora     #8
:       sta     tmp4
        lda     WS_CURRENT_BOX
        cmp     #NO_BOX
        beq     @keep
        jsr     box_flags_raw   ; A = flags byte
        tax
        lsr     a
        lsr     a
        and     #7              ; direction code
        beq     @keep
        cmp     #3
        bcs     @fixed
        cmp     #2
        beq     @code2
        ; code 1: E/W by the x movement
        lda     tmp4
        and     #1
        bne     @no_move        ; no x movement: keep the last facing
        lda     tmp4
        lsr     a
        lsr     a
        and     #1              ; dx<0 -> 1 (west), else 0 (east)
        bpl     @flip           ; (always)
@code2: ; N/S by the y movement
        lda     tmp4
        and     #2
        bne     @no_move
        lda     tmp4
        lsr     a
        lsr     a
        lsr     a
        and     #1              ; dy<0 -> 1
        ora     #2              ; 2 south / 3 north
@flip:  pha                     ; bit 5 of the flags byte (X): invert the test
        txa
        and     #$20
        beq     @nf
        pla
        eor     #1
        jmp     @done
@nf:    pla
        jmp     @done
@fixed: ; 3 W, 4 E, 5 N, 6 S
        sec
        sbc     #3
        tax
        lda     @fixed_tab,x
        jmp     @done
@no_move:
        lda     #$FF
        ldx     #0
        rts
@keep:  lda     tmp3
@done:  ldx     #0
        rts
@fixed_tab: .byte 1, 0, 3, 2

; ---------------------------------------------------------------------------
; void ego_walk_step(void) — the ego's walk step (asm to keep the
; reorder MAIN-neutral).  Replaces the C block that opened update_actor:
;
;   if (walking) {
;       int prev_ax = actor_x, prev_ay = actor_y;
;       walking = rom_walk_update(0, &actor_x, &actor_y);
;       f = facing_from_delta(actor_x - prev_ax, actor_y - prev_ay);
;       if (f != 0xFF) ego_facing = f;
;   }
;
; The main loop runs it BEFORE the camera block (ScummVM's walkActors ->
; moveCamera -> draw order), so the actors can be placed right after the
; coarse shift instead of trailing it.  The previous position rides the
; hardware stack across the ROM call; facing_from_delta runs right after
; rom_walk_update for the same walker, as its box remap requires.
.export _ego_walk_step
.import _walking, _actor_x, _actor_y, _ego_facing, _rom_walk_update
.import pusha, pushax

_ego_walk_step:
        lda     _walking
        beq     @ret
        lda     _actor_y+1
        pha
        lda     _actor_y
        pha
        lda     _actor_x+1
        pha
        lda     _actor_x
        pha
        lda     #0
        jsr     pusha                   ; slot 0
        lda     #<_actor_x
        ldx     #>_actor_x
        jsr     pushax
        lda     #<_actor_y
        ldx     #>_actor_y
        jsr     _rom_walk_update
        sta     _walking
        pla                             ; dx = actor_x - prev_ax
        sta     tmp1
        pla
        sta     tmp2
        sec
        lda     _actor_x
        sbc     tmp1
        tay
        lda     _actor_x+1
        sbc     tmp2
        tax
        tya
        jsr     pushax                  ; dx (first arg)
        pla                             ; dy = actor_y - prev_ay
        sta     tmp1
        pla
        sta     tmp2
        sec
        lda     _actor_y
        sbc     tmp1
        tay
        lda     _actor_y+1
        sbc     tmp2
        tax
        tya
        jsr     _facing_from_delta      ; A/X = dy (last arg)
        tay                             ; $FF = no movement: keep the facing
        bmi     @ret
        sta     _ego_facing
@ret:   rts
