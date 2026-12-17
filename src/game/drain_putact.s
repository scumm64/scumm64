; =============================================================================
; drain_putact.s — Assembly PUTACT queue processor
;
; Replaces the C drain_putact_queue() to eliminate cc65 regbank clobber
; from memcpy and actor_obj_lookup calls inside the loop.
;
; C signature: u8 drain_putact_queue(u8 full_mode)
; =============================================================================

.include "ego_bound.inc"        ; EGO_*: the actor the ego object represents
.if GAME_XNPC
.import xn_takes                 ; game/npc_extra.s
.endif

.export _drain_putact_queue

.import _actor_obj_lookup           ; __fastcall__: A = actor_id
.import _current_room
.import _actor_x, _actor_y
.import _walking
.import _aol_obj_id, _aol_presence  ; BSS (obj_class.s) — linker-placed, must not hardcode
.import _obj_set_state_val          ; __fastcall__: obj_id pushed, state in A
.import pushax
.import _ego_adjust_pos                   ; ScummVM Actor::adjustActorPos (game_change_room.s)
; Phase 5: per-actor walkSpeed apply lives in VM ROM bank 17
; (vm/actor_speed.s); reach via the do_rom_call wrappers in romcall_asm.s.
.import _rom_actor_speed_apply_slot1
.import _rom_actor_speed_apply_slot2
; Per-actor position memory (game/actor_pos.s, HICODE).
.import apos_save_dpq, apos_bind, apos_slot_clear, apos_evict1, apos_victim

.export npc_bind_slot
.export _npc_seed_room_slots
.import _anim_state             ; game.c: [0] room tag; ANIM_PLANTED after
ANIM_PLANTED = _anim_state + 1 + 7*8   ; game.c anim_planted[16] (sprite_rom.s)
.import _current_room

.segment "CODE"

; ---------------------------------------------------------------------------
; Constants
; ---------------------------------------------------------------------------

; PUTACT queue (fixed addresses from romcall.h — keep in sync there and in
; vm/vm_slot_helpers.s).  In EasyFlash cart RAM: immune to the rom_copier view
; sweep, the bundle copier and $DE00/$DE02, which had already forced two
; relocations of this queue.  Entry N at PUTACT_Q_BASE + N*4:
;   +0 actor (bit 7 = putActorInRoom record), +1 x_lo / room, +2 x_hi, +3 y
PUTACT_QUEUE_COUNT  = $DF7A
PUTACT_Q_BASE       = $DF7B
PUTACT_QUEUE_DEPTH  = 12

; Pending room change (romcall.h VM_PENDING_ROOM) — non-zero between the VM
; queueing an o5_loadRoom and game_change_room applying it.
VM_PENDING_ROOM = $CF60

; Per-actor ScummVM Actor::_room mirror, 16 B indexed by actor id
; (romcall.h ACTOR_ROOM_TABLE; entry 0 doubles as the current_room mirror).
; Written by the OP_PUTACTINROOM handler before the queue entry is enqueued,
; so it is already up to date when this drain runs.
ACTOR_ROOM_TABLE = $CEE6
; romcall.h: per-actor costume; $FF = the script set costume 0, "draw nothing".
; Such an actor never takes a sprite slot: MI2 room 14's marker actor 5 evicted
; the rat it marks the trap for.  Its position still lands in actor_pos.
ACTOR_COSTUME_BASE = $FFC3
EGO_POSITIONED   = $CEF6        ; romcall.h: ScummVM _egoPositioned

; NPC position/state (fixed addresses)
NPC1_X_LO   = $0C00
NPC1_X_HI   = $0C01
NPC1_Y_LO   = $0C02
NPC1_Y_HI   = $0C03
NPC2_X_LO   = $0C04
NPC2_X_HI   = $0C05
NPC2_Y_LO   = $0C06
NPC2_Y_HI   = $0C07
NPC1_TGT_X_LO = $0C08
NPC1_TGT_X_HI = $0C09
NPC1_TGT_Y_LO = $0C0A
NPC1_TGT_Y_HI = $0C0B
NPC2_TGT_X_LO = $0C0C
NPC2_TGT_X_HI = $0C0D
NPC2_TGT_Y_LO = $0C0E
NPC2_TGT_Y_HI = $0C0F
NPC1_WALKING   = $0C10
NPC2_WALKING   = $0C11

