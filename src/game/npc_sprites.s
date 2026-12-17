; npc_sprites.s — update_npcs (and npc_shown_planted).
;
; void update_npcs(void) — once per pass, after the walk step: the NPC box /
; foot-y caches, then each NPC slot's sprite pair placed and shown, or
; hidden, then the slots' masks.  Slot s owns sprites 3+2s (upper body) and
; 4+2s (lower, 21 px below), pointers 35+2s / 36+2s, enable bits $18 / $60
; (tall_sprites games: one sprite up, tall.inc).
; A slot shows only when it has an actor, the actor stands on screen
; (x >= 0), its planted figure is not the one drawn, (LC builds) the limb
; compositor does not hold those sprites, and the sprite position is in the
; visible window.
;
; MAIN only (CODE): never ROM-side, never an IRQ.

.include "game_limits.inc"

.export _update_npcs

.import pushax, pusha
.import _npc_box_update, _npc_dy_update, _npc_dy
.import _game_to_sprite_x, _game_to_sprite_y, _set_sprite_pos
.import _actor_is_planted, _apply_npc_masks
.import _anim_planted_ok, _anim_state, _current_room
.if GAME_LIMB_COMP
.import _lc_npc_tick
.endif

NPC1_X          = $0C00         ; npc_x[s] at +4s (scene_click.h)
NPC_SLOT0_ACTOR = $02D8
NPC_SHOWN       = $0238         ; + s: the slot's enable bits this pass
LC_OWNED        = $0BC1         ; sprites the limb compositor holds
NPC_MASK_FORCE  = $0C16
ACTOR_COSTUME_BASE = $FFC3      ; romcall.h: per-actor costume, 16 B ($01=$35 here)
SPR_PTRS     = $07F8
NPC1_SPR_UP     = 35            ; (SPRITE_BASE + 192) / 64
ACTOR_HALF_W    = 6
ACTOR_FOOT_Y    = 41
ANIM_SLOTS      = 7
ANIM_PLANTED    = 1 + ANIM_SLOTS * 8    ; anim_state[]: per-actor planted shown
VIC_SPR_ENABLE  = $D015

.segment "CODE"                 ; variables: MAIN is RAM (copied whole at boot);
                                ; HIRAM (BSS) and HITAIL (DATA) are the full regions
slot:   .res 1, 0
.if GAME_TALL
.include "tall.inc"
.import tall_foot
shape:  .res 1, 0
SPR_NPC = 4                     ; slot 0's head (the ego has sprites 1-3)
EGO_KEEP = $0F                  ; $D015 bits that are not the slots'
.else
SPR_NPC = 3
EGO_KEEP = $07
.endif
sx:     .res 2, 0
sy:     .res 2, 0
.if GAME_XNPC
.import xn_assign, xn_bad, xn_live, dsp_x, dsp_act
.import xn_flush, xn_ptr, xn_x, xn_xhi, xn_y, xn_col
.export dsp_blk, dsp_spr, dsp_col
.if GAME_SPR_PAIRS
.error "limits.extra_npc_sprites: place_slot gives both halves dsp_col each pass (npc_masks.s ink_lower only on repaint)"
.endif
off:    .res 1, 0
last:   .res 1, 0
dsp_blk: .byte 35, 37, 33, 45   ; upper cell's block; the lower's is the next
dsp_spr: .byte 3, 5, 1, 1       ; upper half's sprite, the lower's is the next
dsp_col: .byte 2, 6, 2, 2       ; the costume's per-sprite colour
dsp_shown: .res 4, 0            ; enable bits this pass
pair_mask: .byte $03, $06, $0C, $18, $30, $60, $C0      ; by upper sprite
.endif

.segment "CODE"

_update_npcs:
.if GAME_XNPC
        jsr xn_assign
.endif
        jsr _npc_box_update
        jsr _npc_dy_update
.if GAME_LIMB_COMP
        jsr _lc_npc_tick
.endif
.if GAME_XNPC
        jsr xn_pairs            ; dsp_spr: which sprite pair each slot takes
.endif
        ldx #0
@lp:    stx slot
        jsr place_slot
        ldx slot
        inx
.if GAME_XNPC
        cpx #4
.else
        cpx #2
.endif
        bcc @lp
.if GAME_LIMB_COMP
        lda LC_OWNED            ; keep the compositor's sprites
        ora #$07
        and VIC_SPR_ENABLE
.elseif GAME_XNPC
        lda #$07
        ldy xn_live
        beq :+
        lda #$01                ; the ego's pair is the slots' too
        ldy VM_XN_ACTOR+1
        beq :+
        lda #0                  ; and the pointer's sprite
