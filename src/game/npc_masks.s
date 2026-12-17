; npc_masks.s — z-plane masking + costume-frame blit for the two NPC sprite
; slots.  Hand-written 6502, converted from cc65 C to save MAIN space.
;
; The heavy per-pixel mask work already lives in ROM (rom_mask_sprite, actor
; bank 4); this function is orchestration: frame-cycle, costume select, the
; optional walk-behind mask, and the sprite-cell copy.  It duplicates the two
; slots exactly as the C (and drain_putact.s) do — the per-slot state lives in
; heterogeneous globals, so a shared subroutine would need per-slot branches
; anyway.
;
; cc65 ABI notes:
;   - void apply_npc_masks(u8 force)      → force in A.
;   - u8   load_npc_costume_frame(u8 slot) __fastcall__ → slot in A, spr in A.
;   - void load_pirate_sprites_to_temp(void).
;   - void rom_mask_sprite(int x, int y, u8* addr) → push x, push y (pushax),
;       addr in A/X.  It SEI/bank-switches into ROM and restores; it preserves
;       fixed RAM (TEMP_*, npc pos, scroll_x), so coordinates are recomputed per
;       call and nothing is kept in registers/ZP across a call.
;   - memcpy(dst,src,63) is inlined as a 63-byte down-counting copy (indices
;       62..0; src/dst never overlap so order is irrelevant).

.include "game_limits.inc"      ; GAME_LIMB_COMP
.export _apply_npc_masks, _npc_base_frame

.import _load_npc_costume_frame
.if GAME_SPR_PAIRS
.import ink_lower               ; game/sprite_rom.s: lower sprite ink
.endif
.import _load_pirate_sprites_to_temp
.import _rom_mask_sprite
.import _box_zmask
.import _mask_buf_valid         ; game.c: $C000 holds the z-mask
.import pushax
.importzp tmp1
.if GAME_XNPC
.importzp ptr1
.import dsp_x, dsp_act, dsp_walk, dsp_blk, dsp_spr, dsp_col
.import xn_box, xn_bad
.import _npc_facing
.segment "BSS"
pm_slot: .res 1
pm_off:  .res 1
pm_anim: .res 4                 ; 0 = stand, 1..6 = walk frame
.endif

; C globals (linker-resolved; never hardcode)
.import _npc_costume_frame, _npc_costume_id
ACTOR_COSTUME_BASE = $FFC3      ; romcall.h: per-actor costume, 16 B (read with $01=$35)
.import _npc0_anim_frame, _npc0_facing
.import _npc2_anim_frame, _npc2_facing
; Curated sprite-chore frame override: npc_chore_tick (sprite_rom.s) sets
; _npcN_chore_active/_frame each pass; when active (and the slot is not walking)
; the pool frame index is the chore frame, not the walk-cycle frame.
.import _npc0_chore_active, _npc0_chore_frame
.import _npc2_chore_active, _npc2_chore_frame
; Per-slot DRAW y (npc_y - elevation), refreshed by update_npcs before it calls
; us (game/npc_dy.s).  The walk-behind mask works on where the figure is
; DRAWN, so it reads this, not npc_y.
.import _npc_dy

; --- Fixed addresses (match romcall.h / scene_click.h) ---
MASK_ACTIVE     = $CF0C
SCROLL_X        = $CFEA         ; u16 (lo/hi)
NPC_SLOT0_ACTOR = $02D8
NPC_SLOT1_ACTOR = $02D9
NPC1_X          = $0C00         ; int (lo/hi); npc1_y at +2
NPC2_X          = $0C04
NPC1_WALKING    = $0C10
NPC2_WALKING    = $0C11
TEMP_UPPER      = $0340
TEMP_LOWER      = $0380
SPRITE_BASE     = $0800
; Anchor constants — MUST stay in sync with ego_sprite.s, npc_sprites.s,
; vm_queries.s, fs_hover.s and tools/graphics/render_costume.py (CELL_ANCHOR_X/Y): the costume
; origin (feet) renders at cell centre column, bottom row; the cell is pinned
; with its left edge at npc_x - ACTOR_HALF_W and bottom row on npc_y.
ACTOR_FOOT_Y    = 41
ACTOR_HALF_W    = 6
NPC_WALK_FRAME_COUNT = 6

