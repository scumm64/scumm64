; npc_extra.s — the painted extra NPCs (game.json limits.extra_npc_sprites).
;
; SCUMM64 draws the ego and two NPC slots.  While the ego is in another room his
; sprite pair is idle, and this draws a third NPC with it (painter A); while
; the pointer is hidden as well (handle_input.s: a cutscene, cursor refcount
; <= 0) sprites 0 and 7 draw a fourth (painter B).  A painted actor is one of
; this room that holds no slot.  Such an actor already exists logically (its
; place is in actor_pos.s; getActorX/Y, getDist, putActor and the waits work),
; so nothing but the picture is added: display slots 2 (A) and 3 (B) of
; npc_dy.s / npc_masks.s / npc_sprites.s and sprite_rom.s's chore player.
; When a script walks it, it trades places with a slot actor that stands
; still (xn_swap_in): everything the display keeps per slot is exchanged, the
; sprite blocks included, so no figure changes on screen.  When both slot
; actors walk, an IgnoreBoxes actor walks where it is painted, on walker 2 (A)
; or 3 (B) of gfx/walkbox_asm.s: ScummVM's straight-line walk, the same
; walker code as everyone's (xn_walk_start / xn_walk_step; VM_XN_WALK tells
; Bank 17's WaitForActor).  Any other walk lands at once, as a slotless
; actor's does.  A painter that lets its walking actor go lands it.
;
; VM_XN_ACTOR[2] (VMSTATE, Bank 17 reads it) = the actors, 0 = none.  B's home
; blocks are 45/46 ($0B40-$0BBF, the limb compositor's RAM: a game has one or
; the other, gen_game_limits.py), so the pointer's image in block 32 stays.
;
; HICODE: main loop and MAINCALL servicers only, never ROM-side or an IRQ.

.include "game_limits.inc"

.export xn_assign, xn_release, xn_swap_in, xn_dy, xn_takes
.export xn_ptr_show, xn_ptr_off, xn_box, xn_bad, xn_live
.export xn_flush, xn_ptr, xn_x, xn_xhi, xn_y, xn_col
.export xn_walk_start, xn_walk_step

.import _actor_obj_lookup, _aol_presence
.import _anim_state, _current_room
.import _npc_facing
.import npc_bind_slot                   ; drain_putact.s
.import apos_wb, apos_xy                ; actor_pos.s
.import dsp_blk, dsp_col                ; npc_sprites.s
.import dsp_x, dsp_act, dsp_walk, _npc_dy, npc_dy_drop    ; npc_dy.s
.import nc_chore                        ; sprite_rom.s nc_* tables
.importzp NC_TABLES
.import _actor_sprites_were_visible
.import _move_and_clamp_cursor          ; move_clamp_cursor.s
.import _rom_walk_start, _rom_walk_update, _facing_from_delta, pusha, pushax
.import push_target, apply_speed, ws_wa, ws_x, ws_land, walk_start_ws ; npc_walk.s
.import apos_save                       ; actor_pos.s: ptr1 -> {x lo, x hi, y}
.importzp ptr1

NPC_SLOT0_ACTOR  = $02D8                ; slot 1 at +1
NPC1_WALKING     = $0C10                ; slot 1 at +1
NPC_MASK_FORCE   = $0C16
ACTOR_ROOM_TABLE = $CEE6
ACTOR_ELEV_LO    = $FF80
ACTOR_ELEV_HI    = $FF90
ACTOR_POS_Y      = $FFAE                ; actor_pos.s, actors 2..15
ACTOR_COSTUME    = $FFC3
NPC_BOX          = $415D                ; [2] slots' walkbox
ANIM_PLANTED     = _anim_state + 1 + 7*8
VIC_SPR_X        = $D000
VIC_SPR_XMSB     = $D010
VIC_SPR_EN       = $D015
VIC_SPR_MC       = $D01C
VIC_SPR_COL      = $D027
SPR_PTRS         = $07F8
NO_BOX           = $FF
VM_STOP_WALK_ACTOR = $CFB1
VM_ACTOR_CLASS   = $414D                ; romcall.h
ACLASS_IGNOREBOXES = $04