:       and VIC_SPR_ENABLE
        ora dsp_shown+3
        ora dsp_shown+2
        ora dsp_shown
        ora dsp_shown+1
.else
        lda VIC_SPR_ENABLE
        and #EGO_KEEP
.endif
.if GAME_XNPC = 0
        ora NPC_SHOWN
        ora NPC_SHOWN+1
        sta VIC_SPR_ENABLE
.else
        jsr xn_flush            ; the sprites and $D015, in one go
.endif
        lda NPC_MASK_FORCE
        jsr _apply_npc_masks
        lda #0
        sta NPC_MASK_FORCE
        rts

ps_rts: rts

.if GAME_XNPC
; X = display slot (npc_dy.s dsp_*): its pair dsp_spr, dsp_spr+1 placed and
; shown, or its dsp_shown bits 0.
place_slot:
        lda #0
        sta dsp_shown,x
        lda dsp_act,x
        beq ps_rts
        cpx #2
        bcc :+
        ldy xn_bad-2,x
        bne ps_rts
:       jsr shown_planted
        bne ps_rts
        lda slot
        asl a
        asl a
        sta off
        tay
        lda dsp_x+1,y
        bmi ps_rts
        tax                     ; sx = game_to_sprite_x(x - ACTOR_HALF_W)
        lda dsp_x,y
        sec
        sbc #ACTOR_HALF_W
        bcs :+
        dex
:       jsr _game_to_sprite_x
        sta sx
        stx sx+1
        ldy off
        lda _npc_dy,y
        ldx _npc_dy+1,y
        jsr _game_to_sprite_y
        sec
        sbc #ACTOR_FOOT_Y
        sta sy
        txa
        sbc #0
        sta sy+1
        lda sx+1                ; 0 <= sx < 344
        bmi ps_rts2
        beq :+
        cmp #>344
        bne ps_rts2
        lda sx
        cmp #<344
        bcs ps_rts2
:       lda sy+1                ; (u16)sy <= 234
        bne ps_rts2
        lda sy
        cmp #235
        bcs ps_rts2
        ldx slot
        ldy dsp_spr,x
        lda dsp_blk,x
        jsr place_sprite        ; upper
        lda sy
        clc
        adc #21
        sta sy
        bcc :+
        inc sy+1
:       ldx slot
        ldy dsp_spr,x
        iny
        lda dsp_blk,x
        clc
        adc #1
        jsr place_sprite        ; lower
        ldx slot
        ldy dsp_spr,x
        lda dsp_col,x           ; the pair's colours: it may have been another
        sta xn_col,y            ;   slot's last pass
        sta xn_col+1,y
        lda pair_mask,y
        sta dsp_shown,x
ps_rts2:
        rts

; A = block, Y = sprite, at sx, sy: staged for xn_flush (npc_extra.s).
place_sprite:
        sta xn_ptr,y
        lda sx
        sta xn_x,y
        lda sx+1
        sta xn_xhi,y
        lda sy
        sta xn_y,y
        rts

; The slots' sprite pairs (dsp_spr).  Nobody painted: slot 0 = 3/4, slot 1 =
; 5/6, as ever.  Else the slots share 1/2, 3/4 and 5/6, or with a second one
; painted 0/1 .. 6/7, by depth: the one lowest on screen takes the front pair
; (SCUMM draws actors by y; a tie: the lower slot).  Every ordered pair i < j
; moves one of the two back.
xn_pairs:
        lda #3
        sta dsp_spr
        lda #5
        sta dsp_spr+1
        lda xn_live
        beq @r
        lda #1
        ldx #2
        ldy VM_XN_ACTOR+1
        beq :+
        lda #0
        inx
:       stx last
        ldy #3
:       sta dsp_spr,y
        dey
        bpl :-
        ldx #0
@i:     txa
        tay
        iny
@j:     jsr @behind
        cpy last
        iny
        bcc @j
        inx
        cpx last
        bcc @i
@r:     rts
@behind:                        ; X < Y: the one behind moves back a pair
        lda dy_off,x
        stx sx
        tax
        lda _npc_dy,x
        sta sy
        ldx dy_off,y
        lda sy
        cmp _npc_dy,x           ; C=1: slot X is in front (or level)
        ldx sx
        bcs @y
        inc dsp_spr,x
        inc dsp_spr,x
        rts
@y:     lda dsp_spr,y
        adc #1                  ; + carry = 2
        sta dsp_spr,y
        rts
dy_off: .byte 0, 4, 8, 12
.else
; X = slot.
place_slot:
        lda #0
        sta NPC_SHOWN,x
        lda NPC_SLOT0_ACTOR,x
        beq ps_rts
        txa
        asl a
        asl a
        tay                     ; Y = 4s
        lda NPC1_X+1,y
        bmi ps_rts                  ; off screen (x < 0)
        lda NPC_SLOT0_ACTOR,x
        jsr shown_planted
        bne ps_rts
        ldx slot
