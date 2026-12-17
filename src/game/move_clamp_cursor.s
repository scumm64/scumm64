; move_clamp_cursor.s — joystick cursor move + play-field clamp.
;
; Hand-written 6502, converted from cc65 C to reclaim MAIN space.  Replaces:
;
;   static void move_and_clamp_cursor(u8 joy)
;   {
;       if (!(joy & 0x01)) cursor_y -= 8;   // up
;       if (!(joy & 0x02)) cursor_y += 8;   // down
;       if (!(joy & 0x04)) cursor_x -= 8;   // left
;       if (!(joy & 0x08)) cursor_x += 8;   // right
;       if (cursor_x < 24)  cursor_x = 24;
;       if (cursor_x > 343) cursor_x = 343;
;       if (cursor_y < 50)  cursor_y = 50;   // RASTER_BITMAP_START
;       if (cursor_y > 249) cursor_y = 249;
;   }
;
; cursor_x / cursor_y are 16-bit `int` globals (lo at sym, hi at sym+1).  They
; live in MAIN DATA ($A000-$BFFF), which is plain RAM with the cart OFF (MAIN
; runs cart-off), so this leaf — which stays in MAIN — reads/writes them
; directly by symbol (no hardcoded address; the linker resolves CURSOR_X/_y).
;
; Why this is a clean win: the C version paid cc65's signed-16-bit comparison
; tax (a `bvc/eor #$80/bpl` V-correction trio) on EVERY clamp compare, plus the
; cc65 call-frame for the `joy` arg.  Both ranges are provably non-negative
; (cursor_x in [16,351], cursor_y in [42,257] across a ±8 step from an already-
; clamped value), so the clamps use plain UNSIGNED 16-bit compares
; (lda/cmp/lda/sbc — carry is the answer, no V-correction).  Behaviour is
; byte-for-byte identical to the C: same independent bit tests in the same
; order (so up+down or left+right pressed together net to the same result).
;
; cc65 ABI: a single u8 arg arrives in A.  Leaf (no calls) → free to clobber
; A/X/Y and cc65 scratch ZP (tmp1).  Returns void.

        .include "game_limits.inc"   ; GAME_CURSOR_HOTSPOT_X/Y
.export _cursor_tick
.if GAME_XNPC
.export _move_and_clamp_cursor   ; npc_extra.s
.endif

; LOWCODE, not CODE: cursor_tick is called from the raster IRQ and from the
; SID pump, and both can run with the cart mapped over $8000-$BFFF, where
; MAIN's own code and DATA read back as cart ROM.  Same reason snd_irq.s
; lives here.
.segment "LOWCODE"

; State in fixed low RAM (rom/romcall.h) for the same reason.  NO cc65 ZP:
; this runs inside an interrupt, and tmp1 belongs to whatever the main loop
; was in the middle of.
CURSOR_X       = $1BE4          ; int, lo/hi
CURSOR_Y       = $1BE6          ; int, lo/hi
CUR_FRAME_LAST = $1BEC          ; CIA1 TB low byte at the last step
CUR_JOY        = $1BED          ; joystick byte for this step (was ZP tmp1)

CIA1_PRA       = $DC00
CIA1_TB_LO     = $DC06          ; free-running 50 Hz tick clock, counts DOWN
                                ; (armed by snd_irq_install; snd_rom.s uses
                                ; the same byte as its ground-truth clock)
VIC_SPR_ENABLE = $D015
VIC_SPR0_X     = $D000
VIC_SPR0_Y     = $D001
VIC_SPR_XMSB   = $D010
HOTSPOT_X      = GAME_CURSOR_HOTSPOT_X  ; game_limits.inc (game.json "cursor")
HOTSPOT_Y      = GAME_CURSOR_HOTSPOT_Y

; ---- cursor_tick — step the cursor at most once per PAL frame -------------
; Called from snd_irq_body (twice a frame) AND from _snd_main_pump, which the
; VM's fetch loop calls every SND_PUMP_PERIOD opcodes.  The second caller is
; the point: the VM tick holds SEI for longer than a frame, so an IRQ-only
; cursor would freeze for the whole tick — which is exactly the per-pass
; crawl this replaces, just with extra steps.  The frame gate below makes the
; two callers idempotent: whoever gets there first in a given frame steps,
; the rest no-op.
;
; Both callers run with I=1, so the $D010 read-modify-write here is atomic
; against itself.  The MAIN-side writer (_set_sprite_pos, obj_class.s) takes
; php/sei for the same reason.
_cursor_tick:
        lda     CUR_FRAME_LAST
        sec
        sbc     CIA1_TB_LO      ; elapsed frames since the last step
        beq     @tick_done      ; same frame -> nothing to do
        lda     CIA1_TB_LO
        sta     CUR_FRAME_LAST
        ; Only move a cursor that is actually on screen.  This reproduces the
        ; old behaviour for free: handle_input used to return before stepping
        ; during a plain cutscene, and the cursor sprite is disabled exactly
        ; then, so the pointer still holds still through cutscenes instead of
        ; drifting wherever the stick was pushed.
        lda     VIC_SPR_ENABLE
        and     #$01
        beq     @tick_done
