; =============================================================================
; actor_pos.s — per-actor position memory (ScummVM Actor::_pos for NPCs)
;
; SCUMM64 used to keep an NPC's position ONLY in the sprite slot it held
; ($0C00 / $0C04).  Everything that happened while the actor had no slot was
; lost: a putActor for an actor living in another room was dropped
; (drain_putact.s), and SECTION A of game_change_room parks both slots at
; (-100,-100) on every room change.  A slot bound later (putActorInRoom, or
; _npc_seed_room_slots) had no position, so the actor stayed invisible — or,
; walked by a script, started from the park and came in from the TOP-LEFT
; (SC_121's storekeeper in room 61; room 2's monkey).  ScummVM keeps _pos on
; every actor whatever room it is in.
;
; This table is that memory for actors 2..15 (the ego has actor_x/actor_y;
; entry 0 of ACTOR_ROOM_TABLE is the room mirror).  romcall.h ACTOR_POS_*:
;   ACTOR_POS_XLO[14]  $FFA0  x low byte
;   ACTOR_POS_Y[14]    $FFAE  y (every MI1 y fits a byte); $FF = never placed
;   ACTOR_POS_XHI      $FFBC  x bit 8, one bit per actor (2 bytes)
; x is 9 bits (MI1 x tops out at 438).  A position outside 0..511 is stored
; as "never placed": such an actor is off-screen either way.
;
; Written: every NPC putActor the PUTACT drain sees (whatever its room), and
; a slot's live (walked) position when the slot is released.  Read: when a
; slot is bound without a putActor, and by getActorX/Y for an actor that
; holds no slot.  Not in the disk save vector: a load resets it to "never
; placed" (the pre-table behaviour).
;
; CODE (MAIN), to spare HITAIL for the DEBUG_STEP gate.  HICODE-eligible:
; every caller
; is main-loop MAIN code (the PUTACT drain, the room change, the query
; service, the load poll) — never ROM-side, never an IRQ.
; The table is under the KERNAL, so it is only readable with $01=$35, which
; is MAIN's steady state.
; =============================================================================

.export _apos_init, _apos_reset, apos_save_dpq, apos_wb_both, apos_bind, apos_get
.export apos_slot_clear, apos_evict1, apos_pos, apos_victim, apos_xy
.export _apos_put, _apos_req, apos_save, apos_wb
.importzp ptr1, tmp1, tmp2, tmp3
.include "ego_bound.inc"        ; dynamic ego: the table covers actors 1..15
.if GAME_XNPC
.import xn_release               ; game/npc_extra.s
.endif
.if GAME_EGO_DYNAMIC
.import _npc_facing             ; game/npc_walk.s, per slot
.endif
.import _npc_seed_room_slots      ; drain_putact.s (HICODE)
.import _current_room

ACTOR_POS_XLO = $FFA0           ; romcall.h — keep in sync
ACTOR_POS_Y   = $FFAE
ACTOR_COSTUME_BASE = $FFC3     ; romcall.h: per-actor costume, $FF = costume 0
ACTOR_POS_XHI = $FFBC
APOS_SIZE     = 30
.if GAME_EGO_DYNAMIC
; Any actor can be parked, actor 1 included, and the table is saved: it lives
; in VMSTATE (ego_bound.inc) with a facing beside it.
APOS_XLO      = EGO_POS_XLO         ; indexed by actor id 1..15
APOS_Y        = EGO_POS_Y
APOS_XHI      = EGO_POS_XHI
APOS_FIRST    = 1
.else
APOS_XLO      = ACTOR_POS_XLO - 2   ; indexed by actor id 2..15
APOS_Y        = ACTOR_POS_Y - 2
APOS_XHI      = ACTOR_POS_XHI
APOS_FIRST    = 2
.endif
APOS_NONE     = $FF

NPC1_X        = $0C00           ; slot 0 {x lo,hi, y lo,hi}; slot 1 at +4
NPC_SLOT0_ACTOR = $02D8
NPC_SLOT1_ACTOR = $02D9
NPC_MASK_FORCE  = $0C16
NPC1_WALKING    = $0C10         ; slot 1's at +1
DPQ_PX_LO     = $3F93           ; drain_putact.s: x lo, x hi, y (contiguous)
VM_GETACTOR_QUERY = $02F7       ; vm_queries.s / romcall.h: 1 = x, 2 = y