.if GAME_LIMB_COMP
        lda LC_OWNED
        and slot_mask,x
        bne ps_rts
.endif
        txa                     ; sx = game_to_sprite_x(npc_x - ACTOR_HALF_W)
        asl a
        asl a
        tay
        lda NPC1_X,y
        sec
        sbc #ACTOR_HALF_W
        pha
        lda NPC1_X+1,y
        sbc #0
        tax
        pla
        jsr _game_to_sprite_x
        sta sx
        stx sx+1
        lda slot                ; sy = game_to_sprite_y(npc_dy[2s]) - ACTOR_FOOT_Y
        asl a
        asl a
        tay
        lda _npc_dy,y
        ldx _npc_dy+1,y
        jsr _game_to_sprite_y
.if GAME_TALL
        jsr slot_shape
        sec
        sbc tall_foot,y
.else
        sec
        sbc #ACTOR_FOOT_Y
.endif
        sta sy
        txa
        sbc #0
        sta sy+1
        lda sx+1                ; 0 <= sx < 344
        bmi ps_rts
        beq :+
        cmp #>344
        bne ps_rts
        lda sx
        cmp #<344
        bcs ps_rts
:       lda sy+1                ; (u16)sy <= 234
        bne ps_rts
        lda sy
        cmp #235
        bcs ps_rts
        lda slot                ; upper: sprite 3+2s at (sx, sy)
        asl a
        adc #SPR_NPC
        jsr place_sprite
        lda sy                  ; lower: sprite 4+2s, 21 px down
        clc
        adc #21
        sta sy
        bcc :+
        inc sy+1
:
.if GAME_TALL
        ldx slot                ; a tall figure's body: every row twice
        lda VIC_SPR_YEXP
        ora yexp_bit,x
        ldy shape
        bne :+
        eor yexp_bit,x
:       sta VIC_SPR_YEXP
.endif
        lda slot
        asl a
        adc #SPR_NPC+1
        jsr place_sprite
        ; A new occupant (a freed slot re-bound, e.g. room 58's firefly after
        ; the storekeeper walks out), or the same one in another costume
        ; (SC_064 dresses the storekeeper in the CO_003 map figure on room 85
        ; and back in CO_028 in the forest): the sprite cells still hold the
        ; last frame until apply_npc_masks, which runs after $D015 is written
        ; below, copies the new one.  Keep the pair off this pass and force
        ; that copy; it shows from the next pass.
        ldx slot
        lda NPC_SLOT0_ACTOR,x
        tay
        lda ACTOR_COSTUME_BASE,y
        cmp shown_cost,x
        bne @new
        tya
        cmp shown_actor,x
        beq :+
@new:   tya
        sta shown_actor,x
        lda ACTOR_COSTUME_BASE,y
        sta shown_cost,x
        lda #1
        sta NPC_MASK_FORCE
        rts
:       lda slot_mask,x
        sta NPC_SHOWN,x
        rts

shown_actor: .byte 0, 0         ; the actor each slot last showed (MAIN is RAM)
shown_cost:  .byte 0, 0         ; and the costume it wore then

; A = sprite: set_sprite_pos(A, sx, sy), pointer = 32 + sprite.
place_sprite:
        pha
        jsr pusha
        lda sx
        ldx sx+1
        jsr pushax
        lda sy
        ldx sy+1
        jsr _set_sprite_pos
        pla
        tax
        clc
        adc #NPC1_SPR_UP - SPR_NPC
        sta SPR_PTRS,x
        rts
.assert NPC1_SPR_UP - 3 = 32, error, "npc_sprites.s: sprite n -> pointer 32+n"

slot_mask:
.if GAME_TALL
        .byte $30, $C0
yexp_bit:
        .byte $20, $80
; Y, shape = the shape of the frame the slot shows.  Keeps A, X.
slot_shape:
        ldy slot
        cpy #1
        ldy NPC0_SHAPE
        bcc :+
        ldy NPC1_SHAPE
:       sty shape
        rts
.else
        .byte $18, $60
.endif

.endif

; A = actor: Z=0 when the actor's planted figure is the one shown.
shown_planted:
        tay
        lda _anim_planted_ok
        beq @ask
        lda _anim_state
        cmp _current_room
        bne @ask
        cpy #16
        bcs @no
        lda _anim_state + ANIM_PLANTED,y
        rts
@no:    lda #0
        rts
@ask:   tya
        jsr _actor_is_planted   ; C: 0/1 in A, flags not set
        cmp #0
        rts