; NPC slot/obj IDs.  Not at $0C12-$0C15: that aliases VM_GETDIST's thing_a/b.
NPC_SLOT0_OBJ_LO = $1DF0
NPC_SLOT0_OBJ_HI = $1DF1
NPC_SLOT1_OBJ_LO = $1DF2
NPC_SLOT1_OBJ_HI = $1DF3
NPC_MASK_FORCE   = $0C16

; Actor slots (from romcall.h)
NPC_SLOT0_ACTOR    = $02D8
NPC_SLOT1_ACTOR    = $02D9
VM_NPC0_WALK_ACTIVE = $02D6
VM_NPC1_WALK_ACTIVE = $02D7

; aol_obj_id result from actor_obj_lookup — imported symbolically from
; obj_class.s BSS. Do NOT hardcode its address; BSSRAM's start moves
; whenever the layout shifts and a stale constant silently returns
; garbage (bit the click-on-pirate path).
AOL_OBJ_ID = _aol_obj_id

; Sprite cells for the two NPC slots (NPC0 upper=$08C0, lower=$0900;
; NPC1 upper=$0940, lower=$0980) are written by npc_masks.s alone — this
; file no longer touches them (see dp_assign_npc0).

; Temporaries (bitmap padding — safe, not used simultaneously)
DPQ_FULL_MODE = $3F90
DPQ_QCOUNT    = $3F91
DPQ_AID       = $3F92
DPQ_PX_LO     = $3F93
DPQ_PX_HI     = $3F94
DPQ_PY        = $3F95
; Drain cursor — deliberately NOT in the bitmap-padding scratch above.  That
; window ($3F88-$3FA0) is shared "not used simultaneously" space (room_msg
; accumulators, script-streaming state at $3F98-$3F9A), and the cursor has to
; survive the jsr chain below — actor_obj_lookup, obj_set_state_val,
; npc_snap_slotN and the bank-17 speed-apply ROM call.  Parking it in cart RAM
; beside the queue makes that survival structural instead of a promise: that
; page is untouched by every RAM sweep and is now enforced by
; tools/checks/check_mem_collisions.py.
DPQ_IDX       = $DFAB          ; drain cursor (byte offset into the queue)
DPQ_END       = $DFAC          ; one-past-the-last byte offset = qcount*4

; ---------------------------------------------------------------------------
; u8 drain_putact_queue(u8 full_mode)
; full_mode in A (only arg).  Returns qcount in A, X=0.
; ---------------------------------------------------------------------------
_drain_putact_queue:
        sta DPQ_FULL_MODE

        ; Read queue count
        lda PUTACT_QUEUE_COUNT
        beq @ret_zero
        cmp #PUTACT_QUEUE_DEPTH
        bcc :+
        lda #PUTACT_QUEUE_DEPTH ; clamp: never walk past the last entry even if
:       sta DPQ_QCOUNT          ;   the count is somehow garbage
        ; Byte offset of one-past-the-last entry = qcount * 4.
        asl a
        asl a
        sta DPQ_END

        ; --- Process every queued entry in order ---
        ; Entry order is script order and MUST be preserved: a burst is
        ; typically putActorInRoom(a) then putActor(a), and the room record
        ; routes presence while the position record assigns the sprite slot.
        ; process_entry clobbers X, so the cursor lives in memory.
        lda #0
        sta DPQ_IDX
@loop:  ldx DPQ_IDX
        jsr load_and_process
        lda DPQ_IDX
        clc
        adc #4
        sta DPQ_IDX
        cmp DPQ_END
        bcc @loop

@done:  lda #0
        sta PUTACT_QUEUE_COUNT
        lda DPQ_QCOUNT
        ldx #0                  ; cc65 u8 return: X must be 0
        rts

@ret_zero:
        ; A already 0
        ldx #0
        rts

; putact_resolved_tail — drain_putact_and_put's placement, split off into
; MAIN to spare HICODE.  DPQ_AID is set; $0235-$0237 hold the resolved
; x_lo/x_hi/y, which land in DPQ_PX_LO/PX_HI/PY (contiguous, same order), and
; process_entry then places the actor exactly as a dequeued putActor would.
; DPQ_FULL_MODE is still 1 from the drain call that precedes this.
putact_resolved_tail:
        ldx     #2
@cp:    lda     $0235,x
        sta     DPQ_PX_LO,x
        dex
        bpl     @cp
        jmp     process_entry