.segment "BSS"
_apos_req: .res 3               ; apos_put's {x lo, x hi, y} (npc_walk.s fills it)

.segment "CODE"

; void __fastcall__ apos_put(u8 actor) — record _apos_req as the actor's
; position.  npc_walk.s's walk start calls it for a walkActor on an actor that
; holds NO NPC slot: the walk completes at once, as ScummVM's
; Actor::startWalkActor does for an actor not in the current room (v<=6 sets
; _pos = dest; v4 does not box-adjust the destination).  For a slotless actor
; that IS in the room this is the 2-slot approximation — it is not drawn, so
; nothing visibly jumps — and without it the walk was dropped outright: room
; 25's LS_205 walks three cannibals off and polls getActorX(4) < 80, actor 4
; got no slot, and the cutscene never ended.
_apos_put:
        tax
        lda     #<_apos_req
        sta     ptr1
        lda     #>_apos_req
        sta     ptr1+1
        jmp     apos_save

; void apos_reset(void) — after a savegame load.  The table is not in the
; save vector, so what it holds belongs to the session the load replaced.
; The slot bindings are dropped too: otherwise the room change that follows
; the load would write the old session's slot positions straight back
; (apos_wb_both in SECTION A).  The room entry re-binds whoever lives there.
_apos_reset:
.if GAME_XNPC
        jsr     xn_release              ; before _apos_init forgets the painted
.endif                                  ;   actors: the ego's sprites come back
        lda     #0
        sta     NPC_SLOT0_ACTOR
        sta     NPC_SLOT1_ACTOR
.if GAME_EGO_DYNAMIC
        rts                             ; the table came with the save
.endif
        ; fall through
; void apos_init(void) — every actor "never placed" (boot), and the
; walkActorToActor dist mailbox right after the table emptied (face_actor.s).
_apos_init:
.if GAME_XNPC
        lda     #0
        sta     VM_XN_ACTOR
        sta     VM_XN_ACTOR+1
.endif
        ldx     #APOS_SIZE              ; +1: VM_WALKOBJ_DIST ($FFBE, romcall.h)
                                        ;   follows the table; $FF = no dist
        lda     #APOS_NONE
@l:     sta     ACTOR_POS_XLO,x
        dex
        bpl     @l
.if GAME_EGO_DYNAMIC
        ldx     #15
@e:     lda     #APOS_NONE
        sta     APOS_Y,x
        lda     #2                      ; south
        sta     EGO_FACE,x
        dex
        bpl     @e
        lda     #GAME_EGO_FIRST
        sta     VM_EGO_BOUND
.endif
        rts

; apos_mask — X = actor (2..15) -> A = its XHI bit, Y = its XHI byte (0/1).
; X preserved.
apos_mask:
        txa
        lsr     a
        lsr     a
        lsr     a
        tay
        txa
        and     #7
        sta     tmp1
        lda     #1
@sh:    dec     tmp1
        bmi     @done
        asl     a
        bne     @sh             ; always (a single bit never shifts out here)
@done:  rts

; apos_save — X = actor, ptr1 -> {x lo, x hi, y}.  Out-of-range actors
; (ego, room mirror, >= 16) are ignored.  Clobbers A/Y, tmp1/tmp2.
apos_save:
        cpx     #16
        bcs     @rts
        cpx     #APOS_FIRST
        bcc     @rts
        ldy     #2
        lda     (ptr1),y        ; y
        sta     APOS_Y,x
        dey
        lda     (ptr1),y        ; x hi
        cmp     #2
        bcs     @none           ; x < 0 or x >= 512: off-screen, forget it
        sta     tmp2
        dey
        lda     (ptr1),y
        sta     APOS_XLO,x
        jsr     apos_mask
        sta     tmp1
        ora     APOS_XHI,y      ; set the bit ...
        lsr     tmp2
        bcs     @w
        eor     tmp1            ; ... or clear it
@w:     sta     APOS_XHI,y
@rts:   rts
@none:  lda     #APOS_NONE
        sta     APOS_Y,x
        rts

; apos_save_dpq — X = actor: record the PUTACT drain's current entry
; (DPQ_PX_LO/HI/PY).  Called for every NPC position record, BEFORE the
; room/presence gates that may decline to give it a slot.
apos_save_dpq:
        lda     #<DPQ_PX_LO
        sta     ptr1
        lda     #>DPQ_PX_LO
        sta     ptr1+1
        bne     apos_save       ; always