.if GAME_XNPC
        lda     VM_XN_ACTOR+1   ; sprite 0 draws an NPC (npc_extra.s)
        bne     @tick_done
.endif
        lda     CIA1_PRA        ; sample the stick HERE, not once per pass
        ; fall through with A = joy
        jmp     _move_and_clamp_cursor
@tick_done:
        rts

; Movement folds each axis' two direction bits into one signed ±8 delta via a
; 4-entry table, then a single 16-bit add — half the add/sub code of testing
; each bit separately, and byte-identical (up+down or left+right pressed
; together net to delta 0, exactly as the two independent C tests did).
; Table index = the axis' 2 bits (joystick: bit CLEAR = pressed):
;   %11 neither -> 0   %10 lo-bit pressed -> -8   %01 hi-bit pressed -> +8
;   %00 both    -> 0
; cursor_y uses bits 0(up)/1(down); cursor_x uses bits 2(left)/3(right) — same
; encoding, so both axes share one (dlo,dhi) sign-extended delta table.
; +-2 per FRAME (50 Hz) = 100 px/s, against 8 px per PASS = ~32 px/s at the
; rates SCUMM64 reaches.  Three times faster AND smooth; the old 8 px step was
; sized for a 4 fps sampler and is far too coarse at frame rate.
dlo:    .byte   $00, $02, $FE, $00      ; +0, +2, -2, +0  (low byte)
dhi:    .byte   $00, $00, $FF, $00      ; sign extension   (high byte)

_move_and_clamp_cursor:
        sta     CUR_JOY         ; joy for this step

        ; --- cursor_y += delta(bits 1:0) ---
        lda     CUR_JOY
        and     #$03
        tax
        lda     CURSOR_Y
        clc
        adc     dlo,x
        sta     CURSOR_Y
        lda     CURSOR_Y+1
        adc     dhi,x
        sta     CURSOR_Y+1

        ; --- cursor_x += delta(bits 3:2) ---
        lda     CUR_JOY
        lsr
        lsr
        and     #$03
        tax
        lda     CURSOR_X
        clc
        adc     dlo,x
        sta     CURSOR_X
        lda     CURSOR_X+1
        adc     dhi,x
        sta     CURSOR_X+1

        ; --- clamp cursor_x to [24, 343] (unsigned 16-bit) ---
        ; if (cursor_x < 24) cursor_x = 24
        lda     CURSOR_X
        cmp     #<24
        lda     CURSOR_X+1
        sbc     #>24
        bcs     @x_ge_24        ; C=1 => cursor_x >= 24
        lda     #<24
        sta     CURSOR_X
        lda     #>24
        sta     CURSOR_X+1
        jmp     @x_done
@x_ge_24:
        ; if (cursor_x > 343) cursor_x = 343   <=>   cursor_x >= 344
        lda     CURSOR_X
        cmp     #<344
        lda     CURSOR_X+1
        sbc     #>344
        bcc     @x_done         ; C=0 => cursor_x < 344 (<=343, ok)
        lda     #<343
        sta     CURSOR_X
        lda     #>343
        sta     CURSOR_X+1
@x_done:

        ; --- clamp cursor_y to [50, 249] (unsigned 16-bit) ---
        ; if (cursor_y < 50) cursor_y = 50
        lda     CURSOR_Y
        cmp     #<50
        lda     CURSOR_Y+1
        sbc     #>50
        bcs     @y_ge_50        ; C=1 => cursor_y >= 50
        lda     #<50
        sta     CURSOR_Y
        lda     #>50
        sta     CURSOR_Y+1
        jmp     @y_done
@y_ge_50:
        ; if (cursor_y > 249) cursor_y = 249   <=>   cursor_y >= 250
        lda     CURSOR_Y
        cmp     #<250
        lda     CURSOR_Y+1
        sbc     #>250
        bcc     @y_done         ; C=0 => cursor_y < 250 (<=249, ok)
        lda     #<249
        sta     CURSOR_Y
        lda     #>249
        sta     CURSOR_Y+1
@y_done:
        ; ---- write sprite 0 from the new position --------------------------
        ; The per-pass `set_sprite_pos(0, cursor_x - HOTSPOT, ...)` calls are
        ; gone: at 50 Hz this is the only writer of sprite 0's position, and
        ; leaving them in would have raced this one over $D010.
        sec
        lda     CURSOR_X
        sbc     #HOTSPOT_X
        sta     VIC_SPR0_X
        lda     CURSOR_X+1
        sbc     #0              ; A = sprite x high byte; Z set if 0
        beq     @spr_lo
        lda     VIC_SPR_XMSB    ; x > 255 -> set sprite 0's MSB
        ora     #$01
        bne     @spr_wr         ; always (bit 0 just set)
@spr_lo:
        lda     VIC_SPR_XMSB
        and     #$FE
@spr_wr:
        sta     VIC_SPR_XMSB
        sec
        lda     CURSOR_Y
        sbc     #HOTSPOT_Y      ; y stays 8-bit (clamped to [50,249])
        sta     VIC_SPR0_Y
        rts
