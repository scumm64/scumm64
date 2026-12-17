; npc_dy.s — the two NPC sprite slots' DRAW y: npc_y - elevation.
;
; ScummVM draws an actor at (_pos.y - _elevation) and leaves _pos alone
; (actor.cpp drawActorCostume), and it hit-tests and masks the DRAWN figure.
; SCUMM64 mirrors that with one computed value per slot, refreshed at the top of
; every update_npcs pass, which is the sole caller of apply_npc_masks:
;
;   update_npcs (npc_sprites)   sprite y            npc_dy[slot]
;   apply_npc_masks (npc_masks) walk-behind mask y  npc_dy[slot]
;   actor hit test (obj_class)  click box y         npc_dy[slot]
;
; Everything LOGICAL keeps the real npc_y: walking, getActorY, getDist, the
; walk-to point of a clicked actor.  Room 41's seagull flies by Elevation()
; alone while its y stays on the dock, which is why it used to skim along it.
;
; Layout mirrors the NPC position block at $0C00 (x lo/hi, y lo/hi per slot,
; stride 4) so the stride-4 consumers (obj_class.s hitbox, X = 0 or 4) can
; index it exactly like $0C02,x.  Bytes 2-3 are padding.
;
; MAIN-only: ACTOR_ELEV_* and this BSS live under the KERNAL ($01=$35 reads).

.include "game_limits.inc"

.export _npc_dy_update, _npc_dy

NPC_SLOT0_ACTOR = $02D8
NPC_SLOT1_ACTOR = $02D9
NPC1_Y          = $0C02         ; slot 0 y; slot 1 y at +4
NPC1_X          = $0C00
NPC1_WALKING    = $0C10         ; slot 1 at +1
ACTOR_ELEV_LO   = $FF80         ; [16] — rom/romcall.h
ACTOR_ELEV_HI   = $FF90
ACTOR_COSTUME   = $FFC3         ; [16] per-actor costume id, rom/romcall.h

.segment "BSS"
.if GAME_XNPC
; Display slots (see npc_extra.s): 0/1 = the NPC slots, 2/3 = the
; painted extra NPCs.  Stride 4: draw y at +0, x at +2 (an NPC slot's +2 is
; nobody else's: the block was padding there).
_npc_dy:        .res 16
dsp_x           = _npc_dy + 2
dsp_act:        .res 4          ; its actor, 0 = none
dsp_walk:       .res 4          ; 1 = walking (never slots 2/3)
.export dsp_x, dsp_act, dsp_walk
.import xn_dy                   ; npc_extra.s
.export npc_dy_drop
.else
_npc_dy:        .res 6          ; [0..1] slot 0, [4..5] slot 1
.endif

.segment "CODE"
; void npc_dy_update(void)
_npc_dy_update:
.if GAME_XNPC
        ldx     #1
@act:   lda     NPC_SLOT0_ACTOR,x
        sta     dsp_act,x
        lda     NPC1_WALKING,x
        sta     dsp_walk,x
        dex
        bpl     @act
        ldx     #4
@pos:   lda     NPC1_X,x
        sta     dsp_x,x
        lda     NPC1_X+1,x
        sta     dsp_x+1,x
        dex
        dex
        dex
        dex
        bpl     @pos
        ldx     #2                      ; the painted extra NPCs (npc_extra.s)
        jsr     xn_dy
        ldx     #3
        jsr     xn_dy
.endif
        ldx     #0
        lda     NPC_SLOT0_ACTOR
        jsr     @one
        ldx     #4
        lda     NPC_SLOT1_ACTOR
@one:   and     #$0F            ; table has 16 entries (actor ids are < 16)
        tay
        lda     NPC1_Y,x
        sec
        sbc     ACTOR_ELEV_LO,y
        sta     _npc_dy,x
        lda     NPC1_Y+1,x
        sbc     ACTOR_ELEV_HI,y
        sta     _npc_dy+1,x
npc_dy_drop:                            ; X = display slot * 4, Y = actor
.if GAME_ANCHOR_DROP
        jmp     anchor_drop             ; HICODE below, to save MAIN (Loom)
.else
        rts
.endif

.if GAME_ANCHOR_DROP
; A costume baked with its origin raised inside the cell (actor_config
; cell_anchor_drop; the engine-compensated ones, cell_anchor_drop_engine, are
; the GAME_ANCHOR_DROP entries of the table below) is drawn that many rows
; lower.  Y (the actor) is free after the costume read.  HICODE: reached only
; from the main loop (npc_dy_update, npc_extra.s), never from ROM-side code or
; an IRQ, per the c64_4000.cfg HICODE rules.
.segment "HICODE"
anchor_drop:
        lda     ACTOR_COSTUME,y
        ldy     #GAME_ANCHOR_DROP-1
@scan:  cmp     anchor_cos,y
        beq     @hit
        dey
        bpl     @scan
        rts
@hit:   lda     _npc_dy,x
        clc
        adc     anchor_rows,y
        sta     _npc_dy,x
        bcc     @done
        inc     _npc_dy+1,x
@done:  rts
anchor_cos:     .byte GAME_ANCHOR_COSTUMES      ; game_limits.inc
anchor_rows:    .byte GAME_ANCHOR_ROWS
.endif