; apos_slot_ptr — X = slot block offset (0/4) -> ptr1 = &npcN_x; A -> X.
apos_slot_ptr:
        stx     ptr1
        ldx     #>NPC1_X
        stx     ptr1+1
        tax
        rts

; apos_wb — A = actor, X = its slot block offset (0/4): write the slot's live
; position back before the slot is released.  A slot that never got a
; position (x = -100 park) writes "never placed", which is what it holds.
apos_wb:
.if GAME_EGO_DYNAMIC
        cmp     #16
        bcs     :+
        pha
        tay
        txa
        pha
        lsr     a
        lsr     a                       ; block offset -> slot
        tax
        lda     _npc_facing,x
        sta     EGO_FACE,y              ; (entry 0, an empty slot, is unused)
        pla
        tax
        pla
:
.endif
        jsr     apos_slot_ptr
        jmp     apos_save

; apos_wb_both — write back both slots (game_change_room SECTION A, right
; before it parks them).  An empty slot (actor 0) is ignored by apos_save.
apos_wb_both:
        lda     NPC_SLOT0_ACTOR
        ldx     #0
        jsr     apos_wb
        lda     NPC_SLOT1_ACTOR
        ldx     #4
        bne     apos_wb         ; always

; apos_slot_clear — A = actor leaving the screen (putActorInRoom to another
; room, or room 0): release its slot, writing the slot's live (possibly
; walked) position back first.  No-op if it holds no slot.  In HICODE to
; save MAIN space.  Then re-offers
; the freed slot (rule 1, drain_putact.s _npc_seed_room_slots); clobbers A/X/Y.
apos_slot_clear:
        ldx     #0
        cmp     NPC_SLOT0_ACTOR
        beq     @hit
        inx
        cmp     NPC_SLOT1_ACTOR
        bne     @rts            ; not in either slot
@hit:   stx     tmp3            ; slot index (apos_wb keeps off tmp3)
        pha
        txa
        asl     a
        asl     a
        tax                     ; block offset 0/4
        pla
        jsr     apos_wb
        ldx     tmp3
        lda     #0
        sta     NPC_SLOT0_ACTOR,x
        sta     NPC1_WALKING,x
        ; Rule 1: a slot just freed — hand it to an actor in this room that
        ; is waiting for one (ScummVM draws every actor in the room; SCUMM64 has
        ; two NPC sprites).  The leaving actor's _room is already elsewhere,
        ; or it is shown as a planted bitmap, so it is not re-bound.
        jmp     _npc_seed_room_slots
@rts:   rts

; apos_evict1 — A = actor about to take slot 1.  If slot 1 holds a different
; actor, write that actor's position back before it is overwritten.
; A preserved.
apos_evict1:
        cmp     NPC_SLOT1_ACTOR
        beq     @rts
        pha
        lda     NPC_SLOT1_ACTOR
        ldx     #4
        jsr     apos_wb         ; an empty slot (actor 0) is ignored
        pla
@rts:   rts

; apos_victim — A = actor that needs a slot while BOTH NPC slots hold other
; actors.  Costume-0 actors (ACTOR_COSTUME $FF) are drawn as nothing, but they
; still walk, and SCUMM64 only walks an actor that holds a slot: room 39's maze
; probes (LS_207 actors 10/11, costume 0 as in the original) measure the
; navigator head's heading by walking one of them three frames.  So costume 0
; does not refuse a slot (it did from 2026-11-05, which froze the head's
; pointer); it only yields one: a visible newcomer takes a costume-0
; occupant's slot (MI2 room 14: the rat takes marker 5's), and a costume-0
; newcomer never evicts anybody.  limits.yield_costume shares these rules
; (apos_hid).
;   C=0, X = 0/4: that slot's occupant is costume 0; its position is saved.
;   C=1, Y=0: A is itself costume 0.   C=1, Y=1: nothing to evict.
; A preserved.
apos_victim:
        pha
        tax
        jsr     apos_hid
        beq     @self
        ldx     NPC_SLOT0_ACTOR
        jsr     apos_hid
        beq     @v0
        ldx     NPC_SLOT1_ACTOR
        jsr     apos_hid
        beq     @v1
        ldy     #1
        bne     @none           ; always
@self:  ldy     #0
@none:  pla
        sec
        rts
@v0:    lda     NPC_SLOT0_ACTOR
        ldx     #0
        beq     @wb             ; always