.if GAME_TALL
.include "tall.inc"
.import tall_foot, _npc_facing
S_COL     = $D02B               ; slot 0's head, + 2 slot: sprites 4-7
.segment "CODE"                 ; MAIN is RAM; HIRAM (BSS) is the full region
pm_slot: .res 1, 0
pm_off:  .res 1, 0
pm_anim: .res 2, 0              ; 0 = stand, 1..6 = walk frame
.endif

.segment "RODATA"
; facing*NPC_FRAMES_PER_DIR (7) table — cheaper than a runtime multiply.
npc_dir_base:   .byte 0, 7, 14, 21

.segment "BSS"
; Pass counter for the every-other-pass redraw (0 = redraw).
npc_phase:      .res 1
; The slot's stand/walk frame, before a curated chore or talk frame overrides
; it.  sprite_rom.s npc_pick_size draws this one when the slot is at a reduced
; tier: the tier blobs hold only the stand/walk grid (the ego's rule).
_npc_base_frame: .res 1

.segment "CODE"

_apply_npc_masks:
        ; NPCs redraw on every 2nd pass (every 3rd until 2026-12-04, like
        ; the ego's MASK_PHASE), on a counter of their own.  They
        ; used to read the ego's MASK_PHASE, which stands still while he
        ; talks standing, so text on screen needed its own rules here; it no
        ; longer changes anything.
        cmp #0
        bne @slot0              ; force → skip the phase gate
        ldx npc_phase
        inx
        cpx #2
        bcc @ph_store           ; 1: Z=0 from the cpx
        ldx #0                  ; Z=1
@ph_store:
        stx npc_phase           ; (stx leaves Z alone)
        beq @slot0
        rts

.if GAME_XNPC
; ===========================================================================
; Display slots 0..3, one body (see npc_extra.s).  The state is
; npc_dy.s dsp_* (refreshed at the top of update_npcs), npc_walk.s _npc_facing,
; sprite_rom.s's chore outputs; the cells are dsp_blk's blocks and the colours
; go to the pair npc_sprites.s gave the slot this pass (dsp_spr).
; ===========================================================================
@slot0: ldx #0
@each:  stx pm_slot
        jsr paint_slot
        ldx pm_slot
        inx
        cpx #4
        bcc @each
        rts

pm_rts: rts
paint_slot:
        lda dsp_act,x
        beq pm_rts              ; nobody
        txa
        asl a
        asl a
        sta pm_off
        tay
        lda dsp_x+1,y
        bmi pm_rts              ; not positioned
        ; --- walk-cycle frame ---
        lda dsp_walk,x
        beq @stand
        ldy pm_anim,x
        iny
        cpy #NPC_WALK_FRAME_COUNT+1
        bcc :+
        ldy #1
:       tya
        bne @anim               ; always
@stand: lda #0
@anim:  sta pm_anim,x
        ldy _npc_facing,x
        clc
        adc npc_dir_base,y
        sta _npc_costume_frame
        sta _npc_base_frame
        ; --- curated chore, unless walking ---
        lda dsp_walk,x
        bne @nochore
        txa
        asl a
        tay
        lda _npc0_chore_active,y
        beq @nochore
        lda _npc0_chore_frame,y
        sta _npc_costume_frame
@nochore:
        lda dsp_act,x
        and #$0F
        tay
        lda ACTOR_COSTUME_BASE,y
        sta _npc_costume_id
        txa
        jsr _load_npc_costume_frame
        ldx pm_slot
        cmp #$FF
        bne @have
        cpx #2
        bcc @pirate
        sta xn_bad-2,x          ; not pooled: the extra NPC is not drawn
        rts
@pirate:
        jsr _load_pirate_sprites_to_temp
        jmp @mask
@have:  cpx #2
        bcc :+
        pha
        lda #0
        sta xn_bad-2,x
        pla
:       sta dsp_col,x
        ldy dsp_spr,x
        sta $D027,y             ; both halves' per-sprite colour
.if GAME_SPR_PAIRS
        jsr ink_lower           ; the lower half may have its own (A, Y kept?)
        ldx pm_slot
        ldy dsp_spr,x
.endif
        sta $D028,y
@mask:  lda MASK_ACTIVE
        beq @blit
        lda _mask_buf_valid
        beq @blit
        ldy pm_slot
        lda dsp_act,y
        jsr npc_clips
        beq @blit
        ; rom_mask_sprite(x - scroll - half, dy - foot, TEMP_UPPER), then the
        ; lower half 21 rows down
        lda #ACTOR_FOOT_Y
        jsr mask_args
        lda #<TEMP_UPPER
        ldx #>TEMP_UPPER
        jsr _rom_mask_sprite
        lda #ACTOR_FOOT_Y-21
        jsr mask_args
        lda #<TEMP_LOWER
        ldx #>TEMP_LOWER
        jsr _rom_mask_sprite
@blit:  ldy pm_off                ; rows below the view: off (view_clip)
        lda _npc_dy,y
        ldx _npc_dy+1,y
        jsr view_clip
        ldx pm_slot             ; 127 B: upper, its pad byte, lower
        lda #0
        sta ptr1
        lda dsp_blk,x
        lsr a
        ror ptr1
        lsr a
        ror ptr1
        sta ptr1+1
        ldy #126
@copy:  lda TEMP_UPPER,y
        sta (ptr1),y
        dey
        bpl @copy
        rts

; A = rows the half's top is above the draw y: push (x, y) for rom_mask_sprite.
mask_args:
        sta tmp1
        ldy pm_off
        lda dsp_x,y
        sec
        sbc SCROLL_X
        pha
        lda dsp_x+1,y
        sbc SCROLL_X+1
        tax
        pla
        sec
        sbc #ACTOR_HALF_W
        bcs :+
        dex
:       jsr pushax              ; (keeps tmp1)
        ldy pm_off
        lda _npc_dy,y
        sec
        sbc tmp1
        pha
        lda _npc_dy+1,y
        sbc #0
        tax
        pla
        jmp pushax
.elseif GAME_TALL
; ===========================================================================
; Slots 0 and 1, one body, 42 or 63 rows by the frame's shape (tall.inc).  Slot
; s: sprites 4+2s / 5+2s, blocks 35+2s / 36+2s.
; ===========================================================================
@slot0: ldx #0
        jsr paint_slot
        ldx #1
        bne paint_slot          ; always
pm_rts: rts
paint_slot:
        lda NPC_SLOT0_ACTOR,x
        beq pm_rts              ; nobody
        stx pm_slot
        txa
        asl a
        asl a
        sta pm_off
        tay
        lda NPC1_X+1,y
        bmi pm_rts              ; not positioned
        ; --- walk-cycle frame ---
        lda NPC1_WALKING,x
        beq @anim               ; A = 0: stand
        ldy pm_anim,x
        iny
        cpy #NPC_WALK_FRAME_COUNT+1
        bcc :+
        ldy #1
:       tya
@anim:  sta pm_anim,x
        ldy _npc_facing,x
        clc
        adc npc_dir_base,y
        sta _npc_costume_frame
        sta _npc_base_frame
        ; --- curated chore, unless walking ---
        lda NPC1_WALKING,x
        bne @nochore
        txa
        asl a
        tay
        lda _npc0_chore_active,y
        beq @nochore
        lda _npc0_chore_frame,y
        sta _npc_costume_frame
@nochore:
        lda NPC_SLOT0_ACTOR,x
        and #$0F
        tay
        lda ACTOR_COSTUME_BASE,y
        sta _npc_costume_id
        txa
        jsr _load_npc_costume_frame
        cmp #$FF
        bne @have
        jsr _load_pirate_sprites_to_temp
        jmp @mask
@have:  pha
        lda pm_slot
        asl a
        tay
        pla
        sta S_COL,y             ; both halves' per-sprite colour
        sta S_COL+1,y
@mask:  lda MASK_ACTIVE
        beq @blit
        lda _mask_buf_valid
        beq @blit
        ldy pm_slot
        lda NPC_SLOT0_ACTOR,y
        jsr npc_clips
        beq @blit
        ; rom_mask_sprite(x - scroll - half, dy - foot, TEMP_UPPER), then the
        ; lower half 21 rows down
        lda #0
        jsr mask_args
        lda #<TEMP_UPPER
        ldx #>TEMP_UPPER
        jsr _rom_mask_sprite
        lda #21
        jsr mask_args
        lda #<TEMP_LOWER
        ldx #>TEMP_LOWER
        jsr _rom_mask_sprite
@blit:  ldy #126                ; upper, its shape byte, lower
        lda pm_slot
        bne @s1
@s0:    lda TEMP_UPPER,y
        sta SPRITE_BASE+192,y
        dey
        bpl @s0
        rts
@s1:    lda TEMP_UPPER,y
        sta SPRITE_BASE+320,y
        dey
        bpl @s1
        rts

; A = the half's rows below the figure's top: push (x, y) for rom_mask_sprite.
mask_args:
        ldy TEMP_SHAPE
        sec
        sbc tall_foot,y
        sta tmp1                ; < 0
        ldy pm_off
        lda NPC1_X,y
        sec
        sbc SCROLL_X
        pha
        lda NPC1_X+1,y
        sbc SCROLL_X+1
        tax
        pla
        sec
        sbc #ACTOR_HALF_W
        bcs :+
        dex
:       jsr pushax              ; (keeps tmp1)
        ldy pm_off
        ldx _npc_dy+1,y
        lda _npc_dy,y
        clc
        adc tmp1
        bcs :+                  ; + a negative byte: no carry = a borrow
        dex
:       jmp pushax
.else
; ===========================================================================
; Slot 0 — sprites 3-4, colour $D02A/$D02B, cells SPRITE_BASE+192/+256
; ===========================================================================
@slot0:
.if GAME_LIMB_COMP
        lda $0BC1               ; LC_OWNED (lc/lc_ram.inc): sprites 3/4 and
        and #%00011000          ; their blocks are the compositor's
        bne @to1
.endif
        lda NPC_SLOT0_ACTOR
        bne :+                  ; slot unassigned → skip (long branch → jmp)
@to1:   jmp @slot1
:       lda NPC1_X+1
        bpl :+                  ; npc1_x < 0 (not positioned) → skip
        jmp @slot1
:

        ; --- walk-cycle frame ---
        lda NPC1_WALKING
        beq @s0_stand
        inc _npc0_anim_frame
        lda _npc0_anim_frame
        cmp #NPC_WALK_FRAME_COUNT+1
        bcc @s0_frame_ok        ; <= 6, keep
        lda #1
        sta _npc0_anim_frame
        jmp @s0_frame_ok
@s0_stand:
        lda #0
        sta _npc0_anim_frame
@s0_frame_ok:

        ; npc_costume_frame = npc_dir_base[npc0_facing] + npc0_anim_frame
        ldx _npc0_facing
        lda npc_dir_base,x
        clc
        adc _npc0_anim_frame
        sta _npc_costume_frame
        sta _npc_base_frame     ; what a smaller tier shows instead of a chore

        ; curated chore overrides the stand/walk frame while not walking
        lda NPC1_WALKING
        bne @s0_cf_done
        lda _npc0_chore_active
        beq @s0_cf_done
        lda _npc0_chore_frame
        sta _npc_costume_frame
@s0_cf_done:

        ; npc_costume_id = actor_costume[npc_slot0_actor] (0 = room default)
        lda NPC_SLOT0_ACTOR
        and #$0F
        tax
        lda ACTOR_COSTUME_BASE,x
        sta _npc_costume_id

        ; spr = load_npc_costume_frame(0)
        lda #0
        jsr _load_npc_costume_frame
        cmp #$FF
        bne @s0_have_spr
        jsr _load_pirate_sprites_to_temp
        jmp @s0_after_spr
@s0_have_spr:
        sta $D02A               ; sprites 3,4 per-sprite colour
.if GAME_SPR_PAIRS
        jsr ink_lower           ; sprite 4 (the lower half) may have its own
.endif
        sta $D02B
@s0_after_spr:

        ; Z-mask the loaded frame only when the room has a walk-behind mask,
        ; $C000 really holds it (mask_buf_valid: a fullscreen dialogue menu
        ; parks the room image there) and the actor clips (npc_clips) — the
        ; ego's rule (ego_sprite.s apply_actor_mask_ex).  Text on screen does not
        ; matter: the message background is saved under I/O, so the z-mask
        ; survives a message.
        lda MASK_ACTIVE
        beq @s0_nomask
        lda _mask_buf_valid
        beq @s0_nomask
        ldy #0
        lda NPC_SLOT0_ACTOR
        jsr npc_clips
        bne @s0_mask
@s0_nomask:                     ; no mask, NeverClip, or a mask-0 box:
        jmp @s0_blit            ;   drawn over walk-behinds
@s0_mask:

        ; rom_mask_sprite(npc1_x - scroll_x, npc1_y - ACTOR_FOOT_Y, TEMP_UPPER)
        lda NPC1_X
        sec
        sbc SCROLL_X
        sta tmp1
        lda NPC1_X+1
        sbc SCROLL_X+1
        tax
        lda tmp1
        sec
        sbc #ACTOR_HALF_W       ; cell left edge = npc_x - half width
        bcs :+
        dex
:       jsr pushax              ; push sprite_left_x
        lda _npc_dy
        sec
        sbc #ACTOR_FOOT_Y
        sta tmp1
        lda _npc_dy+1
        sbc #0
        tax
        lda tmp1
        jsr pushax              ; push upper_top_y
        lda #<TEMP_UPPER
        ldx #>TEMP_UPPER
        jsr _rom_mask_sprite

        ; rom_mask_sprite(npc1_x - scroll_x, npc1_y - ACTOR_FOOT_Y + 21, TEMP_LOWER)
        lda NPC1_X
        sec
        sbc SCROLL_X
        sta tmp1
        lda NPC1_X+1
        sbc SCROLL_X+1
        tax
        lda tmp1
        sec
        sbc #ACTOR_HALF_W       ; cell left edge = npc_x - half width
        bcs :+
        dex
:       jsr pushax              ; push sprite_left_x
        lda _npc_dy
        sec
        sbc #(ACTOR_FOOT_Y-21)  ; -40 + 21 = -19
        sta tmp1
        lda _npc_dy+1
        sbc #0
        tax
        lda tmp1
        jsr pushax              ; push lower_top_y
        lda #<TEMP_LOWER
        ldx #>TEMP_LOWER
        jsr _rom_mask_sprite

@s0_blit:
        lda _npc_dy             ; rows below the view: off (view_clip)
        ldx _npc_dy+1
        jsr view_clip
        ; memcpy(SPRITE_BASE+192, TEMP_UPPER, 63)
        ldx #62
@s0_cu: lda TEMP_UPPER,x
        sta SPRITE_BASE+192,x
        dex
        bpl @s0_cu
        ; memcpy(SPRITE_BASE+256, TEMP_LOWER, 63)
        ldx #62
@s0_cl: lda TEMP_LOWER,x
        sta SPRITE_BASE+256,x
        dex
        bpl @s0_cl

; ===========================================================================
; Slot 1 — sprites 5-6, colour $D02C/$D02D, cells SPRITE_BASE+320/+384
; ===========================================================================
@slot1:
.if GAME_LIMB_COMP
        lda $0BC1               ; LC_OWNED (lc/lc_ram.inc): sprite 5 or 6 and
        and #%01100000          ; its block are the compositor's — skip slot 1
        beq :+
        jmp @done
:
.endif
        lda NPC_SLOT1_ACTOR
        bne :+                  ; slot unassigned → skip (long branch → jmp)
        jmp @done
:       lda NPC2_X+1
        bpl :+                  ; npc2_x < 0 → skip
        jmp @done
:

        lda NPC2_WALKING
        beq @s1_stand
        inc _npc2_anim_frame
        lda _npc2_anim_frame
        cmp #NPC_WALK_FRAME_COUNT+1
        bcc @s1_frame_ok
        lda #1
        sta _npc2_anim_frame
        jmp @s1_frame_ok
@s1_stand:
        lda #0
        sta _npc2_anim_frame
@s1_frame_ok:

        ldx _npc2_facing
        lda npc_dir_base,x
        clc
        adc _npc2_anim_frame
        sta _npc_costume_frame
        sta _npc_base_frame

        ; curated chore overrides the stand/walk frame while not walking
        lda NPC2_WALKING
        bne @s1_cf_done
        lda _npc2_chore_active
        beq @s1_cf_done
        lda _npc2_chore_frame
        sta _npc_costume_frame
@s1_cf_done:

        lda NPC_SLOT1_ACTOR
        and #$0F
        tax
        lda ACTOR_COSTUME_BASE,x
        sta _npc_costume_id

        lda #1
        jsr _load_npc_costume_frame
        cmp #$FF
        bne @s1_have_spr
        jsr _load_pirate_sprites_to_temp
        jmp @s1_after_spr
@s1_have_spr:
        sta $D02C               ; sprites 5,6 per-sprite colour
.if GAME_SPR_PAIRS
        jsr ink_lower           ; sprite 6 (the lower half) may have its own
.endif
        sta $D02D
@s1_after_spr:

        lda MASK_ACTIVE         ; same gate as slot 0
        beq @s1_nomask
        lda _mask_buf_valid
        beq @s1_nomask
        ldy #1
        lda NPC_SLOT1_ACTOR
        jsr npc_clips
        bne @s1_mask
@s1_nomask:                     ; no mask, NeverClip, or a mask-0 box:
        jmp @s1_blit            ;   drawn over walk-behinds
@s1_mask:

        lda NPC2_X
        sec
        sbc SCROLL_X
        sta tmp1
        lda NPC2_X+1
        sbc SCROLL_X+1
        tax
        lda tmp1
        sec
        sbc #ACTOR_HALF_W       ; cell left edge = npc_x - half width
        bcs :+
        dex
:       jsr pushax
        lda _npc_dy+4
        sec
        sbc #ACTOR_FOOT_Y
        sta tmp1
        lda _npc_dy+5
        sbc #0
        tax
        lda tmp1
        jsr pushax
        lda #<TEMP_UPPER
        ldx #>TEMP_UPPER
        jsr _rom_mask_sprite

        lda NPC2_X
        sec
        sbc SCROLL_X
        sta tmp1
        lda NPC2_X+1
        sbc SCROLL_X+1
        tax
        lda tmp1
        sec
        sbc #ACTOR_HALF_W       ; cell left edge = npc_x - half width
        bcs :+
        dex
:       jsr pushax
        lda _npc_dy+4
        sec
        sbc #(ACTOR_FOOT_Y-21)
        sta tmp1
        lda _npc_dy+5
        sbc #0
        tax
        lda tmp1
        jsr pushax
        lda #<TEMP_LOWER
        ldx #>TEMP_LOWER
        jsr _rom_mask_sprite

@s1_blit:
        lda _npc_dy+4           ; rows below the view: off (view_clip)
        ldx _npc_dy+5
        jsr view_clip
        ldx #62
@s1_cu: lda TEMP_UPPER,x
        sta SPRITE_BASE+320,x
        dex
        bpl @s1_cu
        ldx #62
@s1_cl: lda TEMP_LOWER,x
        sta SPRITE_BASE+384,x
        dex
        bpl @s1_cl

@done:
        rts

.endif

; ---------------------------------------------------------------------------
; view_clip — a sprite has no notion of the view's edge, so a figure drawn
; lower than the view's last row (Loom room 45: Chaos rising from y 180 by
; Elevation, SC_95) showed over the UI below it.  ScummVM draws an actor only
; inside the room's view.  Clear the cell rows at y >= VIEW_H in the TEMP
; frame before it is copied to the sprite cells.  Not the tall cells
; (GAME_TALL, another layout).
; In: A/X = the figure's draw y (its feet row, npc_y - elevation; the cell's
; bottom row, ACTOR_FOOT_Y rows under its top).  TEMP layout: row r < 21 at
; TEMP_UPPER + 3r, row r >= 21 at TEMP_LOWER + 3(r - 21) = TEMP_UPPER + 3r + 1
; (the pad byte between them is cleared too, harmlessly).
; Clobbers: A, X, Y, tmp1.
; ---------------------------------------------------------------------------
.if !GAME_TALL
VIEW_H = 144                    ; game rows of the view (18 cells)
view_clip:
        cpx #0
        bmi @none               ; above row 0
        bne @all                ; y >= 256
        sec
        sbc #VIEW_H - 1         ; n = rows at y >= VIEW_H
        bcc @none
        beq @none
        cmp #ACTOR_FOOT_Y + 1
        bcs @all                ; the whole cell
        sta tmp1
        lda #ACTOR_FOOT_Y + 1
        sec
        sbc tmp1                ; k = 42 - n, the first row off
        sta tmp1
        asl a
        adc tmp1                ; 3k (C = 0: k < 42)
        ldx tmp1
        cpx #21
        adc #0                  ; + 1 in the lower half
        tay
        lda #0
        beq @clr                ; always