; ---------------------------------------------------------------------------
; load_and_process — read entry at PUTACT_Q_BASE+X, then dispatch
; Input: X = byte offset of the entry (0, 4, 8, ... up to (depth-1)*4)
; Clobbers: A, X, Y — the caller's cursor lives in DPQ_IDX, not a register
; ---------------------------------------------------------------------------
load_and_process:
        lda PUTACT_Q_BASE,x    ; actor
        sta DPQ_AID
        lda PUTACT_Q_BASE+1,x  ; x_lo
        sta DPQ_PX_LO
        lda PUTACT_Q_BASE+2,x  ; x_hi
        sta DPQ_PX_HI
        lda PUTACT_Q_BASE+3,x  ; y
        sta DPQ_PY
        ; fall through to process_entry

; ---------------------------------------------------------------------------
; process_entry — dispatch based on aid
; ---------------------------------------------------------------------------
process_entry:
        lda DPQ_AID
        bmi @put_in_room        ; bit 7 → putActorInRoom

        ; --- Normal PUTACT (position actor) ---
        EGO_CMP
        beq @set_ego

        ; NPC actor.  Remember the position FIRST, whatever happens below:
        ; ScummVM Actor::putActor stores _pos even for an actor that is not
        ; in the current room (game/actor_pos.s).  Ignores actors >= 16.
        tax
        jsr apos_save_dpq       ; X = aid; clobbers A/X/Y
        lda DPQ_AID

        ; NPC actor — presence-gated bitmap actors (actor_obj_map entry with
        ; bit 7, see obj_class.s) are planted objimgs: their position is baked
        ; into the room data, so a script PUTACT is a no-op and they must
        ; never claim a hardware-sprite slot.  Data-driven replacement for
        ; the old hardcoded ROOM_BAR/ACTOR_COOK filter.
        jsr _actor_obj_lookup   ; A = aid (fastcall); clobbers A/X/Y
        bit _aol_presence
        bmi @skip               ; presence-gated → ignore position PUTACT
        bvs @skip               ; hidden here → no slot (position kept above)
        lda DPQ_AID             ; reload aid (lookup clobbered A)

        ; ScummVM Actor::putActor stores the new position but only keeps the
        ; actor VISIBLE while isInCurrentRoom() — otherwise it hides it.  So a
        ; position PUTACT for an actor living in another room must not claim a
        ; hardware-sprite slot.  This is the twin of the room-record gate in
        ; @put_in_room: gating only that one is not enough, because the
        ; POSITION record re-binds the slot the room record just released.
        ; Room 30 is the case — SC_064, the script that runs while the
        ; storekeeper is off fetching the Sword Master, does
        ;   putActorInRoom(11, Local[0]=34) ; putActor(11, Var[65], Var[66])
        ; every time it moves him along, so he popped back into the shop after
        ; walking out of its door and stood at the counter for the rest of the
        ; errand.  Mirror == 0 means "no putActorInRoom seen for this actor",
        ; which by construction is the room being displayed — that keeps the
        ; bare-putActor actors (no preceding putActorInRoom) on the sprite
        ; path exactly as before.
        tax                     ; X = aid
        cpx #16
        bcs @room_ok            ; outside the 16-entry mirror → old behaviour
        ldy ACTOR_ROOM_TABLE,x  ; actor_room[aid] = ScummVM Actor::_room
        beq @room_ok            ; never placed → treat as "here"
        cpy _current_room
        bne @skip               ; lives elsewhere → no slot, so no sprite
