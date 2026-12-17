; =============================================================================
; lc_draw.s — engine side of the runtime limb compositor
; (docs/archive/design_runtime_limb_compositor.md; bank side: lc/lc_bank.s).
;
; An actor wearing a costume the LC directory names (bank 8 ROMH $AF80,
; written by build_crt.py) is animated by its compositor bank from the
; scripts' chore posts (the LC_RING post ring), drawn into up to 3 sprite
; cells and placed there by the bank every frame.  Two composited actors at
; once: the ego (lc slot 0, sprite set 0 = sprites 1, 2, 5) and the first NPC
; slot whose actor wears one (lc slot 1, set 1 = sprites 3, 4, 6).  Either
; set takes a sprite of NPC slot 1, so while any set is allocated
; (LC_OWNED) the NPC slots whose sprites it covers are not drawn: the fights
; have two actors.  Slot 1's limb state lives in lc_save and is swapped into
; the bank's LC_STATE around its call.
; =============================================================================

.include "game_limits.inc"      ; GAME_VSP
.include "ego_bound.inc"        ; EGO_*: the actor the ego object represents
        .include "../lc/lc_ram.inc"

        .import do_rom_call
        .import _actor_x, _actor_y, _ego_costume, _current_room, _npc_dy
        .import ego_spr_saved, ego_spr_def
        .import _ego_facing, _walking
        .export _lc_ego_tick, _lc_npc_tick, _lc_keep

EF_BANK     = $DE00
EF_CTRL     = $DE02
LC_DIR      = $AF80             ; bank 8 ROMH: 'L' 'C' n, n x (costume, bank)
VIC_SPR_EN  = $D015
VIC_SPR1_COL = $D028
VIC_SPR_XX  = $D01D
ACTOR_CHORE = $FA20             ; romcall.h ACTOR_CHORE_BASE (MAIN reads, $01=$35)
ACTOR_COSTUME = $FFC3           ; romcall.h: per-actor costume (MAIN reads)
NPC_SLOT0_ACTOR = $02D8         ; slot 1 at +1
NPC1_X      = $0C00             ; slot 0 x (int); slot 1 at +4
NPC_MASK_FORCE = $0C16          ; drain_putact.s npc_mask_force
EGO_ELEVATION_LO = $19AC        ; romcall.h (signed 16-bit)
EGO_ELEVATION_HI = $19AD

; -----------------------------------------------------------------------------
        .segment "LOWCODE"

; A = costume -> A = its compositor bank, 0 = not composited.  Maps bank 8
; (LOWCODE: the cart covers $8000-$BFFF meanwhile).
lc_find_bank:
        sta lc_key
        lda #0
        sta lc_res
        php
        sei
        lda $01
        pha
        lda #$37
        sta $01
        lda #8
        sta EF_BANK
        lda #$07
        sta EF_CTRL
        lda LC_DIR              ; magic, compared as raw ASCII
        cmp #$4C                ; 'L'
        bne @out
        lda LC_DIR+1
        cmp #$43                ; 'C'
        bne @out
        ldx LC_DIR+2
        beq @out
        ldy #0
@l:     lda LC_DIR+3,y
        cmp lc_key
        bne @nx
        lda lc_res              ; the first row is the fallback
        bne :+
        lda LC_DIR+4,y
        sta lc_res
