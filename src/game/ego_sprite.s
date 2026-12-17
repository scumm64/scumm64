; ego_sprite.s — update_actor and apply_actor_mask_ex.
;
; void update_actor(void) — once per pass: the ego's perspective tier when
; it moved or the room changed, its y clamped to the room, then its sprite
; pair (1 upper, 2 lower 21 px below) placed and shown, or hidden while:
; the room-entry reveal hold is up or the ego is not in this room, its
; planted figure is drawn instead, (LC builds) the limb compositor draws it,
; or the sprite position leaves the visible window.  The z-mask is forced
; the first pass the sprites show again.
;
; MAIN only (CODE): never ROM-side, never an IRQ.

.include "game_limits.inc"
.include "ego_bound.inc"        ; EGO_*: the actor the ego object represents

.export _update_actor

.import pushax, pusha
.import _ego_setup_scale, _anim_room_sync, _ego_planted_tick
.if GAME_XNPC
.import xn_release, xn_live
.endif
.import _game_to_sprite_x, _game_to_sprite_y, _set_sprite_pos
.export _apply_actor_mask_ex
.import _walking, _bmptext_is_active, _load_ego_frame, _temp_to_sprite
.import _ego_talk_timer, _ego_talk_toggle, _ego_anim_frame, _ego_zmask
.import _mask_buf_valid, _rom_mask_sprite
.if GAME_EGO_SILHOUETTE
.import _ego_silhouette
.endif
.import _actor_x, _actor_y, _current_room, _room_y_max, _ego_reveal_hold
.import _actor_sprites_were_visible
.if GAME_LIMB_COMP
.import _lc_ego_tick
.endif

VIC_SPR_ENABLE   = $D015
ACTOR_ROOM_TABLE = $CEE6        ; + actor: the room it is in
EGO_ELEVATION_LO = $19AC        ; int
LC_OWNED         = $0BC1
ACTOR_HALF_W     = 6
ACTOR_FOOT_Y     = 41
VM_MSG_ACTOR     = $02D5
MASK_PHASE       = $CF86        ; 0..1, masks on 0
MASK_ACTIVE      = $CF0C        ; the room has a walk-behind mask
SCROLL_X         = $CFEA        ; u16
VM_ACTOR_CLASS   = $414D        ; [16] (romcall.h)
ACLASS_NEVERCLIP = $01
ACLASS_FORCECLIP = $02
TEMP_UPPER       = $0340        ; masked frame halves (as npc_masks.s)
TEMP_LOWER       = $0380
EGO_WALK_FRAME_COUNT = 6
EGO_TALK_FRAME_BASE  = 1 + EGO_WALK_FRAME_COUNT

.segment "CODE"                 ; variables: MAIN is RAM (copied whole at boot);
                                ; HIRAM (BSS) and HITAIL (DATA) are the full regions
tier_x:    .word $10000 - 30000         ; position / room the tier was resolved at
tier_y:    .word $10000 - 30000
tier_room: .byte $FF
sx:        .res 2, 0
sy:        .res 2, 0
force:     .res 1
.if GAME_TALL
.include "tall.inc"
.export tall_foot
tall_foot: .byte ACTOR_FOOT_Y, TALL_FOOT, TALL_FOOT     ; by shape
ego_bits:  .byte $06, $06, $0E                          ; $D015 bits by shape
.endif

.segment "CODE"

_update_actor:
        ; ---- the perspective tier follows the ego (ScummVM setupActorScale)
        ldx #0                  ; X = new room
        lda _current_room
        cmp tier_room
        beq :+
        inx
        bne @tier               ; always
:       lda _actor_x
        cmp tier_x
        bne @tier
        lda _actor_x+1
        cmp tier_x+1
        bne @tier
        lda _actor_y
        cmp tier_y
        bne @tier
        lda _actor_y+1
        cmp tier_y+1
        beq @clamp
@tier:  lda _actor_x
        sta tier_x
        lda _actor_x+1
        sta tier_x+1
        lda _actor_y
        sta tier_y
        lda _actor_y+1
        sta tier_y+1
        lda _current_room
        sta tier_room
        txa
        jsr _ego_setup_scale
@clamp: ; ---- 0 <= actor_y <= room_y_max
        lda _actor_y+1
        bpl :+
        lda #0
        sta _actor_y
        sta _actor_y+1
:       lda _actor_y+1          ; room_y_max is a u8
        bne @ymax
        lda _room_y_max
        cmp _actor_y
        bcs @ok_y
@ymax:  lda _room_y_max
        sta _actor_y
        lda #0
        sta _actor_y+1
@ok_y:  ; ---- not shown: reveal hold, or the ego is in another room
        lda _ego_reveal_hold
        bne @hold
        EGO_LDA_TAB ACTOR_ROOM_TABLE
        cmp _current_room
        beq @here
@hold:
.if GAME_XNPC
        lda xn_live             ; his pair draws another actor meanwhile
        beq :+
        lda #0
        sta _actor_sprites_were_visible
        rts