@v1:    lda     NPC_SLOT1_ACTOR
        ldx     #4
@wb:    stx     tmp3            ; apos_wb keeps off tmp3 (apos_save uses tmp1/2)
        jsr     apos_wb
        ldx     tmp3
        pla
        clc
        rts

; apos_hid — X = actor -> Z=1 if it wears costume 0 (actors 0..15; others Z=0),
; or one of the game's yielding costumes (game.json limits.yield_costume, up
; to two): an effect
; costume worn over the scene, never by anyone the scene is about, so it gets
; costume 0's slot rules — it never evicts, and yields its slot to a visible
; actor.  The effect shows while a slot is free and is skipped when it would
; take a character's.  Loom's CO_004 sparkles (learning a note, SC_29; a
; draft, SC_41) took the second slot from Chaos or the swan in the ending;
; room 47's four ripples (CO_149) took the talking swan's.
; Clobbers Y.
apos_hid:
        cpx     #16
        bcs     @no
        ldy     ACTOR_COSTUME_BASE,x
.if GAME_YIELD_COSTUME
        cpy     #GAME_YIELD_COSTUME
        beq     @r              ; Z=1
.endif
.if GAME_YIELD_COSTUME2
        cpy     #GAME_YIELD_COSTUME2
        beq     @r              ; Z=1
.endif
        iny                     ; $FF -> 0
@r:     rts
@no:    ldy     #1              ; Z=0
        rts

; apos_bind — A = actor being NEWLY bound to the slot at block offset X
; (0/4): give the slot the actor's remembered position, if it has one.
; ScummVM putActorInRoom keeps _pos; it does not re-adjust it into a box.
; A preserved; clobbers X/Y.
apos_bind:
        pha
.if GAME_EGO_DYNAMIC
        tay
        cmp     #16
        bcs     :+
        txa
        pha
        lsr     a
        lsr     a                       ; block offset -> slot
        tax
        lda     EGO_FACE,y
        sta     _npc_facing,x
        pla
        tax
:       tya
.endif
        jsr     apos_slot_ptr   ; X = actor, ptr1 = slot block
        jsr     apos_xy         ; A = x lo, Y = x hi, C=1: never placed
        bcs     @out
        sty     tmp2
        ldy     #0
        sta     (ptr1),y        ; x lo
        iny
        lda     tmp2
        sta     (ptr1),y        ; x hi
        iny
        lda     APOS_Y,x
        sta     (ptr1),y        ; y lo
        iny
        lda     #0
        sta     (ptr1),y        ; y hi
        lda     #1
        sta     NPC_MASK_FORCE  ; paint the new occupant's frames
@out:   pla
        rts

; apos_xy — X = actor -> A = x lo, Y = x hi (0/1), C=0; C=1 if the actor has
; no remembered position (or is outside 2..15).  X preserved.
apos_xy:
        cpx     #16
        bcs     @no
        cpx     #APOS_FIRST
        bcc     @no
        lda     APOS_Y,x
        cmp     #APOS_NONE
        beq     @no
        jsr     apos_mask
        and     APOS_XHI,y
        beq     :+
        lda     #1
:       tay
        lda     APOS_XLO,x
        clc
        rts
@no:    sec
        rts

; apos_pos — getDist's position for an actor with no slot.  X = id.  C clear:
; it is an actor placed in this room, $0235-$0237 = x lo, x hi, y.  C set:
; none of that, nothing written.  Room 0 in the table means "here", as in the
; PUTACT drain.
apos_pos:
        jsr     apos_xy
        bcs     @r
        pha
        lda     $CEE6,x                 ; ACTOR_ROOM_TABLE
        beq     @here
        cmp     _current_room
        beq     @here
        pla
        sec
@r:     rts
@here:  pla
        sta     $0235
        sty     $0236
        lda     APOS_Y,x
        sta     $0237
        clc
        rts

; apos_get — getActorX/Y for an actor that holds no slot.  X = actor; query
; from VM_GETACTOR_QUERY.  Returns A/X = value (0 when never placed — the
; old answer).
apos_get:
        jsr     apos_xy
        bcs     @zero
        pha
        lda     VM_GETACTOR_QUERY
        cmp     #1
        bne     @y
        pla
        sty     tmp2
        ldx     tmp2
        rts
@y:     pla
        lda     APOS_Y,x
        ldx     #0
        rts
@zero:  lda     #0
        tax
        rts