@room_ok:
        txa                     ; A = aid again

        ; Which NPC slot?  A = aid
        cmp NPC_SLOT0_ACTOR
        beq @go_npc0            ; matches slot 0
        cmp NPC_SLOT1_ACTOR     ; before taking an empty slot 0: slot 0's
        beq @go_npc1            ;   actor may just have become a planted figure
        ldx NPC_SLOT0_ACTOR     ;   (its slot freed) while this one holds slot
        beq @go_npc0            ;   1.  Bound twice it stayed on screen: apos_
                                ;   slot_clear frees one (Loom's egg, room 9)
        ldx NPC_SLOT1_ACTOR
        beq @go_npc1            ; slot 1 empty
.if GAME_XNPC
        jsr xn_takes            ; painted, or a painter is free for it: drawn
        bcs @skip               ;   where apos_save_dpq just put it, nobody is
                                ;   evicted (A preserved)
.endif
        ; Both slots held by others.  A costume-0 occupant yields its slot to
        ; a visible actor; a costume-0 newcomer never evicts (actor_pos.s
        ; apos_victim).  Otherwise slot 1 is evicted, as it always was.
        jsr apos_victim         ; A preserved
        bcs @no_victim
        cpx #0
        beq @go_npc0
        bne @go_npc1            ; always
@no_victim:
        cpy #0
        beq @skip               ; costume 0 itself: no slot, position kept
@go_npc1:
        jmp dp_assign_npc1

@go_npc0:
        jmp dp_assign_npc0

; - - - - - - - - ego position - - - - - - - -
@set_ego:
        ; ScummVM Actor::putActor: a moving actor stops (stopActorMoving +
        ; startAnimActor(_standFrame)).  Without it a click's walk carried on
        ; under a script's puts: room 48's climb down (LS_205 puts the ego 20 px
        ; lower three times) showed CO_035's legs-only walk frames as he slid
        ; back toward the click between puts.  update_actor then shows stand,
        ; and vm_walk_active (walking | pending) releases WAIT_ACTOR.
        lda #0
        sta _walking
        inc EGO_POSITIONED      ; ScummVM Actor::putActor: _egoPositioned = true
        lda DPQ_PX_LO
        sta _actor_x
        lda DPQ_PX_HI
        sta _actor_x+1
        lda DPQ_PY
        sta _actor_y
        lda #0
        sta _actor_y+1
        ; ScummVM o5_putActor -> Actor::putActor -> adjustActorPos: the actor
        ; is moved into a walkbox and setBox()'d (which re-derives its scale).
        ; The NPC slots have had this since Phase 4 (_npc_snap_slotN below);
        ; the ego never did, so a script that placed ego off-box left every
        ; "which box is ego in?" query answering NO_BOX — visibly, ego kept
        ; the previous room's perspective size until their first step.
        ;
        ; Gated on VM_PENDING_ROOM: a putActor queued alongside a room change
        ; drains BEFORE game_change_room applies it (main_loop.s's blank-screen
        ; beat drains, then calls handle_room_change), so the walkdata
        ; here would still be the OLD room's and the snap would drag ego to a
        ; box that is about to be replaced.  Those puts are covered instead by
        ; game_change_room's own adjust (SECTION B.1 / C.5.5), which runs once
        ; the new bundle is live.
        lda VM_PENDING_ROOM
        bne @skip
        jsr _ego_adjust_pos
@skip:  rts

; - - - - - - - - putActorInRoom - - - - - - - -
@put_in_room:
        and #$7F                ; A = real_aid
        sta DPQ_AID             ; save real_aid

        ; (No preserve-snapshot update here any more: game_change_room no
        ; longer restores the ego's _room from VM_LDROOM_SAVED_EGO_ROOM, so a
        ; put after a bare loadRoom -- the closeup idiom `loadRoom(N);
        ; putActorInRoom(ego,N)`, bar pirates rooms 79/81/82 -- simply stands,
        ; as the VM wrote ACTOR_ROOM_TABLE+1 at op time.)
        ; The ego is drawn by its own sprites (actor_x/y, update_actor) and
        ; its _room lives in ACTOR_ROOM_TABLE+1, which the VM already wrote.
        ; It must never take an NPC slot: putActorInRoom(ego, current_room)
        ; bound actor 1 into one, so the room showed a second, template Bobbin
        ; and every walkActorToObject(ego) walked THAT sprite instead (Loom
        ; room 9's egg scene: icon clicks moved a phantom, the real Bobbin
        ; never arrived, SC_7's getDist >= 3 dropped the selection).  MI1
        ; rarely met it: its putActorInRoom(ego, N) precedes a change to N,
        ; and the room change empties both slots.
        EGO_CMP
        bne :+
        inc EGO_POSITIONED      ; putActorInRoom is an Actor::putActor too
        rts
:

        ; --- Presence-gated bitmap actor hook ---------------------------------
        ; If the current room's actor_obj_map maps this actor with the
        ; presence flag (actor byte bit 7), the actor is REPRESENTED by a
        ; planted synthetic objimg — route room-presence through the object
        ; state pipeline instead of the sprite slots:
        ;   placed in the current room → state 1, elsewhere (incl. 0) → 0,
        ;   both with bit 7 (dirty) so obj_set_state_val arms $1ED0 and the
        ;   objimg dirty drain blits/erases (entry settle case is drawn
        ;   pre-frame by game_change_room's post-reveal dirty drain).
        ; Replaces the hardcoded ROOM_BAR/ACTOR_COOK filter — data-driven,
        ; no game constants.
        jsr _actor_obj_lookup   ; A = real_aid (fastcall); clobbers A/X/Y
        bit _aol_presence
        bvs @hidden             ; hidden here → never on a slot
        bpl @pres_done          ; no entry / no presence flag → sprite-slot path
        ldx #$81                ; state 1 + dirty (actor lands here)
        lda DPQ_PX_LO           ; room placed into
        cmp _current_room
        beq :+
        ldx #$80                ; state 0 + dirty (actor left / elsewhere)
:       txa
        pha                     ; park state across pushax (hardware stack)
        lda _aol_obj_id
        ldx _aol_obj_id+1
        jsr pushax              ; push obj_id (cc65 fastcall arg 1)
        pla
        jmp _obj_set_state_val  ; state in A; tail-call (rts inside) —
                                ; presence actors never touch sprite slots
@hidden:
        lda DPQ_AID
        jmp apos_slot_clear     ; A = real_aid: drop a slot it may hold
@pres_done:
        lda DPQ_AID             ; reload real_aid (lookup clobbered A)

        ; room_id = px_lo.  ScummVM Actor::putActor: an actor is only VISIBLE
        ; (here: holds a hardware-sprite slot) while isInCurrentRoom(); a put
        ; into any other room — 0 or a real one — takes it off screen.  This
        ; used to gate on `room_id != 0` alone, so `putActorInRoom(a, other)`
        ; re-bound the actor to a slot it had just been cleared from: the
        ; storekeeper left room 30, SC_064 put him in room 34, and he popped
        ; straight back into the shop (still at his stale position), while
        ; svc_getactor's room query — which answers current_room for anyone
        ; holding a slot — kept telling LS_212 he was present, so the
        ; "less browsing, more buying" nag went on firing at an empty shop.
        ;
        ; Safe against the `putActorInRoom(a, N); loadRoom(N)` idiom: both
        ; drain sites run BEFORE game_change_room applies a pending change,
        ; and SECTION A clears the PUTACT queue and BOTH slots anyway, so that
        ; put never survived the transition — the new room's entry script is
        ; what binds the slot, and by then current_room is already N.
        ldy DPQ_PX_LO
        beq @pir_clear            ; room_id == 0 → remove from slot
        cpy _current_room
        beq @pir_here
@pir_clear:                       ; lives in another room → not on screen here
        jmp apos_slot_clear       ; A = real_aid (game/actor_pos.s)
@pir_here:

        ; room_id == current_room → assign to a slot  (A = real_aid)
        ; Entry point for game_change_room's room-entry seeding pass, which
        ; needs the same "pick a free slot and bind it" logic — see
        ; _npc_seed_room_slots below.  A = actor id, clobbers A/X/Y.
npc_bind_slot = *                       ; `= *`, not a label: a real label here
                                        ;   would reset ca65's cheap-local
                                        ;   scope and orphan dp_pir_clear etc.
        cmp NPC_SLOT0_ACTOR
        beq @pir_slot0          ; already bound: keep its live position
        cmp NPC_SLOT1_ACTOR     ; ...in either slot.  Binding now also runs
        beq @pir_slot1          ;   mid-room (a slot freed, rule 1 below),
                                ;   when slot 0 may be empty while this
                                ;   actor holds slot 1: never bind twice.
        ldx NPC_SLOT0_ACTOR
        beq @new0               ; slot 0 empty
        ldx NPC_SLOT1_ACTOR
        beq @new1               ; slot 1 empty
        ; Both full: a visible actor takes a costume-0 occupant's slot
        ; (actor_pos.s apos_victim saves that occupant's position).
        jsr apos_victim         ; A preserved
        bcc :+
        rts                     ; nothing to evict — drop
:       cpx #0
        beq @new0
@new1:  ; NEW binding: the slot gets the actor's remembered position
        ; (ScummVM keeps Actor::_pos across putActorInRoom).  Without it the
        ; slot kept the (-100,-100) park and a walk came in from the top-left.
        ldx #4
        jsr apos_bind           ; A preserved
        jmp @pir_slot1
@new0:  ldx #0
        jsr apos_bind           ; A preserved

@pir_slot0:
        sta NPC_SLOT0_ACTOR     ; A = real_aid
        jsr _actor_obj_lookup   ; __fastcall__: A = actor_id
        lda AOL_OBJ_ID
        sta NPC_SLOT0_OBJ_LO
        lda AOL_OBJ_ID+1
        sta NPC_SLOT0_OBJ_HI
        ; Phase 5b: apply cached walkSpeed for the actor RIGHT NOW (at slot
        ; binding) so we don't lose it to FIFO eviction before the deferred
        ; apply at dp_assign_npc0 (which fires later, on the position-set
        ; PUTACT — by which time other actors' actorOps may have evicted
        ; this actor's entry).
        jmp _rom_actor_speed_apply_slot1   ; tail-call

@pir_slot1:
        sta NPC_SLOT1_ACTOR     ; A = real_aid
        jsr _actor_obj_lookup
        lda AOL_OBJ_ID
        sta NPC_SLOT1_OBJ_LO
        lda AOL_OBJ_ID+1
        sta NPC_SLOT1_OBJ_HI
        ; Phase 5b: see comment in @pir_slot0.
        jmp _rom_actor_speed_apply_slot2   ; tail-call

; dp_pir_clear lives in game/actor_pos.s (apos_slot_clear, HICODE): it also
; writes the slot's walked position back.

; - - - - - - - - assign NPC slot 0 - - - - - - - -
dp_assign_npc0:
        ; A = aid
        sta NPC_SLOT0_ACTOR

        ; npc1_x = px
        lda DPQ_PX_LO
        sta NPC1_X_LO
        lda DPQ_PX_HI
        sta NPC1_X_HI

        ; npc1_y = py (16-bit, hi=0)
        lda DPQ_PY
        sta NPC1_Y_LO
        lda #0
        sta NPC1_Y_HI

        ; npc1_target = same as position
        lda DPQ_PX_LO
        sta NPC1_TGT_X_LO
        lda DPQ_PX_HI
        sta NPC1_TGT_X_HI
        lda DPQ_PY
        sta NPC1_TGT_Y_LO
        lda #0
        sta NPC1_TGT_Y_HI

        ; npc1_walking = 0
        sta NPC1_WALKING        ; A already 0

        ; if (full_mode) vm_npc0_walk_active = 0
        ldy DPQ_FULL_MODE
        beq @n0_sprites
        sta VM_NPC0_WALK_ACTIVE ; A still 0
@n0_sprites:

        ; No placeholder blit here.  This used to copy the outline "pirate"
        ; sprite into the slot's cells — correct when that WAS the only NPC art,
        ; damaging now that apply_npc_masks resolves the actor's real costume
        ; through the pool: a re-position of an already-costumed actor stamped
        ; the placeholder over his own frames, and the repaint that undoes it
        ; runs a frame later (update_npcs precedes this drain) — or not at all
        ; while dialogue text is up, where the slot freezes.  That is the alley
        ; cutscene's flip-flopping sheriff: putActor mid-message turned him into
        ; the placeholder for the whole line.  The cells already hold this
        ; actor's own frames; a NEW occupant is painted by the forced
        ; apply_npc_masks pass below (npc_masks.s honours `force` through the
        ; dialogue gate for exactly this case), and load_npc_costume_frame still
        ; falls back to the placeholder when a costume has no pool entry.
        ; npc_mask_force = 1
        lda #1
        sta NPC_MASK_FORCE

        ; Phase 4: snap NPC1's spawn position to nearest walkbox.
        ; Phase 5: then apply any cached walkSpeed for this actor (via
        ; VM ROM bank 17 wrapper — actor_speed.s lives in the VM bank
        ; to keep MAIN's CODE+DATA segment from overflowing).
        jsr _npc_snap_slot1
        jmp _rom_actor_speed_apply_slot1   ; tail-call (rts inside)

; - - - - - - - - assign NPC slot 1 - - - - - - - -
dp_assign_npc1:
        ; A = aid.  A different occupant being evicted keeps its position.
        jsr apos_evict1         ; A preserved
        sta NPC_SLOT1_ACTOR

        ; npc2_x = px
        lda DPQ_PX_LO
        sta NPC2_X_LO
        lda DPQ_PX_HI
        sta NPC2_X_HI

        ; npc2_y = py (16-bit, hi=0)
        lda DPQ_PY
        sta NPC2_Y_LO
        lda #0
        sta NPC2_Y_HI

        ; npc2_target = same as position
        lda DPQ_PX_LO
        sta NPC2_TGT_X_LO
        lda DPQ_PX_HI
        sta NPC2_TGT_X_HI
        lda DPQ_PY
        sta NPC2_TGT_Y_LO
        lda #0
        sta NPC2_TGT_Y_HI

        ; npc2_walking = 0
        sta NPC2_WALKING        ; A already 0

        ; if (full_mode) { walk_active=0, mask_force=1 }
        ldy DPQ_FULL_MODE
        beq @n1_done

        sta VM_NPC1_WALK_ACTIVE ; A still 0

        ; No placeholder blit — see dp_assign_npc0 for why.
        lda #1
        sta NPC_MASK_FORCE
@n1_done:
        ; Phase 4: snap NPC2's spawn position. Phase 5: apply cached speed
        ; via VM ROM bank 17 wrapper.
        jsr _npc_snap_slot2
        jmp _rom_actor_speed_apply_slot2   ; tail-call (rts inside)


; ============================================================================
; _npc_seed_room_slots — bind sprite slots for actors already in this room.
;
; Also SCUMM64's "who is waiting for a slot" (rule 1): every actor whose _room
; is this room and who holds no slot is waiting, so re-running this pass when
; a slot frees (actor_pos.s apos_slot_clear tail-calls it) hands the slot to
; one of them.  No queue RAM: the actor-room table IS the list.  The order is
; the scan's (highest actor id first), not the wait time.
;
; SECTION A of game_change_room clears both NPC slots on every room change,
; and the ONLY thing that binds one is a drained putActorInRoom whose room_id
; equals the CURRENT room (see @pir_slot0 above).  That used to be enough,
; because an actor's _room was wiped on every transition too, so "already in
; the room you are entering" could not happen.
;
; It happens now.  Actor _room fields persist (ACTOR_ROOM_TABLE moved to $CEE6
; 2026-09-09), which is what MI1 needs: room 020's arrival cutscene ends
; `putActorInRoom(2,2); putActor(2,141,128)` — the monkey is assigned to the
; island map from inside room 020 — and room 021's jungle-exit handler does the
; same.  The put drains while current_room is still the OLD room, so it takes
; no slot; then you walk onto the map and room 002's entry script only does
; ActorOps/animateCostume on actor 2, never a putActorInRoom.  Result: the
; monkey is in the room, has no sprite, and the map is unfinishable.
;
; ScummVM has no slots — it draws every actor whose _room is _currentRoom — so
; this pass is SCUMM64's stand-in for that: on entry, walk the table and bind the
; first two non-ego actors that live here.  Actors bound this way have no
; position yet (SECTION A parks NPCn_X at -100, which npc_sprites.s reads as "do not
; draw"); the room's own script supplies one, e.g. room 002's LS_202 walks the
; monkey to (75,126).
;
; HICODE: called once per room change from game_change_room (main-loop
; context only — handle_room_change in game.c), never from ROM-side code or an
; IRQ, so it satisfies both c64_4000.cfg eligibility rules.
; ============================================================================
.segment "HICODE"

_npc_seed_room_slots:
        ldx     #15
@seed:
.if GAME_EGO_DYNAMIC
        cpx     VM_EGO_BOUND            ; the ego object draws this one
        beq     @next
.else
        cpx     #2                      ; [0] is the room mirror, [1] the ego
        bcc     @done
.endif
        lda     ACTOR_ROOM_TABLE,x
        cmp     _current_room
        bne     @next
        ; An actor the sequence player shows as a planted bitmap right now
        ; needs no sprite (rule 2: it just gave its slot up).  The flags are
        ; this room's only once the player has tagged anim_state with it —
        ; at room entry they still describe the old room, so nobody counts.
        lda     _anim_state             ; [0] = the room the flags belong to
        cmp     _current_room
        bne     :+
        lda     ANIM_PLANTED,x
        bne     @next
:       txa                             ; A = actor id
        pha                             ; npc_bind_slot clobbers X
        jsr     _actor_obj_lookup       ; hidden in this room (bit 6)?
        pla
        pha
        bit     _aol_presence
        bvs     :+                      ; yes: it never takes a slot
        jsr     npc_bind_slot
:       pla
        tax
@next:  dex
        bne     @seed
@done:  rts

; ============================================================================
; void drain_putact_and_put(void) — the post-tick PUTACT drain, plus the
; runtime putActorAtObject.
;
; The converter lowers putActorAtObject(actor, obj) to OP_WALKOBJ with bit 7
; of the actor byte set when obj is one a drawObject(obj, x, y) in the same
; room MOVES at runtime (tools/convert/scumm2mi64/ls.py).  Its walk-to point is then
; only known live: conv_drawobj.s shifts the RoomObject walk_x/walk_y by the
; draw delta, exactly like ScummVM's o5_drawObject.  This resolves that point
; (resolve_getdist_pos, the walk-to-object drain's resolver) and queues it as
; one PUTACT record, so the placement takes the same path as a literal
; putActor (ego: actor_x/y + ego_adjust_pos; NPC: slot bind + snap).
;
; It runs at the two places a literal putActor's queue is drained -- main_loop.s's
; post-tick drain and game_change_room's entry settle -- so the runtime put
; lands exactly when a static one would.  The walk-to-object drain further
; down the main loop is too late: room entry scripts run inside
; handle_room_change(), between the two, so that drain would see (and, bit 7
; matching no walk arm, silently discard) the request with nothing placed.
; svc_getactor (game/vm_queries.s) calls it too, so a getActorX later in the same
; script chain sees the put, as it does with SCUMM's synchronous putActor.
;
; LS_204 (room 39's cave-mouth teleport) is why this exists: every cave sits
; at (0,0) until LS_200/LS_201 draw it into the rolled layout, and the
; build-time putActor dropped the ego in the top-left corner, sealed in
; whenever the left layout left box 3's neighbours locked.
;
; Main-loop code or a MAINCALL servicer ($01=$35 in both), so HICODE-eligible.
; ============================================================================
VM_WALKOBJ_ACTOR      = $CEF7
VM_PENDING_WALKOBJ_LO = $CEF8
VM_PENDING_WALKOBJ_HI = $CEF9

.import _resolve_getdist_pos
.export _drain_putact_and_put
_drain_putact_and_put:
        lda     #1
        jsr     _drain_putact_queue     ; the plain post-tick drain, unchanged
        lda     VM_WALKOBJ_ACTOR
        bpl     @rts                    ; bit 7 clear: a walk, drained later
        and     #$7F
        sta     DPQ_AID
        lda     VM_PENDING_WALKOBJ_LO
        ldx     VM_PENDING_WALKOBJ_HI
        ldy     #0                      ; consume the request, so neither this
        sty     VM_WALKOBJ_ACTOR        ;   nor the walk-to-object drain sees
        sty     VM_PENDING_WALKOBJ_LO   ;   it again
        sty     VM_PENDING_WALKOBJ_HI
        jsr     _resolve_getdist_pos    ; A/X = obj -> $0235-$0237, A = class
        cmp     #1                      ; 1 = found in this room's object table
        bne     @rts
        jmp     putact_resolved_tail    ; in MAIN, to spare HICODE
@rts:   rts

; ============================================================================
; void npc_snap_slot1(void) / npc_snap_slot2(void) -- snap an NPC slot's
; position into a walkbox (Phase 4 snap-on-spawn; ScummVM adjustActorPos for
; a box-respecting actor).  One body for both slots: slot 1's position block
; is slot 0's + 4 ({x lo, x hi, y lo, y hi} at $0C00 / $0C04), so the two C
; copies this replaces differed only in which block and which slot actor.
; rom_walk_snap reads and writes through the pointers, so the block itself is
; passed -- no local copy.  actor_ignores_boxes also stages walk_actor_id,
; which the snap reads (kBoxPlayerOnly); it is called first, as before.
; ============================================================================
.import _actor_ignores_boxes, _rom_walk_snap, pushax
.export _npc_snap_slot1, _npc_snap_slot2
_npc_snap_slot1:
        ldx     #0
        lda     NPC_SLOT0_ACTOR
        jmp     npc_snap
_npc_snap_slot2:
        ldx     #4
        lda     NPC_SLOT1_ACTOR
npc_snap:
        beq     @rts                    ; slot empty
        ldy     NPC1_X_HI,x
        bmi     @rts                    ; x < 0: not placed
        tay
        txa
        pha                             ; block offset survives the C call
        tya
        jsr     _actor_ignores_boxes    ; fastcall A = aid -> A (X = 0)
        tay                             ; Y = ignores-boxes
        pla                             ; A = block offset
        cpy     #0
        bne     @rts                    ; class 22: never snapped
        ldx     #>NPC1_X_LO             ; A = offset = lo byte of &x ($0C00 + off)
        jsr     pushax                  ; arg 1: int *x  (A/X preserved)
        clc
        adc     #2                      ; arg 2: int *y
        jmp     _rom_walk_snap
@rts:   rts