.segment "BSS"
xn_box:   .res 2                        ; their walkboxes for the z-mask, $FF = none
xn_bad:   .res 2                        ; 1 = not painted yet / not pooled
xn_live:  .res 1                        ; 1 = the ego's pair is in the painters' hands
xn_ptr_off: .res 1                      ; 1 = handle_input.s hides the pointer
xs:       .res 1                        ; the main slot being traded
xd:       .res 1                        ; the actor coming out of it
xp:       .res 1                        ; the painter's display slot (2, 3)
xo:       .res 1
xt:       .res 1
xn_ptr:   .res 8                        ; staged sprites (xn_flush): block, 0 = none
xn_x:     .res 8
xn_xhi:   .res 8
xn_y:     .res 8
xn_col:   .res 8
xn_pos:   .res 8                        ; walking painters: {x, y} ints, A then B
xn_tgt:   .res 8                        ; their targets, same layout
xn_old:   .res 4                        ; the position before this step

.segment "HICODE"

; Once a pass (update_npcs): keep, drop or pick the actors to paint.
xn_assign:
        lda     ACTOR_ROOM_TABLE+1
        cmp     _current_room
        bne     :+
        jmp     xn_release              ; the ego is here: no pair to paint with
:       ldx     #3
@keep:  stx     xp
        lda     VM_XN_ACTOR-2,x
        beq     @next
        tax
        jsr     eligible
        bcc     @next
        jsr     to_slot                 ; it got a slot of its own?
        jsr     drop
@next:  ldx     xp
        dex
        cpx     #2
        bcs     @keep
        lda     NPC_SLOT0_ACTOR         ; a free slot takes an actor first
        beq     @done
        lda     NPC_SLOT0_ACTOR+1
        beq     @done
        ldx     #2
@scan:  jsr     free_painter            ; Y = it
        bcs     @done
        cpx     VM_XN_ACTOR
        beq     @skip
        cpx     VM_XN_ACTOR+1
        beq     @skip
        jsr     eligible
        bcs     @skip
        jsr     free_painter            ; (eligible clobbers Y)
        txa
        sta     VM_XN_ACTOR-2,y
        lda     #NO_BOX
        sta     xn_box-2,y
        lda     #1
        sta     xn_live
        sta     xn_bad-2,y              ; not shown before it is painted
        sta     NPC_MASK_FORCE
        lda     #2                      ; south, unless a posted facing waits
        sta     _npc_facing,y           ;   (main_loop.s takes it this pass)
        lda     #$FF
        cpy     #3
        bne     @skip
        sta     VIC_SPR_MC              ; sprite 0 is an NPC's half now
@skip:  inx
        cpx     #16
        bcc     @scan
@done:  lda     VM_XN_ACTOR
        ora     VM_XN_ACTOR+1
        beq     xn_release
        rts

; Nobody is painted any more: the ego's pair is his again (his next update
; repaints the cells and places the sprites).
xn_release:
        lda     xn_live
        beq     @rts
        ldx     #2
        stx     xp
        jsr     xn_walk_land
        inc     xp                      ; (X = xp = 3 after this)
        lda     VM_XN_ACTOR+1
        beq     :+
        jsr     drop
:       lda     #0
        sta     VM_XN_ACTOR
        sta     xn_live
        sta     _actor_sprites_were_visible
        php                             ; $D015 is shared with the cursor IRQ
        sei
        lda     VIC_SPR_EN              ; every NPC pair off until update_npcs
        and     #$81                    ;   places it again
        sta     VIC_SPR_EN
        plp
        ldx     #3
@blk:   lda     blk_home,x
        sta     dsp_blk,x
        dex
        bpl     @blk
        lda     #33                     ; the ego's pointers and colours
        sta     SPR_PTRS+1
        lda     #34
        sta     SPR_PTRS+2
        lda     #GAME_EGO_SPR
        sta     VIC_SPR_COL+1
        lda     #GAME_EGO_SPR_LO
        sta     VIC_SPR_COL+2
        inc     NPC_MASK_FORCE          ; the blocks went home: repaint
@rts:   rts
blk_home: .byte 35, 37, 33, 45

; A = the new $D015.  Write the sprites update_npcs placed this pass, and then
; it, in one go: when the depth order changes, a figure's pointers, place and
; colours all move to another pair, and spread over the pass that showed half
; done.  About 8 lines, interrupts off ($D010 and $D015 are shared).
xn_flush:
        php
        sei
        sta     xt
        ldx     #7
@l:     lda     xn_ptr,x
        beq     @next
        sta     SPR_PTRS,x
        lda     #0
        sta     xn_ptr,x
        lda     xn_col,x
        sta     VIC_SPR_COL,x
        txa
        asl     a
        tay
        lda     xn_x,x
        sta     VIC_SPR_X,y
        lda     xn_y,x
        sta     VIC_SPR_X+1,y
        lda     bits,x
        ldy     xn_xhi,x
        beq     @clr
        ora     VIC_SPR_XMSB
        bne     @msb                    ; always