:       lda LC_DIR+4,y
        bpl @out                ; not a walker: its only row
        eor lc_axis             ; a walker split by axis (build_crt.py
        and #$40                ;   build_lc_dir bit 6 = S/N): the row
        bne @nx                 ;   for the actor's axis
        lda LC_DIR+4,y
        sta lc_res
        bne @out                ; always (bit 7 set)
@nx:    iny
        iny
        dex
        bne @l
@out:   lda #$04
        sta EF_CTRL
        pla
        sta $01
        plp
        lda lc_res
        rts

lc_key: .byte 0
lc_res: .byte 0
lc_axis: .byte 0                ; $40 = the actor faces S or N (lc_find_bank)
e_axis: .byte $FF               ; the ego's axis at its last lookup

; -----------------------------------------------------------------------------
; HICODE (the $E000 high-RAM image, c64_4000.cfg): reached only from the main
; loop (update_actor, update_npcs), never from ROM-side code or an IRQ, so
; $01=$35 holds; its ROM excursions (do_rom_call, lc_find_bank above in
; LOWCODE) restore $01 before they return.  Moved out of MAIN.
        .segment "HICODE"

; u8 lc_ego_tick(void): 1 = the ego is composited (the bank placed its
; sprites), 0 = draw it the usual way.  Once per main-loop pass — one VM
; frame — after the VM tick (update_actor).
_lc_ego_tick:
        lda _ego_facing         ; SCUMM64 0 E, 1 W, 2 S, 3 N -> SCUMM oldDir
        cmp #2                  ;   0 W, 1 E, 2 S, 3 N: swap E/W
        bcs :+
        eor #1
:       sta lr_face
        ldx #0                  ; axis: a walker split over two banks keeps
        cmp #2                  ;   W/E in one, S/N in the other
        bcc :+
        ldx #$40
:       stx lc_axis
        lda s_bank              ; lc_run keeps slot 0's costume -> bank
        ldx _ego_costume
        cpx s_seen
        bne @look
        ldy lc_axis
        cpy e_axis
        beq @have
@look:  ldy lc_axis
        sty e_axis
        txa
        jsr lc_find_bank
@have:  sta lr_bank
        lda _ego_costume
        sta LC_IN_COSTUME
        EGO_LDA                 ; the ego is actor 1
        sta lr_actor
        lda _walking
        beq :+
        lda #1
:       sta lr_walk
        lda _actor_x
        sta LC_IN_X
        lda _actor_x+1
        sta LC_IN_X+1
        ; Draw y = actor_y - elevation (ScummVM draws at _pos.y - _elevation;
        ; ego_sprite.s and npc_dy do the same).  Off the 0..255 range
        ; the figure is off-screen: release the set (lr_bank 0, costume 0 ->
        ; lc_run's change path frees sprites 1/2/5) and let update_actor's
        ; own elevation gate keep sprites 1/2 hidden.  MI1's SC_137 parks the
        ; ego in the navigator close-up (room 86) at Elevation(200) while it
        ; wears the composited head costume; it stood on the head instead.
        ; When it comes back down, the same actor + costume with nothing
        ; posted resumes its limbs (lc_run).
        lda _actor_y
        sec
        sbc EGO_ELEVATION_LO
        sta LC_IN_Y
        lda _actor_y+1
        sbc EGO_ELEVATION_HI
        beq :+
        lda #0
        sta lr_bank
        sta LC_IN_COSTUME
:       lda lr_bank             ; composited: the bank inks sprites 1/2, so
        beq :+                  ;   latch the ego's own colour first, the way
        lda ego_spr_saved       ;   a pooled costume does (sprite_rom.s puts it
        bne :+                  ;   back when the ego wears its own costume)
        lda VIC_SPR1_COL
        sta ego_spr_def
        inc ego_spr_saved
:       ldx #0
        jsr lc_run
        ldx #0
        rts

; void lc_npc_tick(void): the first NPC slot whose actor wears a composited
; costume, once per pass at the top of update_npcs (after the walk step and
; npc_dy_update, before the slots' sprites are placed).
_lc_npc_tick:
        ldx #0
@k:     stx lr_k
        lda NPC_SLOT0_ACTOR,x
        beq @nx
        and #$0F
        tay
        lda ACTOR_COSTUME,y
        ldy lr_k
        jsr lc_cached
        bne @hit
@nx:    ldx lr_k
        inx
        cpx #2
        bne @k
        lda #0                  ; none: release whatever slot 1 held
        sta lr_bank
        sta lr_actor
        sta LC_IN_COSTUME
        beq @run
@hit:   sta lr_bank
        ldx lr_k
        lda NPC_SLOT0_ACTOR,x
        sta lr_actor
        and #$0F
        tay
        lda ACTOR_COSTUME,y
        sta LC_IN_COSTUME
        txa
        asl
        asl
        tay                     ; stride 4: NPC1_X / _npc_dy
        lda NPC1_X,y
        sta LC_IN_X
        lda NPC1_X+1,y
        sta LC_IN_X+1
        lda _npc_dy,y           ; draw y (npc_y - elevation)
        sta LC_IN_Y
@run:   lda #$FF                ; NPCs: no facing preference (first block)
        sta lr_face
        ldx #1
        jmp lc_run

; A = costume, Y = NPC slot -> A = its bank, Z set
; when not composited.  The directory scan maps bank 8, so only a costume
; change rescans.  (BSS zero: costume 0 -> bank 0, which is right.)
lc_cached:
        cmp c_cost,y
        beq @hit
        sta c_cost,y
        sty lc_i
        ldx #0
        stx lc_axis             ; NPCs: no facing (the W/E row, else the first)
        jsr lc_find_bank
        ldy lc_i
        sta c_bank,y
@hit:   lda c_bank,y
        rts

; X = lc slot; lr_bank (0 = not composited), lr_actor, LC_IN_COSTUME,
; LC_IN_X/Y staged.  A = 1 when the bank drew and placed the actor.  One call
; per pass, SCUMM's order: the posts since the last pass (startAnimActor),
; then the bank draws (if the pose changed) and steps the limbs
; (animateCostume).  A new costume or actor resets the limbs and starts at
; the init chore (ScummVM _costumeNeedsInit -> _initFrame); a room entry
; overwrites the blocks (update_actor's forced refresh on arrival, game_change_room's NPC clear),
; so it composes again.
lc_run:
        stx lr_s
        lda #LC_F_STEP
        sta LC_IN_FLAGS
        lda #0
        sta LC_IN_NCHORE
        lda LC_IN_COSTUME
        cmp s_seen,x
        bne @chg
        lda lr_actor
        cmp s_act,x
        bne @chg
        jmp @same
@chg:   lda LC_IN_COSTUME
        sta s_seen,x
        lda lr_actor
        sta s_act,x
        lda _current_room
        sta s_room,x
        lda s_bank,x            ; leaving a composited costume?
        beq :+
        jsr lc_release
        ldx lr_s
:       lda lr_bank
        sta s_bank,x
        beq @off
        ; The same actor in the same costume coming back to a slot that still
        ; holds its limbs, with nothing posted to it since (the room change
        ; forgot ACTOR_CHORE; a setCostume clears it): resume.  SCUMM keeps an
        ; actor's limb state across rooms; only setCostume restarts it.  The
        ; duel goes room 44 -> close-up 62 -> 44 between SC_110's stand chore
        ; and the dialogue, and a reset here put Carla back en garde.
        lda lr_actor
        and #$0F
        tay
        lda ACTOR_CHORE,y
        sta lc_i                ; $FF = nothing posted since
        lda lr_actor
        cmp k_act,x
        bne @new
        lda LC_IN_COSTUME
        cmp k_cos,x
        bne @new
        lda lc_i
        cmp #$FF
        bne @new
        lda #LC_F_STEP | LC_F_FORCE
        sta LC_IN_FLAGS
        jmp @drain
@new:   lda lr_actor
        sta k_act,x
        lda LC_IN_COSTUME
        sta k_cos,x
        lda #LC_F_STEP | LC_F_RESET | LC_F_FORCE
        sta LC_IN_FLAGS
        lda #1
        jsr lc_post
        ; Then the chore the actor already holds (romcall.h ACTOR_CHORE: posted
        ; in this room since its costume was set).  The ring cannot give it:
        ; until this pass bound the costume, @off drained every post (the ego
        ; wears CO_044 only once SC_110's stand chore has gone by).
        lda lc_i
        cmp #$FF
        bne :+
        lda _lc_keep,y          ; else the last one from the room before
        cmp #$FF
        beq @drain
:       jsr lc_post
        jmp @drain
@off:   lda CHORE_SERIAL        ; not composited: keep the ring drained
        sta s_last,x
        lda #0
        rts
@same:  lda lr_bank              ; same costume, maybe the other axis's bank
        sta s_bank,x
        beq @off
        lda _current_room
        cmp s_room,x
        beq @drain
        sta s_room,x
        lda #LC_F_STEP | LC_F_FORCE
        sta LC_IN_FLAGS
@drain: ldx lr_s                ; this actor's posts since the last pass
        ; A costume baked for several facings (directory bit 7: it walks)
        ; on the ego: SCUMM's walker posts the walk / stand chores
        ; (startWalkActor / stopActorMoving -> startAnimActor(_walkFrame /
        ; _standFrame), v4 defaults 2 / 3), and a turn re-animates in the new
        ; direction.  Each facing is its own block with its own command
        ; offsets, so a turn restarts the limbs: init, walk or stand, then the
        ; last chore a script posted (the navigator head's turn, SC_109).
        lda lr_face
        sta LC_IN_FACING
        txa
        bne @nowk               ; NPC slots: no walker posts (yet)
        lda s_bank,x
        bpl @nowk
        lda lr_face
        cmp s_face,x
        beq @wedge
        sta s_face,x
        lda LC_IN_FLAGS
        ora #LC_F_RESET | LC_F_FORCE
        sta LC_IN_FLAGS
        lda #1
        jsr lc_post
        jsr lc_post_walk
        ldx lr_s
        lda k_last,x
        cmp #$FF
        beq @wdone
        jsr lc_post
        jmp @wdone
@wedge: lda lr_walk
        cmp s_walk,x
        beq @nowk
        jsr lc_post_walk
@wdone: ldx lr_s
@nowk:  lda CHORE_SERIAL
        sec
        sbc s_last,x
        beq @call
        cmp #LC_RING_MASK + 2
        bcc @ring
        lda lr_actor            ; the ring lapped: the last post stands in
        and #$0F
        tay
        lda ACTOR_CHORE,y
        cmp #$FF
        beq @call
        jsr lc_post
        jmp @call
@ring:  lda s_last,x
        tax
@rl:    inx
        txa
        and #LC_RING_MASK
        tay
        lda LC_RING_ACT,y
        cmp lr_actor
        bne @rn
        lda LC_RING_CHORE,y
        stx lc_i
        jsr lc_post
        ldx lc_i
@rn:    cpx CHORE_SERIAL
        bne @rl
@call:  ldx lr_s
        lda lr_walk
        sta s_walk,x
        lda CHORE_SERIAL
        sta s_last,x
        stx LC_IN_SET
        lda set_owned,x
        ora LC_OWNED
        sta LC_OWNED
        txa
        beq :+
        jsr lc_swap
:       ldy lr_s
        lda s_bank,y
        and #$3F                ; bit 7 = walker flag (directory)
        tax
        lda #LC_FUNC_COMPOSE
        jsr do_rom_call
        lda lr_s
        beq :+
        jsr lc_swap
:       lda #1
        rts

; A = chore -> LC_IN_CHORES.  Keeps the LAST four of a pass (later posts
; win); more than four for one actor in one pass is not expected.
lc_post_walk:
        lda #3                  ; stand
        ldx lr_walk
        beq lc_post
        lda #2                  ; walk
        ; fall through
lc_post:
        ; Remember the last chore >= 6 (past SCUMM's init/walk/stand/talk
        ; defaults 1-5) for a walker's turn; init forgets it.
        ldx lr_s
        cmp #6
        bcc :+
        sta k_last,x
        bcs @q                  ; always
:       cmp #1
        bne @q
        pha
        lda #$FF
        sta k_last,x
        pla
@q:     ldx LC_IN_NCHORE
        cpx #4
        bcc :+
        ldx LC_IN_CHORES+1
        stx LC_IN_CHORES
        ldx LC_IN_CHORES+2
        stx LC_IN_CHORES+1
        ldx LC_IN_CHORES+3
        stx LC_IN_CHORES+2
        ldx #3
        dec LC_IN_NCHORE
:       sta LC_IN_CHORES,x
        inc LC_IN_NCHORE
        rts

; Exchange lc slot 1's limb state (lc_save) with the bank's LC_STATE.
lc_swap:
        ldx #LC_STATE_SIZE - 1
@l:     lda LC_STATE,x
        ldy lc_save,x
        sta lc_save,x
        tya
        sta LC_STATE,x
        dex
        bpl @l
        rts

; X = lc slot: give its sprite set back.  The usual paths re-enable what they
; draw (the ego's 1/2 every pass, the NPC slots through update_npcs), and the
; NPC cells are repainted (npc_mask_force): set 0 held NPC slot 1's block 37.
lc_release:
        lda set_owned,x
        eor #$FF
        sta lc_i
        and LC_OWNED
        sta LC_OWNED
        php                     ; $D015/$D01D are shared with the IRQ side
        sei
        lda VIC_SPR_XX
        and lc_i
        sta VIC_SPR_XX
        lda VIC_SPR_EN
        and lc_i
        sta VIC_SPR_EN
        plp
        lda #1
        sta NPC_MASK_FORCE
        rts

        .segment "RODATA"
set_owned:  .byte %00100110, %01011000  ; lc_bank.s set_mask

        .segment "DATA"
; The last chore posted to each actor in the room just left (game_change_room
; copies ACTOR_CHORE here before forgetting it).  SCUMM keeps an actor's limbs
; across rooms; the other chore consumers must not replay an old room's post,
; so only lc_run reads this, seeding an actor it binds with nothing posted in
; this room.  The duel posts the stand chore in room 44, cuts to close-up 62
; before the compositor can bind Carla, and comes back.  A load resets it.
_lc_keep:   .res 16, $FF
k_act:      .res 2              ; per lc slot: actor whose limbs it last composed
k_cos:      .res 2              ;   ... and its costume (lc_run's resume)
k_last:     .res 2, $FF         ; per lc slot: last chore >= 6 posted (walker turns)

        .segment "BSS"
lr_s:       .res 1              ; lc slot of the running call
lr_k        = lr_s              ; lc_npc_tick's slot search, done before lc_run
lr_bank:    .res 1
lr_actor:   .res 1
lc_i:       .res 1
c_cost:     .res 2              ; lc_cached: NPC slot 0, NPC slot 1
c_bank:     .res 2
s_seen:     .res 2              ; per lc slot: costume
s_act:      .res 2              ;   actor
s_bank:     .res 2              ;   its bank, 0 = not composited
s_room:     .res 2
s_last:     .res 2              ;   CHORE_SERIAL drained up to
s_face:     .res 2              ;   walker: facing of the last call
s_walk:     .res 2              ;   walker: walking (0/1) at the last call
lr_face:    .res 1              ; this call's facing (SCUMM oldDir; $FF = any)
lr_walk:    .res 1              ; this call's walking state
lc_save:    .res LC_STATE_SIZE  ; lc slot 1's limb state while slot 0's is in