@all:   lda #0
        tay
@clr:   sta TEMP_UPPER,y
        iny
        cpy #127
        bcc @clr
@none:  rts
.endif

; ---------------------------------------------------------------------------
; npc_clips — does this NPC draw behind walk-behinds?  ScummVM
; drawActorCostume (v4/v5): _forceClip (class 21 AlwaysClip) clips, else class
; 20 NeverClip draws unmasked, else _zbuf = getMaskFromBox(_walkbox), the mask
; of the box the slot stands in (NPC_BOX, game/npc_box.s; box_zmask reads it
; from the walkdata).  A mask-0 box is never clipped.  An IgnoreBoxes actor
; has no box (kInvalidBox), and v4's getMaskFromBox answers 0 for that.  Any
; other "no box" (no walkdata, nothing to snap to) stays clipped, the same
; default the ego keeps (game.c ego_zmask).  One z-plane: masks 2/3 clip too.
; In: A = actor id, Y = slot.  Out: Z=1 = draw unmasked.
; VM_ACTOR_CLASS is romcall.h's per-actor class byte.
; Clobbers: A, X, Y, ptr1, tmp1.
; ---------------------------------------------------------------------------
VM_ACTOR_CLASS     = $414D
ACLASS_NEVERCLIP   = $01
ACLASS_FORCECLIP   = $02
ACLASS_IGNOREBOXES = $04
NPC_BOX            = $415D          ; [2], romcall.h
npc_clips:
        and #$0F
        tax
        lda VM_ACTOR_CLASS,x
        lsr a                   ; C = NeverClip
        tax                     ; X = class >> 1: bit 0 ForceClip, bit 1 IgnoreBoxes
        and #(ACLASS_FORCECLIP >> 1)
        bne @nc_rts             ; AlwaysClip: Z=0
        bcs @nc_rts             ; NeverClip: A=0, Z=1
.if GAME_XNPC
        cpy #2                  ; a painted extra NPC's box (npc_extra.s)
        bcc :+
        lda xn_box-2,y
        bcs @nc_have            ; always
:       lda NPC_BOX,y
@nc_have:
.else
        lda NPC_BOX,y
.endif
        cmp #$FF
        bne @nc_box
        txa
        and #(ACLASS_IGNOREBOXES >> 1)
        eor #(ACLASS_IGNOREBOXES >> 1)  ; IgnoreBoxes → Z=1, else Z=0
        rts
@nc_box:
        jsr _box_zmask          ; A = mask (its ldx #0 leaves Z stale)
        cmp #0                  ; Z=1 for a mask-0 box
@nc_rts:
        rts