:
.endif
        lda VIC_SPR_ENABLE
.if GAME_LIMB_COMP
        tay                     ; and a composited ego's 3rd cell
        lda LC_OWNED
        and #$20
        eor #$FF
        sta sx
        tya
        and sx
.endif
        jmp hide
@here:
.if GAME_XNPC
        lda xn_live
        beq :+
        jsr xn_release          ; he is back: his pair is his again
:
.endif
        jsr _anim_room_sync
        jsr _ego_planted_tick
        tax
        beq :+
        lda VIC_SPR_ENABLE
        jmp hide
:
.if GAME_LIMB_COMP
        jsr _lc_ego_tick
        tax
        beq :+
        lda #0
        sta _actor_sprites_were_visible
        rts
:
.endif
.if GAME_TALL
        lda _actor_sprites_were_visible
        bne :+
        lda #1                  ; first pass shown: the frame before the place,
        jsr apply_mask          ;   which goes by the shape on screen
:
.endif
        ; ---- sprite position: x - half width, feet on (y - elevation)
        lda _actor_x
        sec
        sbc #ACTOR_HALF_W
        tay
        lda _actor_x+1
        sbc #0
        tax
        tya
        jsr _game_to_sprite_x
        sta sx
        stx sx+1
        lda _actor_y
        sec
        sbc EGO_ELEVATION_LO
        tay
        lda _actor_y+1
        sbc EGO_ELEVATION_LO+1
        tax
        tya
        jsr _game_to_sprite_y
        sec
.if GAME_TALL
        ldy EGO_SHAPE
        sbc tall_foot,y
.else
        sbc #ACTOR_FOOT_Y
.endif
        sta sy
        txa
        sbc #0
        sta sy+1
        ; ---- visible: 0 <= sx <= 343 and 0 <= sy <= 234 (the NPC rule,
        ;      npc_sprites.s).  A sprite with sx < 24 starts in the left
        ;      border, which hides the off-screen part.  Until 2026-11-17 this
        ;      demanded sx >= 24 and hid the whole ego once his cell's left
        ;      edge left the screen (MI1 room 28: LS_201 pans to 240 and the
        ;      curtain walk stops at x=165 = screen px 5, cell edge -1).
        lda sy+1
        bne @off
        lda sy
        cmp #235
        bcs @off
        lda sx+1
        beq @x_lo
        cmp #>343
        bne @off
        lda sx
        cmp #<343 + 1
        bcs @off
        bcc @on                 ; always
@x_lo:                          ; sx hi = 0: on screen or in the left border
@on:    lda #1                  ; upper body
        jsr place
        lda sy
        clc
        adc #21
        sta sy
        bcc :+
        inc sy+1
.if GAME_TALL
:       jsr tall_body
.else
:       lda #2                  ; lower body
        jsr place
        lda _actor_sprites_were_visible
        bne :+
        lda #1                  ; force the mask at once
        jsr apply_mask
:
.endif
        lda VIC_SPR_ENABLE
.if GAME_TALL
        and #$F1
        ldy EGO_SHAPE
        ora ego_bits,y
.else
        ora #$06
.endif
        sta VIC_SPR_ENABLE
        lda #0                  ; frame-counted mask
        jsr apply_mask
        lda #1
        sta _actor_sprites_were_visible
        rts
@off:   lda VIC_SPR_ENABLE
hide:                           ; A = enable bits: hide sprites 1, 2
.if GAME_TALL
        and #$F1
.else
        and #$F9
.endif
        sta VIC_SPR_ENABLE
        lda #0
        sta _actor_sprites_were_visible
        rts

; A = sprite: set_sprite_pos(A, sx, sy).
place:  jsr pusha
        lda sx
        ldx sx+1
        jsr pushax
        lda sy
        ldx sy+1
        jmp _set_sprite_pos

; void __fastcall__ apply_actor_mask_ex(u8 force).
; It used to take (actor_x, actor_y, force); every caller passed the ego's
; own position, so it now reads actor_x/actor_y itself.
;
; force: 0 = frame-counted (masks every 2nd pass, MASK_PHASE), 1 = now.
; Every 2nd since 2026-12-04 (was every 3rd; the faster mask_sprite row loop
; paid for it): the z-mask lags the moving sprite less, and the walk cycle,
; which advances on the same gate, plays 1.5x faster (a deliberate choice).
; Text on screen does not stop the ego (the message background is saved
; under I/O since 2026-10-19): he flaps his mouth only while he is the
; speaker and standing, else the walk/stand frame below.  Then the frame
; is loaded, z-masked when the room has a walk-behind mask ($CF0C), the
; ego clips and $C000 really holds the mask, and blitted to his sprites.
; Clip rule (ScummVM drawActorCostume v4/v5): class AlwaysClip clips,
; else NeverClip never clips, else the box's mask (ego_zmask).
apply_mask:
_apply_actor_mask_ex:
        sta force
        lda _walking
        bne @walkpath
        lda VM_MSG_ACTOR
        EGO_CMP
        bne @walkpath
        jsr _bmptext_is_active
        tax
        beq @walkpath
        inc _ego_talk_timer     ; talk cadence: every 5th pass
        lda _ego_talk_timer
        cmp #5
        bcc @ret
        lda #0
        sta _ego_talk_timer
        lda _ego_talk_toggle
        eor #1
        sta _ego_talk_toggle
        clc
        adc #EGO_TALK_FRAME_BASE        ; 7 or 8
        bne @setf               ; always