@clr:   eor     #$FF
        and     VIC_SPR_XMSB
@msb:   sta     VIC_SPR_XMSB
@next:  dex
        bpl     @l
        lda     xt
        sta     VIC_SPR_EN
        plp
        rts
bits:   .byte $01, $02, $04, $08, $10, $20, $40, $80

; handle_input.s shows the pointer: painter B gives it back.
xn_ptr_show:
        lda     #0
        sta     xn_ptr_off
        lda     VM_XN_ACTOR+1
        beq     xn_rts
        ldx     #3
        stx     xp
; Painter xp paints nobody.  B: sprite 0 is the pointer again, off, its image
; (block 32) untouched and its place as the cursor has it.
drop:   jsr     xn_walk_land
        lda     #0
        cpx     #3
        beq     drop_b
        sta     VM_XN_ACTOR
xn_rts: rts
drop_b: php                             ; cursor_tick: off until this is done
        sei
        lda     VIC_SPR_EN
        and     #$7E
        sta     VIC_SPR_EN
        lda     #32
        sta     SPR_PTRS
        lda     #$7E
        sta     VIC_SPR_MC
        lda     #1
        sta     VIC_SPR_COL
        lda     #$FF                    ; no stick: only its position
        jsr     _move_and_clamp_cursor
        lda     #0
        sta     VM_XN_ACTOR+1
        plp
        rts

; -> C=0, Y = the display slot of a painter with nobody; C=1: none.  X kept.
free_painter:
        ldy     #2
        lda     VM_XN_ACTOR
        beq     @yes
        iny
        lda     VM_XN_ACTOR+1
        bne     @no
        lda     xn_ptr_off
        beq     @no
@yes:   clc
        rts
@no:    sec
        rts

; putActor (drain_putact.s), A = an actor without a slot while others hold
; both -> C=1: it is painted, a painter will draw it, or its planted figure
; does; or both slot actors walk, and evicting one would end its walk mid-way
; (its script waits on the slot: room 11's swans, when the rift is put).
; A kept.
xn_takes:
        pha
        tax
        cpx     VM_XN_ACTOR
        beq     @yes
        cpx     VM_XN_ACTOR+1
        beq     @yes
        lda     NPC1_WALKING
        and     NPC1_WALKING+1
        bne     @yes
        lda     ACTOR_ROOM_TABLE+1
        cmp     _current_room
        beq     @no
        ldy     ACTOR_COSTUME,x         ; undressed, costume 0: as ever
        beq     @no
        iny
        beq     @no
        jsr     planted
        bne     @yes
        jsr     free_painter
        bcs     @no
@yes:   pla
        sec
        rts
@no:    pla
        clc
        rts

; X = actor -> Z=0: it is planted in this room.  X kept.
planted:
        lda     _anim_state             ; planted flags: this room's only
        eor     _current_room
        bne     @none
        lda     ANIM_PLANTED,x
        rts
@none:  lda     #0
        rts

; X = actor -> C=0: it can be painted (in this room, dressed, placed, no slot,
; not planted, not hidden).  X kept.
eligible:
        lda     ACTOR_ROOM_TABLE,x
        cmp     _current_room
        bne     @no
        cpx     NPC_SLOT0_ACTOR
        beq     @no
        cpx     NPC_SLOT0_ACTOR+1
        beq     @no
        ldy     ACTOR_COSTUME,x         ; 0 = never dressed, $FF = costume 0
        beq     @no
        iny
        beq     @no
        jsr     planted
        bne     @no
        jsr     apos_xy                 ; C=1: never placed.  X kept
        bcs     @no
        txa
        pha
        jsr     _actor_obj_lookup
        pla
        tax
        bit     _aol_presence
        bmi     @no
        bvs     @no
        clc
        rts
@no:    sec
        rts

; X = painter xp's actor.  Bound to a main slot behind our back (a slot
; freed): its facing goes with it.
to_slot:
        txa
        ldy     #1
@s:     cmp     NPC_SLOT0_ACTOR,y
        beq     @hit
        dey
        bpl     @s
        rts
@hit:   ldx     xp
        lda     _npc_facing,x
        sta     _npc_facing,y
        lda     VM_XN_WALK-2,x          ; walking on its walker: the slot walks
        beq     @rts                    ;   on to the same target
        sta     ws_land
        lda     #0
        sta     VM_XN_WALK-2,x          ; (so drop does not land it)
        jsr     tgt_off                 ; Y = its block offset
        ldx     #0
