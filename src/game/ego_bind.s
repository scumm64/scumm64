; ego_bind.s -- hand the ego object to another playable actor
; (docs/plans/plan_zak_fmtowns_v3.md section 2.3 step 3).
;
; In SCUMM the actor you play is just an actor.  SCUMM64's ego is a built-in
; object (sprites, walker 0, _actor_x/_actor_y), and VM_EGO_BOUND names the
; actor it represents.  Writing VAR_EGO changes nothing here, as in ScummVM;
; the binding moves when the game follows a playable actor with the camera
; (OP_FOLLOWCAM) or enters a room with one (loadRoomWithEgo).  An actor that
; is not playable (game.json "ego".playable) never binds: cutscenes make an
; NPC VAR_EGO for a line of printEgo, or follow one into a room with no kid.
;
; The old actor is parked: position, facing, costume and elevation go to the
; per-actor tables (actor_pos.s / ego_bound.inc / romcall.h), from where an
; NPC sprite slot, a query or the next hand-over picks them up.
;
; KNOWN LIMIT: a walk in progress (the parked actor's or the bound one's)
; stops where it is; ScummVM would let both finish.
;
; CODE (MAIN): called through MAINCALL (svc_mc7, Y = 7) or from saveload.s,
; both with $01=$35, so the under-KERNAL tables are readable.

.include "ego_bound.inc"

.if GAME_EGO_DYNAMIC

.export svc_ego_bind, ego_save_out, ego_save_in
.import _npc_seed_room_slots
.import _drain_putact_and_put, apos_save, apos_xy, apos_slot_clear, apos_wb_both
.import _actor_x, _actor_y, _ego_facing, _ego_costume, _walking
.import _actor_sprites_were_visible
.import ego_chore_forget                ; game/sprite_rom.s
.importzp ptr1

.assert _actor_y = _actor_x + 2, lderror, "ego_bind.s: actor_y must follow actor_x"

ACTOR_COSTUME_BASE     = $FFC3          ; romcall.h: 0 = never set, $FF = none
ACTOR_ELEV_LO          = $FF80
ACTOR_ELEV_HI          = $FF90
EGO_ELEVATION_LO       = $19AC
EGO_ELEVATION_HI       = $19AD
VM_EGO_COSTUME_PENDING = $1FCF
VM_INV_DIRTY           = $CF96
VM_INV_DIRTY_OWNER     = $01

.segment "CODE"

playable:
.repeat 16, AID
        .byte (GAME_EGO_PLAYABLE >> AID) & 1
.endrepeat

svc_ego_bind:
        ldx EGO_BIND_REQ
        cpx #16
        bcs @rts
        cpx VM_EGO_BOUND
        beq @rts
        lda playable,x
        beq @rts
        jsr _drain_putact_and_put       ; puts queued before this opcode land
        lda #0                          ;   under the old binding
        sta _walking
        jsr park
        lda EGO_BIND_REQ
        sta VM_EGO_BOUND                ; first: the slot re-offer below skips it
        jsr apos_slot_clear             ; release its sprite slot (writes its
                                        ;   live position and facing back)
        jsr _npc_seed_room_slots        ; the parked actor, if it is in this
                                        ;   room, takes a free slot
        jsr unpark
        jsr ego_chore_forget
        lda #0
        sta _actor_sprites_were_visible ; force frame + mask next pass
        lda VM_INV_DIRTY                ; ScummVM setCameraFollows ends with
        ora #VM_INV_DIRTY_OWNER         ;   runInventoryScript(0); the cache
        sta VM_INV_DIRTY                ;   is the bound actor's
@rts:   rts

; The ego object's state -> the bound actor's tables.
park:   lda #<_actor_x
        sta ptr1
        lda #>_actor_x
        sta ptr1+1
        ldx VM_EGO_BOUND
        jsr apos_save
        ldx VM_EGO_BOUND
        lda _ego_facing
        sta EGO_FACE,x
        lda ACTOR_COSTUME_BASE,x        ; actorOps Costume keeps it current;
        bne :+                          ;   never set = the boot costume
        lda _ego_costume
        sta ACTOR_COSTUME_BASE,x
:       rts

; The bound actor's tables -> the ego object.
unpark: ldx VM_EGO_BOUND
        jsr apos_xy                     ; X preserved
        bcs :+                          ; never placed: stay put
        sta _actor_x
        sty _actor_x+1
        lda EGO_POS_Y,x
        sta _actor_y
        lda #0
        sta _actor_y+1
:       lda EGO_FACE,x
        sta _ego_facing
        lda ACTOR_COSTUME_BASE,x
        beq :+
        sta _ego_costume
:       lda ACTOR_ELEV_LO,x
        sta EGO_ELEVATION_LO
        lda ACTOR_ELEV_HI,x
        sta EGO_ELEVATION_HI
        lda #0
        sta VM_EGO_COSTUME_PENDING      ; it was the old actor's
        rts

; Save: bring the block up to date with the live slots and the ego object.
ego_save_out:
        jsr apos_wb_both
        jsr park
        ldx #15
:       lda ACTOR_COSTUME_BASE,x
        sta EGO_ST_COST,x
        lda ACTOR_ELEV_LO,x
        sta EGO_ST_ELEV,x
        lda ACTOR_ELEV_HI,x
        sta EGO_ST_ELEV+16,x
        dex
        bpl :-
        rts

; Load: the block is in place; put it back under the KERNAL and bind.
ego_save_in:
        ldx #15
:       lda EGO_ST_COST,x
        sta ACTOR_COSTUME_BASE,x
        lda EGO_ST_ELEV,x
        sta ACTOR_ELEV_LO,x
        lda EGO_ST_ELEV+16,x
        sta ACTOR_ELEV_HI,x
        dex
        bpl :-
        jmp unpark

.endif