@ret:   rts
@walkpath:
        lda #0
        sta _ego_talk_timer
        lda force
        bne @frame
        ldx MASK_PHASE          ; every other pass skips
        inx
        cpx #2
        bcc :+
        ldx #0
:       stx MASK_PHASE
        txa
        bne @ret
@frame: lda _walking            ; walk cycle 1..6 while moving, else stand
        beq @setf
        ldx _ego_anim_frame
        inx
        txa
        cpx #EGO_WALK_FRAME_COUNT + 1
        bcc @setf
        lda #1
@setf:  sta _ego_anim_frame
        jsr _load_ego_frame
.if GAME_EGO_SILHOUETTE
        jsr _ego_silhouette     ; Palette-mapped silhouette (sprite_rom.s)
.endif
        lda MASK_ACTIVE
        beq @blit
.if VAR_EGO_ADDR <> 0
.if GAME_EGO_DYNAMIC
        lda VM_EGO_BOUND
.else
        lda VAR_EGO_ADDR
.endif
        and #$0F
        tax
        lda VM_ACTOR_CLASS,x
        and #ACLASS_FORCECLIP | ACLASS_NEVERCLIP
        beq @zmask
        cmp #ACLASS_NEVERCLIP
        beq @blit               ; NeverClip alone
        bne @clip               ; AlwaysClip
@zmask:
.endif
        lda _ego_zmask
        beq @blit
@clip:  lda _mask_buf_valid
        beq @blit
        ; left = actor_x - ACTOR_HALF_W - scroll_x; top = actor_y - ACTOR_FOOT_Y
        lda _actor_x
        sec
        sbc #ACTOR_HALF_W
        tay
        lda _actor_x+1
        sbc #0
        tax
        tya
        sec
        sbc SCROLL_X
        sta sx
        txa
        sbc SCROLL_X+1
        sta sx+1
        lda _actor_y
        sec
.if GAME_TALL
        ldy TEMP_SHAPE          ; the frame being drawn
        sbc tall_foot,y
.else
        sbc #ACTOR_FOOT_Y
.endif
        sta sy
        lda _actor_y+1
        sbc #0
        sta sy+1
        ldy #<TEMP_UPPER
        jsr mask_half
        lda sy                  ; lower half 21 px below
        clc
        adc #21
        sta sy
        bcc :+
        inc sy+1
.if GAME_TALL
:       jsr tall_mask_body
.else
:       ldy #<TEMP_LOWER
        jsr mask_half
.endif
@blit:  jmp _temp_to_sprite     ; TEMP_UPPER/LOWER -> ego sprites (memfill.s)

; rom_mask_sprite(sx, sy, TEMP page 3 + Y)
mask_half:
.if GAME_TALL
        ldx #>TEMP_UPPER
mask_xy:                        ; ... the cell at X:Y
        txa
        pha
.endif
        tya
        pha
        lda sx
        ldx sx+1
        jsr pushax
        lda sy
        ldx sy+1
        jsr pushax
        pla
.if GAME_TALL
        tay
        pla
        tax
        tya
.else
        ldx #>TEMP_UPPER
.endif
        jmp _rom_mask_sprite

.if GAME_TALL
; The body below the head, at (sx, sy): one cell under it, or the T's two,
; centred.  Double height unless the shown frame is a normal one.
tall_body:
        lda VIC_SPR_YEXP
        ora #$0C
        ldy EGO_SHAPE
        bne :+
        eor #$0C
:       sta VIC_SPR_YEXP
        cpy #SHAPE_T
        bcc @one
        lda #12                 ; 12 hires px = 6 game px each side
        jsr sx_add
        lda #3
        jsr place
        lda sx
        sec
        sbc #24
        sta sx
        bcs @one
        dec sx+1
        bpl @one
        lda #0                  ; wholly in the left border
        sta sx
        sta sx+1
@one:   lda #2
        jmp place

; The same cells for the z-mask: game px, so 6 each side.
tall_mask_body:
        ldy TEMP_SHAPE
        cpy #SHAPE_T
        bcc @one
        lda sx
        sec
        sbc #6
        sta sx
        bcs :+
        dec sx+1
:       jsr @one
        lda #12
        jsr sx_add
        ldx #>TEMP_THIRD
        ldy #<TEMP_THIRD
        jmp mask_xy
@one:   ldy #<TEMP_LOWER
        jmp mask_half

sx_add: clc
        adc sx
        sta sx
        bcc :+
        inc sx+1
:       rts
.endif