:       lda     xn_tgt,y
        sta     ws_x,x
        iny
        inx
        cpx     #4
        bne     :-
        ldx     xp
        lda     VM_XN_ACTOR-2,x
        sta     ws_wa
        jmp     walk_start_ws
@rts:   rts

; npc_dy.s: X = display slot (2, 3): its actor and where it is drawn.
xn_dy:  lda     VM_XN_WALK-2,x          ; walk frames while its walker runs
        sta     dsp_walk,x
        lda     VM_XN_ACTOR-2,x
        sta     dsp_act,x
        bne     :+
        rts
:       sta     xt
        txa
        asl     a
        asl     a
        sta     xo
        ldx     xt
        jsr     apos_xy                 ; A/Y = x, C = never placed
        bcc     :+
        ldy     #$FF                    ; off screen: not drawn
:       ldx     xo
        sta     dsp_x,x
        tya
        sta     dsp_x+1,x
        ldx     xt
        lda     ACTOR_POS_Y-2,x
        ldy     xt
        ldx     xo
        sec
        sbc     ACTOR_ELEV_LO,y
        sta     _npc_dy,x
        lda     #0
        sbc     ACTOR_ELEV_HI,y
        sta     _npc_dy+1,x
        jmp     npc_dy_drop

; A = an actor without a slot that is about to walk.  Painted: trade places
; with a main slot that stands still, C=0, X = the slot it has now.  C=1: not
; painted, or both walk (the walk lands at once, as any slotless actor's).
xn_swap_in:
        ldx     #2
        cmp     VM_XN_ACTOR
        beq     @mine
        inx
        cmp     VM_XN_ACTOR+1
        beq     @mine
@no:    sec
        rts
@mine:  stx     xp
        ldx     #1
        lda     NPC1_WALKING+1
        beq     @got
        dex
        lda     NPC1_WALKING
        bne     @no
@got:   stx     xs
        ldy     xp                      ; it walks in a slot now; the painter
        lda     #0                      ;   gets one that stands
        sta     VM_XN_WALK-2,y
        lda     NPC_SLOT0_ACTOR,x
        cmp     VM_XN_ACTOR             ; just bound (a slot freed) and still
        beq     @dup                    ;   painted: one picture is enough
        cmp     VM_XN_ACTOR+1
        bne     :+
@dup:   lda     #0
:       sta     xd
        txa
        asl     a
        asl     a
        tax
        lda     xd
        jsr     apos_wb                 ; its place -> actor_pos.s (0: ignored)
        ldx     xs
        ldy     xp
        lda     NPC_BOX,x               ; it stands still: its box stays right
        sta     xn_box-2,y
        lda     _npc_facing,x           ; facing, blocks, colour
        pha
        lda     _npc_facing,y
        sta     _npc_facing,x
        pla
        sta     _npc_facing,y
        lda     dsp_blk,x
        pha
        lda     dsp_blk,y
        sta     dsp_blk,x
        pla
        sta     dsp_blk,y
        lda     dsp_col,x
        pha
        lda     dsp_col,y
        sta     dsp_col,x
        pla
        sta     dsp_col,y
        ; the chore player's state: NC_TABLES tables of 4, entry xs <-> entry xp
        lda     #NC_TABLES
        sta     xt
@nc:    lda     nc_chore,x
        pha
        lda     nc_chore,y
        sta     nc_chore,x
        pla
        sta     nc_chore,y
        txa
        clc
        adc     #4
        tax
        tya
        adc     #4                      ; (4 * 13 entries: no carry)
        tay
        dec     xt
        bne     @nc
        ; the slot is now the painted actor's: bind it as a free one is bound
        ldx     xs
        ldy     xp
        lda     #0
        sta     NPC_SLOT0_ACTOR,x
        lda     VM_XN_ACTOR-2,y
        pha
        lda     xd
        sta     VM_XN_ACTOR-2,y
        bne     :+
        jsr     drop                    ; the slot was empty: nobody to paint
:       ldx     xs
        pla
        jsr     npc_bind_slot
        ldx     xs
        clc
        rts

; X = xp -> Y = xp's offset into xn_pos / xn_tgt (0 A, 4 B).  X kept.
tgt_off:
        txa
        asl     a
        asl     a
        and     #4
        tay
        rts

; X = xp: its actor stops walking where the walk would have ended.  X kept.
xn_walk_land:
        ldx     xp
        lda     VM_XN_WALK-2,x
        beq     @rts
        lda     #0
        sta     VM_XN_WALK-2,x
        jsr     tgt_off
        tya
        clc
        adc     #<xn_tgt
        sta     ptr1
        lda     #>xn_tgt
        sta     ptr1+1
        lda     VM_XN_ACTOR-2,x
        tax
        jsr     apos_save
        ldx     xp
@rts:   rts

; The walk start and step are MAIN code, to spare HITAIL (their callers are
; npc_walk.s, MAIN, main loop only).
.segment "CODE"

; walk_start_ws (npc_walk.s), ws_wa = a painted actor that could not trade
; places -> C=0: it walks on walker xp (IgnoreBoxes, placed).  C=1: no.
xn_walk_start:
        ldx     #2
        lda     ws_wa
        cmp     VM_XN_ACTOR
        beq     @p
        inx
        cmp     VM_XN_ACTOR+1
        bne     @no
@p:     stx     xp
        tay
        lda     VM_ACTOR_CLASS,y
        and     #ACLASS_IGNOREBOXES
        beq     @no
        tya
        tax
        jsr     apos_xy                 ; A/Y = x, C = never placed
        bcs     @no
        sty     xt
        pha
        ldx     xp
        jsr     tgt_off
        sty     xo
        pla
        sta     xn_pos,y
        lda     xt
        sta     xn_pos+1,y
        ldx     ws_wa
        lda     ACTOR_POS_Y-2,x
        sta     xn_pos+2,y
        lda     #0
        sta     xn_pos+3,y
        ldx     #0
:       lda     ws_x,x                  ; the target (ws_x, ws_y contiguous)
        sta     xn_tgt,y
        iny
        inx
        cpx     #4
        bne     :-
        lda     ws_wa                   ; its speed -> walker xp (and
        ldy     xp                      ;   WALK_ACTOR_ID, for IgnoreBoxes)
        jsr     apply_speed
        lda     xp                      ; rom_walk_start(xp, x, y, &x, &y)
        jsr     push_target
        jsr     pos_ptrs
        jsr     _rom_walk_start
        ldx     xp
        lda     #1
        sta     VM_XN_WALK-2,x
        clc
        rts
@no:    sec
        rts

; Push &xn_pos[xo].x, A/X = &xn_pos[xo].y (the int* pair of rom_walk_*).
pos_ptrs:
        lda     xo
        clc
        adc     #<xn_pos
        ldx     #>xn_pos
        jsr     pushax
        lda     xo
        clc
        adc     #<(xn_pos+2)
        ldx     #>xn_pos
        rts
.assert >xn_pos = >(xn_pos+7), error, "npc_extra.s: xn_pos must not cross a page"
.assert >xn_tgt = >(xn_tgt+7), error, "npc_extra.s: xn_tgt must not cross a page"

; npc_walk_update (npc_walk.s), after the slots: one step of each painted
; actor's own walk; it turns to the direction of travel, actor_pos.s gets the
; place (getActorX/Y, and xn_dy draws it there), the walk ends on arrival or
; on a stop request (animate 255).
xn_walk_step:
        ldx     #3
@l:     stx     xp
        lda     VM_XN_WALK-2,x
        beq     @next
        lda     VM_XN_ACTOR-2,x
        beq     @end
        cmp     VM_STOP_WALK_ACTOR
        beq     @end
        jsr     tgt_off
        sty     xo
        ldx     #0
:       lda     xn_pos,y
        sta     xn_old,x
        iny
        inx
        cpx     #4
        bne     :-
        lda     xp                      ; still = rom_walk_update(xp, &x, &y)
        jsr     pusha
        jsr     pos_ptrs
        jsr     _rom_walk_update
        sta     xt
        ldx     #0                      ; facing_from_delta(x - old, y - old)
        jsr     delta
        jsr     pushax
        ldx     #2
        jsr     delta
        jsr     _facing_from_delta
        ldx     xp
        cmp     #$FF
        beq     :+
        sta     _npc_facing,x
:       lda     xo                      ; the place -> actor_pos.s
        clc
        adc     #<xn_pos
        sta     ptr1
        lda     #>xn_pos
        sta     ptr1+1
        lda     VM_XN_ACTOR-2,x
        tax
        jsr     apos_save
        ldx     xp
        lda     xt
        bne     @next
@end:   lda     #0
        sta     VM_XN_WALK-2,x
@next:  ldx     xp
        dex
        cpx     #2
        bcs     @l
        rts

; X = 0 (x) / 2 (y): A/X = that coordinate of the walk minus its old value.
delta:  txa
        ora     xo
        tay
        lda     xn_pos,y
        sec
        sbc     xn_old,x
        pha
        lda     xn_pos+1,y
        sbc     xn_old+1,x
        tax
        pla
        rts
