; vm_queries.s — vm_service_queries().
;
; Per-frame VM query servicer: each SCUMM query opcode stages a request in a
; fixed-RAM mailbox and yields; this drains every pending mailbox once per
; tick.  The C original was pure glue — every leaf it calls is ALREADY asm
; (obj_get_state_val, obj_get_at, resolve_getdist_pos, eval_classofis,
; lookup_room_bank) or a ROM call.  Semantics preserved exactly vs the C:
;
;   getState   ($02F6==$FF): obj_id==0 -> 0 (prevents hang), else
;              obj_get_state_val(id); clear obj lo/hi after.
;   getActor   ($02FA==$FF): query 1=X 2=Y 3=Room 4=Box 5=Moving
;              6=Costume 7=Facing 8=Elevation.  BOTH
;              query!=0 AND actor!=0 required or the request stays pending
;              (C behavior).  Room: current_room only for present actors
;              (ego / slot0 / slot1), else 0.  Box: ego answers its
;              stored box while that still contains it, else recomputes
;              geometrically (WALK_FUNC_FIND_EGO_BOX; find_box==255 falls
;              back to a proximity snap) — putActor doesn't maintain
;              WS_CURRENT_BOX and room-48's cable crossing branches on it;
;              a slotted NPC answers its stored box (NPC_BOX), anything
;              else reads $CF7D.  Moving: ego uses C-side `walking` mirror
;              (NOT $CF74 — that reflects the loaded walker slot, which can
;              be an NPC; broke LS_202's intercept gate), NPCs use the
;              npc1/npc2_walking mirrors.  X/Y: ego actor_x/y (int,
;              can be negative), NPC slots npc1/npc2_x/y, unmatched -> 0.
;   getInvCount($02FC==$FF): actor 1 -> inv_count, else count
;              OBJ_STATE(1..MAX_OBJECTS-1).owner == actor.  actor==0 stays
;              pending (C behavior).
;   findInv    ($02FF==$FF): actor 1 -> inventory[idx] (idx<inv_count else
;              0); else Nth owner match over the same split table; miss->0.
;   findObj    ($CF9E==$FF): obj_get_at(x>>1, y) — x arrives SCUMM full-res
;              0..319, obj_get_at wants game-res 0..159.  16-bit result
;              ($CF9E/$CF9F): truncating to u8 collapsed 800-900 shore ids
;              and broke LS_201 (869 -> 101).
;   classOfIs:  unconditional eval_classofis() (checks pending internally).
;   getDist    ($19C0==$FF): resolve thing_a -> $03D2-$03D4, thing_b ->
;              $0235-$0237; if thing_b resolved GD_ROOM_OBJ (1), snap it
;              into a walkbox (WALK_FUNC_SNAP, live BOX_FLAGS) like
;              ScummVM's adjustXYToBeInBox — actors are never snapped
;              (`acta && !actb` guard).  Then Chebyshev MAX(|dx|,|dy|)
;              capped 254, $FF reserved for pending; block kept verbatim
;              from the C's inline asm (uses $22/$23 BASIC-workspace
;              scratch, outside cc65's $02-$1B ZP).
;   getVerb    ($CFBE==$FF): scan bundle object-script table (BUNDLE_RAM_BUF+30
;              count, BUNDLE_RAM_BUF+31/32 offset, 5-byte entries) for obj+verb;
;              entry verb $FF = the object's default handler, which SCUMM
;              returns when no exact verb exists (room-48 cable USE).
;              Not found + obj is a tracked id living in another room ->
;              cross-room scan-only probe ($3F40=$5A) via the Bank-17
;              trampoline; $CF08 nonzero -> found.
;
; Mailbox addresses are hand-synced with rom/romcall.h (the
; collision checker owns the canonical map).

.export _vm_service_queries

; Individual servicers are exported so MAINCALL (rom/romcall_asm.s) can call
; ONE of them synchronously from vm_rom bank 17, instead of the VM parking a
; slot and waiting a frame for the whole chain to run.  Each already has the
; right shape for that: "if my channel is pending, resolve it and clear the
; pending flag".
.export svc_getstate
.export svc_invcount
.export svc_findinv
.export svc_findobj
.export svc_getactor
.export svc_actorfrompos

.import do_rom_call
.import _obj_get_state_val, _obj_get_at, _resolve_getdist_pos
.import _actor_get_at
.import _eval_classofis, _obj_get_initial_room, _lookup_room_bank
.import _actor_x, _actor_y, _walking, _current_room
.import _ego_costume
ACTOR_COSTUME_BASE  = $FFC3     ; romcall.h: per-actor costume, actors 0..15
ACTOR_COSTUME_COUNT = 16
ACTOR_COSTUME_NONE  = $FF     ; romcall.h: setCostume(0) = hidden
.import _svc_getactor_facing
.import _inv_count, _inventory
.import _obj_state
.import pushax
.importzp ptr1, tmp1, tmp2
.import apos_get                ; game/actor_pos.s (HICODE)
.import _drain_putact_and_put   ; game/drain_putact.s (HICODE)
.import npc_box_slot            ; game/npc_box.s

.include "game_limits.inc"      ; MAX_OBJECTS, VAR_EGO_ADDR
.include "ego_bound.inc"        ; EGO_*: the actor the ego object represents

; Sprite half-width in game px — the costume cell is drawn with its left edge
; at actor_x - ACTOR_HALF_W, so actor_x is the CENTRE.  Must match
; ego_sprite.s, npc_masks.s and render_costume.py's CELL_ANCHOR_X.
ACTOR_HALF_W    = 6

; ---- mailboxes (hand-synced with rom/romcall.h) ----
VM_GETSTATE_OBJ_LO    = $02F4
VM_GETSTATE_OBJ_HI    = $02F5
VM_GETSTATE_RESULT    = $02F6
VM_GETACTOR_QUERY     = $02F7
ACTOR_ELEV_LO         = $FF80   ; [16] per-actor elevation — romcall.h
ACTOR_ELEV_HI         = $FF90
VM_GETACTOR_ID        = $02F8
VM_GETACTOR_RESULT_LO = $02F9
VM_GETACTOR_RESULT_HI = $02FA
VM_GETINVCOUNT_ACTOR  = $02FB
VM_GETINVCOUNT_RESULT = $02FC
VM_FINDINV_ACTOR      = $02FD
VM_FINDINV_INDEX      = $02FE
VM_FINDINV_RESULT     = $02FF
VM_FINDOBJ_X_LO       = $CF9B
VM_FINDOBJ_X_HI       = $CF9C
VM_FINDOBJ_Y          = $CF9D
VM_FINDOBJ_RESULT     = $CF9E
VM_FINDOBJ_RESULT_HI  = $CF9F
VM_GETVERB_OBJ_LO     = $CFBB
VM_GETVERB_OBJ_HI     = $CFBC
VM_GETVERB_VERB       = $CFBD
VM_GETVERB_RESULT     = $CFBE
GETDIST_RESULT        = $19C0   ; $FF = pending; result capped $FE
                                ; (relocated 2026-07-25 from $030F: loader-blob
                                ; stomp zone $0300-$033B — see romcall.h
                                ; VM_SENTENCE_START_CMD)
GETDIST_RESULT_HI     = $0310
POS_B                 = $0235   ; x_lo/x_hi/y (resolve_getdist_pos output)
; getDist thing ids $0C12-$0C15 and the pos_a stash $03D2-$03D4 are referenced
; as literals below — existing symbols own those bytes (VM_GETDIST_THING_* in
; vm_slot_helpers.s, tmp_max_x/tmp_min_y/tmp_max_y in walkbox_asm.s, which
; save/restores them across the AABB snap precisely for this stash) and a
; second named equate would trip the build's same-address alias gate.

; ---- NPC mirrors (romcall.h / scene_click.h) ----
NPC_SLOT0_ACTOR = $02D8
NPC_SLOT1_ACTOR = $02D9
NPC1_X          = $0C00         ; int
NPC1_Y          = $0C02         ; int
NPC2_X          = $0C04         ; int
NPC2_Y          = $0C06         ; int
NPC1_WALKING    = $0C10
NPC2_WALKING    = $0C11
WS_CURRENT_BOX  = $CF7D
VM_ACTOR_CLASS  = $414D         ; romcall.h (VMSTATE): per-actor class bits
ACLASS_IGNOREBOXES = $04        ; vm/conv_actor_class.s
; Per-actor ScummVM Actor::_room mirror, 16 B indexed by actor id
; (romcall.h ACTOR_ROOM_TABLE; [0] doubles as the current_room mirror).
ACTOR_ROOM_TABLE = $CEE6

; ---- ROM call plumbing (hand-synced with rom/romcall_asm.s) ----
PARAM_X_LO = $CF00
WALK_ACTOR_ID = $DFAD           ; romcall.h: whose walk/snap box_locked serves
PARAM_X_HI = $CF01
PARAM_Y_LO = $CF02
PARAM_Y_HI = $CF03
FUNC_ID    = $CF07
RESULT     = $CF08
BANK_SCROLL          = 8
WALK_FUNC_FIND_BOX   = 6
WALK_FUNC_FIND_EGO_BOX = 16     ; stored box first (_walk_find_ego_box_impl)
WALK_FUNC_SNAP       = 9      ; quad-faithful snap (_walk_snap_impl):
                              ; ScummVM Actor::adjustXYToBeInBox

BUNDLE_RAM_BUF = $0C20          ; room bundle RAM buffer (name synced with
                                ; game_change_room.s; romcall.h BUNDLE_RAM_BUFFER)

; Unified obj_state table: {u8 state, u8 owner} stride 2, pinned $1DF4.
; owner of obj N is at $1DF5 + N*2; the invcount/findinv scans below walk a
; ZP pointer by 2 (id*2 reaches 470 > 255, so no single absolute,Y index).
; The scans start at COMPACT_ID_BASE, not 1: obj_state[1..19] is NOT object
; state — romcall.h overlays MUG_DYN_CLASS ($1DF7) and EXT_VAL ($1E01) on that
; dead span, so its "owner" bytes are mug class bits / ext values and read as
; arbitrary small owners (a grog-puzzle mug made ids 1/2 "owned by the player"
; and id 3 "owned by actor 2").
OBJ_STATE_SCAN0 = _obj_state + COMPACT_ID_BASE*2   ; &obj_state[COMPACT_ID_BASE]

.segment "CODE"

_vm_service_queries:
        jsr     svc_getstate
        jsr     svc_getactor
        jsr     svc_invcount
        jsr     svc_findinv
        jsr     svc_findobj
        jsr     _eval_classofis
        jsr     svc_getdist
        jmp     svc_getverb

; ---------------------------------------------------------------------------
svc_getstate:
        lda     VM_GETSTATE_RESULT
        cmp     #$FF
        bne     @done
        lda     VM_GETSTATE_OBJ_LO
        ora     VM_GETSTATE_OBJ_HI
        beq     @zero                   ; obj_id==0 -> state 0 (prevents hang)
        lda     VM_GETSTATE_OBJ_LO
        ldx     VM_GETSTATE_OBJ_HI
        jsr     _obj_get_state_val      ; A = state
        jmp     @sto
@zero:  lda     #0
@sto:   sta     VM_GETSTATE_RESULT
        lda     #0
        sta     VM_GETSTATE_OBJ_LO
        sta     VM_GETSTATE_OBJ_HI
@done:  rts

; ---------------------------------------------------------------------------
svc_getactor:
        lda     VM_GETACTOR_RESULT_HI
        cmp     #$FF
        bne     @rts0
        lda     VM_GETACTOR_QUERY
        beq     @rts0                   ; query==0 -> stays pending (C behavior)
        lda     VM_GETACTOR_ID
        bne     @go                     ; actor==0 -> stays pending
@rts0:  rts
@go:    ; SCUMM's putActor is synchronous: a getActorX in the same script chain
        ; reads the new position.  Here putActor queues, so land the queue
        ; first.  Room 65's LS_202 captures its ladder x this way; it read the
        ; x of the room the ego came from and climbed off-screen, dragging the
        ; follow camera along.
        jsr     _drain_putact_and_put
        ; v4 getActorX/Y on an OBJECT (id >= 16, or a high byte -- the VM arm
        ; passes it in RESULT_LO): ScummVM getObjX/getObjY, the object's walk
        ; point.  MI1's SC_131 flies the ego between the map points this way
        ; (objects 870-872 in room 85); they read back 0 and every flight was
        ; skipped.  Scan current_room_objects ($CF18, 11-byte entries, id 0
        ; ends): walk_x at +8/9, walk_y at +10.  Not found: 0.
        lda     VM_GETACTOR_QUERY
        cmp     #3
        bcs     @notobj
        lda     VM_GETACTOR_RESULT_LO   ; id hi
        bne     @obj
        lda     VM_GETACTOR_ID
        cmp     #16
        bcc     @notobj
@obj:   lda     $CF18
        sta     ptr1
        lda     $CF19
        sta     ptr1+1
        ora     ptr1
        beq     @onone
@oscan: ldy     #0
        lda     (ptr1),y
        iny
        ora     (ptr1),y
        beq     @onone
        dey
        lda     (ptr1),y
        cmp     VM_GETACTOR_ID
        bne     @onext
        iny
        lda     (ptr1),y
        cmp     VM_GETACTOR_RESULT_LO
        beq     @ohit
@onext: clc
        lda     ptr1
        adc     #11
        sta     ptr1
        bcc     @oscan
        inc     ptr1+1
        bne     @oscan                  ; (always)
@ohit:  ldy     #10                     ; walk_y (u8)
        ldx     #0
        lda     VM_GETACTOR_QUERY
        cmp     #2
        beq     :+
        ldy     #9                      ; walk_x hi
        lda     (ptr1),y
        tax
        dey                             ; walk_x lo
:       lda     (ptr1),y
        jmp     @store
@onone: lda     #0
        tax
        jmp     @store
@notobj:
        lda     VM_GETACTOR_QUERY
        cmp     #3
        bne     :+
        jmp     @room
:       cmp     #4
        bne     :+
        jmp     @box
:       cmp     #5
        bne     :+
        jmp     @moving
:       cmp     #6
        bne     :+
        jmp     @costume
:       cmp     #7
        bne     :+
        jmp     @facing
:       cmp     #8
        bne     :+
        ; --- query 8: getActorElevation ---
        ; ScummVM Actor::_elevation, kept per actor in ACTOR_ELEV_LO/HI
        ; (romcall.h) by the VM's ActorOps Elevation arm.  Under the KERNAL,
        ; so only MAIN can read it — which is why this query exists at all.
        ; The VM tags it onto getActorFacing's literal opcode (vm_getactor.s).
        ldy     VM_GETACTOR_ID
        lda     ACTOR_ELEV_LO,y
        ldx     ACTOR_ELEV_HI,y
        jmp     @store
:
        ; --- query 1 (X) / 2 (Y): position ---
        lda     VM_GETACTOR_ID
        EGO_CMP
        bne     @npcpos
        lda     VM_GETACTOR_QUERY
        cmp     #1
        bne     @egoy
        lda     _actor_x
        ldx     _actor_x+1
        jmp     @store
@egoy:  lda     _actor_y
        ldx     _actor_y+1
        jmp     @store
@npcpos:                                ; A = actor id
        cmp     NPC_SLOT0_ACTOR
        bne     @try1
        lda     VM_GETACTOR_QUERY
        cmp     #1
        bne     @n1y
        lda     NPC1_X
        ldx     NPC1_X+1
        jmp     @store
@n1y:   lda     NPC1_Y
        ldx     NPC1_Y+1
        jmp     @store
@try1:  cmp     NPC_SLOT1_ACTOR
        bne     @apos
        lda     VM_GETACTOR_QUERY
        cmp     #1
        bne     @n2y
        lda     NPC2_X
        ldx     NPC2_X+1
        jmp     @store
@n2y:   lda     NPC2_Y
        ldx     NPC2_Y+1
        jmp     @store
@apos:  ; No slot: the actor's remembered position (ScummVM getObjX/Y read
        ; Actor::_pos whatever room it is in); 0 if it was never placed.
        tax                             ; X = actor id
        jsr     apos_get                ; game/actor_pos.s -> A/X
        jmp     @store
@zero:  lda     #0
        tax
        jmp     @store                  ; always (was beq — out of range once
                                        ; the getActorBox proximity fallback
                                        ; grew this routine)
        ; --- query 3: getActorRoom ---
        ; ScummVM getActorRoom() is just Actor::_room, which SCUMM64 mirrors per
        ; actor at ACTOR_ROOM_TABLE (romcall.h) — putActorInRoom writes it and
        ; game_change_room seeds ego's.  Read THAT, not "does this actor hold
        ; a sprite slot", which answered current_room for an actor that had
        ; been moved to a different room (room 30's storekeeper: LS_212 gates
        ; its nag on `getActorRoom(11) != VAR_ROOM` and never saw him leave).
        ; Fallback for a mirror that was never written (0): an actor bound by
        ; a bare putActor with no putActorInRoom is, by construction, in the
        ; room we are displaying — keep the old slot answer for it.
@room:  ldx     VM_GETACTOR_ID
        cpx     #16
        bcs     @zero                   ; outside the 16-entry mirror
        lda     ACTOR_ROOM_TABLE,x
        bne     @roomsto                ; mirror set -> that IS Actor::_room
        cpx     NPC_SLOT0_ACTOR         ; mirror unset -> slot fallback
        beq     @isroom
        cpx     NPC_SLOT1_ACTOR
        bne     @zero                   ; not present -> 0
@isroom:
        lda     _current_room
@roomsto:
        ldx     #0
        jmp     @store                  ; (out of branch range since @box grew)
        ; --- query 4: getActorBox ---
@box:   lda     VM_GETACTOR_ID
        EGO_CMP
        bne     @boxnpc
        lda     _actor_x                ; stored box if it holds (x,y), else find_box
        sta     PARAM_X_LO
        lda     _actor_x+1
        sta     PARAM_X_HI
        lda     _actor_y
        sta     PARAM_Y_LO
        lda     _actor_y+1
        sta     PARAM_Y_HI
        lda     #WALK_FUNC_FIND_EGO_BOX
        ldx     #BANK_SCROLL
        jsr     do_rom_call
        lda     RESULT
        cmp     #255
        bne     @boxok
        ; Containment failed — so answer with a BOX rather than a non-box.
        ;
        ; ScummVM never recomputes here: o5_getActorWalkBox returns the STORED
        ; Actor::_walkbox, which putActor/adjustActorPos set through
        ; adjustXYToBeInBox — a PROXIMITY pick (getClosestPtOnBox) that always
        ; yields a real box.  SCUMM64 has no such per-actor field and derived the
        ; answer by strict containment, falling back to WS_CURRENT_BOX; the room
        ; load resets that to NO_BOX (walker init), so the query handed scripts
        ; **255**.  Every `getActorWalkBox(a) > N` test then misreads it: room
        ; 2's map picks boat vs walking mode with `> 8`, and 255 is "in the
        ; water".  Same class as any other threshold compare on this opcode.
        ;
        ; Containment failing is not a corner case: MI1's own BX resource winds
        ; room 2's box 11 (ul=(316,87) ur=(247,87) lr=(181,166) ll=(316,166))
        ; opposite to the other twelve, and SCUMM's v<=5 test is four ONE-SIDED
        ; compareSlope checks, so no point is ever inside it — not even its own
        ; centre — and it covers the right-hand side of that map.
        ;
        ; MEASURED SCOPE (A/B against the pre-change binary, room 2): this does
        ; NOT change room 2's boat/walking outcome, because 255 and the correct
        ; answer 11 both exceed 8.  The mode there is a function of where the
        ; transition puts the ego, not of this lookup — see the still-open map
        ; arrival-coordinate bug.  What changes is that scripts stop being told
        ; the ego is in box 255.
        ;
        ; Resolve by proximity like ScummVM: the quad snap already scores every
        ; unlocked box with the same closest-point metric and now leaves the
        ; winner in RESULT.  PARAM_X/PARAM_Y still hold the actor position
        ; (find_box only reads them), so no restaging is needed.
        lda     #WALK_FUNC_SNAP
        ldx     #BANK_SCROLL
        jsr     do_rom_call
        lda     RESULT
        cmp     #255
        bne     @boxok                  ; proximity answer
@boxnpc:
        ; An NPC holding a sprite slot answers its slot's stored box
        ; (NPC_BOX, game/npc_box.s), refreshed on the spot.  WS_CURRENT_BOX —
        ; the box of whichever walker slot was loaded last, often the ego's —
        ; is still the answer for a slotless actor and for the ego's
        ; no-walkdata last resort.  NOT covered yet: a putActor still in the
        ; PUTACT queue (this query runs inside the VM tick, before the drain),
        ; which is how room 18's LS_201 probes a clicked point with actor 11.
        lda     VM_GETACTOR_ID
        ldx     #0
        cmp     NPC_SLOT0_ACTOR
        beq     @boxslot
        inx
        cmp     NPC_SLOT1_ACTOR
        bne     @boxws
@boxslot:
        txa
        jsr     npc_box_slot            ; A = slot -> A = its box
        jmp     @boxok
@boxws: lda     WS_CURRENT_BOX
@boxok: ldx     #0
        beq     @store                  ; always
        ; --- query 5: getActorMoving ---
@moving:
        lda     VM_GETACTOR_ID
        EGO_CMP
        bne     @mv0
        lda     _walking
        jmp     @mvnorm
@mv0:   cmp     NPC_SLOT0_ACTOR         ; A = actor id (nonzero, so a match
        bne     @mv1                    ; implies the slot is nonzero too)
        lda     NPC1_WALKING
        jmp     @mvnorm
@mv1:   cmp     NPC_SLOT1_ACTOR
        beq     :+                      ; (long-branch form: @zero is now out
        jmp     @zero                   ;  of range — untracked = stopped)
:       lda     NPC2_WALKING
@mvnorm:
        bne     :+                      ; not walking -> 0 (long-branch form)
        jmp     @zero
:
        lda     #1
        ldx     #0
        ; fall through to @store
@store: sta     VM_GETACTOR_RESULT_LO
        stx     VM_GETACTOR_RESULT_HI   ; releases the VM wait
        lda     #0
        sta     VM_GETACTOR_QUERY
@done:  rts

        ; --- query 6: getActorCostume ---
        ; ScummVM getActorCostume() is Actor::_costume.  SCUMM64 keeps the ego's
        ; in _ego_costume and every other actor's in the per-actor table the
        ; NPC renderer reads (ACTOR_COSTUME_BASE, romcall.h).
        ;
        ; Room 021's monkey is the forcing case: LS_201 flips it between
        ; costume 6 (on the ground) and 74 (up the tree), and LS_204 will only
        ; accept a GIVE while it reads 6 — "Not until he comes down."
@costume:
        lda     VM_GETACTOR_ID
        EGO_CMP
        bne     @co_npc
        lda     _ego_costume
        cmp     #$FF                    ; setCostume(0) is stored as $FF
        bne     :+
        lda     #0
:       tay                             ; Z from the costume
        bne     @co_sto                 ; 0 = unset -> fall through; the scan
                                        ; below then searches for actor 0,
                                        ; which no real actor matches, and
                                        ; answers 0 either way
@co_npc:
        cmp     #ACTOR_COSTUME_COUNT
        bcc     :+
        jmp     @zero                   ; no such actor -> 0
:       tax
        lda     ACTOR_COSTUME_BASE,x    ; per-actor costume (romcall.h), 0 = unset
        cmp     #ACTOR_COSTUME_NONE     ; setCostume(0) is stored as $FF so the
        bne     @co_sto                 ;   renderer can tell it from "unset";
        lda     #0                      ;   the script reads back the 0 it wrote
@co_sto:
        ldx     #0
        jmp     @store

        ; --- query 7: getActorFacing ---
        ; Answers SCUMM64's OWN facing code (game.c: 0=East, 1=West, 2=South,
        ; 3=North -- the costume-pool row index).  SCUMM's getActorFacing
        ; returns newDirToOldDir(Actor::_facing), an OLD-style direction with
        ; east and west the other way round (0=west, 1=east, 2=south,
        ; 3=north); that remap is done by the OPCODE arm in
        ; vm/vm_getactor.s, not here.
        ;
        ; WHY THE SPLIT: it keeps the remap out of MAIN, and puts the SCUMM
        ; encoding in the VM layer and leaves this servicer reporting plain
        ; engine state, which is the right side of the line -- but the two
        ; halves are a pair: change one and you must change the other.
        ;
        ; An actor holding no sprite slot has no facing to report; answer 0
        ; through @zero, the same shape as the costume query.
        ;
        ;
        ; The body lives in HICODE (game/face_actor.s, svc_getactor_facing):
        ; it first applies a faceActor still pending for the queried actor.
        ; SCUMM's faceActor is synchronous; SCUMM64's waits in a mailbox for the
        ; main loop, and a script doing faceActor + WaitForActor +
        ; getActorFacing (MI1's navigator head, LS_207) read the facing before
        ; any main-loop path had drained it.  This arm reaches HICODE only
        ; through MAINCALL or the main loop, both with $01=$35.
@facing:
        jmp     _svc_getactor_facing

; ---------------------------------------------------------------------------
svc_invcount:
        lda     VM_GETINVCOUNT_RESULT
        cmp     #$FF
        bne     @done
        lda     VM_GETINVCOUNT_ACTOR
        beq     @done                   ; actor==0 -> stays pending (C behavior)
        EGO_CMP
        bne     @scan
        lda     _inv_count              ; player -> inv_count directly
        jmp     @sto
@scan:  sta     tmp1                    ; actor to match (leaf loop: ZP safe)
        ldx     #0                      ; count
        lda     #<OBJ_STATE_SCAN0       ; ptr = &obj_state[COMPACT_ID_BASE]
        sta     ptr1
        lda     #>OBJ_STATE_SCAN0
        sta     ptr1+1
        lda     #COMPACT_ID_BASE
        sta     tmp2                    ; id = COMPACT_ID_BASE
@cl:    ldy     #1
        lda     (ptr1),y                ; .owner
        cmp     tmp1
        bne     @cn
        inx
@cn:    lda     ptr1                    ; ptr += 2
        clc
        adc     #2
        sta     ptr1
        bcc     @ci
        inc     ptr1+1
@ci:    inc     tmp2
        lda     tmp2
        cmp     #MAX_OBJECTS
        bcc     @cl
        txa
@sto:   sta     VM_GETINVCOUNT_RESULT
        lda     #0
        sta     VM_GETINVCOUNT_ACTOR
@done:  rts

; ---------------------------------------------------------------------------
svc_findinv:
        lda     VM_FINDINV_RESULT
        cmp     #$FF
        bne     @done
        lda     VM_FINDINV_ACTOR
        beq     @done                   ; actor==0 -> stays pending (C behavior)
        EGO_CMP
        bne     @scan
        ldy     VM_FINDINV_INDEX        ; player: inventory[idx] if idx<count
        cpy     _inv_count
        bcs     @miss
        lda     _inventory,y
        jmp     @sto
@scan:  sta     tmp1                    ; actor to match
        lda     VM_FINDINV_INDEX
        sta     tmp2                    ; matches still to skip
        ldx     #COMPACT_ID_BASE        ; current obj id (also loop counter)
        lda     #<OBJ_STATE_SCAN0       ; ptr = &obj_state[COMPACT_ID_BASE]
        sta     ptr1
        lda     #>OBJ_STATE_SCAN0
        sta     ptr1+1
@cl:    ldy     #1
        lda     (ptr1),y                ; .owner
        cmp     tmp1
        bne     @cn
        lda     tmp2
        beq     @found                  ; Nth match -> result = id (X)
        dec     tmp2
@cn:    inx
        lda     ptr1                    ; ptr += 2
        clc
        adc     #2
        sta     ptr1
        bcc     @ci
        inc     ptr1+1
@ci:    cpx     #MAX_OBJECTS
        bcc     @cl
@miss:  lda     #0
        jmp     @sto
@found: txa
@sto:   sta     VM_FINDINV_RESULT
        lda     #0
        sta     VM_FINDINV_ACTOR
@done:  rts

; ---------------------------------------------------------------------------
svc_findobj:
        lda     VM_FINDOBJ_RESULT
        cmp     #$FF
        bne     @done
        lda     VM_FINDOBJ_X_HI         ; game_x = scumm_x >> 1 (0..319, pos.)
        lsr     a
        tax
        lda     VM_FINDOBJ_X_LO
        ror     a
        jsr     pushax                  ; arg 1: game_x (int)
        lda     VM_FINDOBJ_Y
        ldx     #0
        jsr     _obj_get_at             ; -> RoomObject* in A/X (NULL = none)
        sta     ptr1
        stx     ptr1+1
        ora     ptr1+1
        beq     @null
        ldy     #0
        lda     (ptr1),y                ; ->obj_id lo
        sta     VM_FINDOBJ_RESULT
        iny
        lda     (ptr1),y                ; ->obj_id hi
        sta     VM_FINDOBJ_RESULT_HI
        rts
@null:  lda     #0
        sta     VM_FINDOBJ_RESULT
        sta     VM_FINDOBJ_RESULT_HI
@done:  rts

; ---------------------------------------------------------------------------
; svc_actorfrompos — ScummVM o5_actorFromPos / getActorFromPos (actor.cpp).
; "Which actor is drawn at this screen position", the counterpart to
; svc_findobj.  MAINCALL-ONLY (MAINCALL_IDX_ACTORFROMPOS): it is deliberately
; NOT in _vm_service_queries' round-robin, so it needs no 0xFF pending
; protocol and computes unconditionally.
;
; In:  VM_FINDOBJ_X_LO/HI = x, SCUMM full-res 0..319 (as findObj takes it)
;      VM_FINDOBJ_Y       = y, u8
;      (the FINDOBJ mailbox is borrowed as scratch — see the OP_ACTORFROMPOS_V
;       comment in vm_rom.c for why that cannot collide)
; Out: VM_FINDOBJ_RESULT = actor id, or 0 for none.  RESULT_HI = 0.
;
; Reading _actor_x/_actor_y at $E2xx is safe here: the MAINCALL trampoline
; sets $01 = $35 (KERNAL out, RAM at $E000) before dispatching, the same
; steady state MAIN runs in.
;
; DIVERGENCE, deliberate and NOT yet complete: ScummVM walks every actor and
; skips class-24 ones.  This answers from the two NPC sprite slots, which is
; what _actor_get_at knows about — enough for every real use (room 002's
; LS_203 asks "did the click land on the monkey, actor 2"; SC_023 asks which
; PERSON is under the cursor).
;
; NOT COVERED: the EGO.  LS_203 has a second arm, `else if (Local[2] ==
; VAR_EGO) { if (getDist(2, VAR_EGO) < 4) ... }` — click yourself while the
; monkey is already next to you — which stays dead.  The test is written and
; measured at 36 bytes of MAIN (feet row within 40 rows, probe x within
; [actor_x - HALF_W, actor_x + HALF_W), answer VAR_EGO_ADDR), left out for
; space.  It is a redundant convenience arm: the primary `Local[2] == 2` path
; reaches room 021 on its own.
svc_actorfrompos:
        jsr     @afp_probe              ; A/X = the probe x (see below)
        jsr     pushax                  ; arg 1: game_x (int)
        lda     VM_FINDOBJ_Y
        ldx     #0
        jsr     _actor_get_at           ; A = 0, or actor_id + 100
        cmp     #0                      ; MUST test A explicitly: the callee
                                        ;   exits `ldx #0 / rts` (the cc65
                                        ;   u8-return convention), so the Z it
                                        ;   returns with is X's, not A's — a
                                        ;   bare `beq` here read as "always
                                        ;   taken" and stored id+100.  Same
                                        ;   trap as the cross-room startObject
                                        ;   bug.
        beq     @afp_sto                ; nothing there -> 0
        sec
        sbc     #100
@afp_sto:
        sta     VM_FINDOBJ_RESULT
        rts                             ; RESULT_HI left alone: the caller
                                        ; zeroes the pushed value's high byte,
                                        ; and svc_findobj rewrites both bytes
                                        ; on every one of its own paths.

; Probe x = (SCUMM x >> 1) + ACTOR_HALF_W.  The halving is the view's 160-vs-320
; scale (svc_findobj does the same).  The +HALF_W re-centres the box:
; _actor_get_at measures `probe - npc_x` against [0, 12), while the costume
; cell is actually drawn at npc_x - HALF_W, so without it the clickable box
; sits a whole half-sprite to the RIGHT of the sprite.  (_actor_get_at's other
; caller, the click router, still gets its historical un-centred box;
; correcting that is a click-router change, not this query's business.)
@afp_probe:
        lda     VM_FINDOBJ_X_HI
        lsr     a
        tax
        lda     VM_FINDOBJ_X_LO
        ror     a
        clc
        adc     #ACTOR_HALF_W
        bcc     :+
        inx
:       rts

; ---------------------------------------------------------------------------
svc_getdist:
        lda     GETDIST_RESULT
        cmp     #$FF
        beq     @go
        rts
@go:
        lda     $0C12                   ; thing_a id -> resolve to POS_B
        ldx     $0C13                   ; scratch, then park it at $03D2-$03D4
        jsr     _resolve_getdist_pos
        lda     POS_B
        sta     $03D2
        lda     POS_B+1
        sta     $03D3
        lda     POS_B+2
        sta     $03D4
        lda     $0C14                   ; thing_b id -> resolve to POS_B
        ldx     $0C15
        jsr     _resolve_getdist_pos    ; A = GD_* class of thing_b
        pha                             ; class again at @cheby (x rounding)
        cmp     #1                      ; GD_ROOM_OBJ? snap into a walkbox
        bne     @cheby                  ; (actors are never snapped)
        ; ...unless thing_a ignores boxes: adjustXYToBeInBox returns the point
        ; untouched for an _ignoreBoxes actor.  MI2 room 60: on the tree
        ; LS_205 sets IgnoreBoxes on the ego; the snap moved hole 670's walk
        ; point onto box 4's top edge, the reach gate read 19 >= 16, and the
        ; "I get the idea" climb said "I can't reach it".
        ldx     $0C13                   ; thing_a hi: not an actor
        bne     @gd_snap
        ldx     $0C12
        cpx     #16
        bcs     @gd_snap
        lda     VM_ACTOR_CLASS,x
        and     #ACLASS_IGNOREBOXES
        bne     @cheby
@gd_snap:
        ; Quad-faithful snap, NOT the AABB one.  ScummVM's getObjActToObjActDist
        ; measures against the object position AFTER adjustXYToBeInBox, and the
        ; ego's walker snaps its destination the same way — so the two agree and
        ; the reach gate passes once the walk completes.  The AABB variant
        ; breaks that: a point inside a box's BOUNDING box but outside the quad
        ; gets distance 0 and is handed back untouched (_walk_snap_impl's own
        ; header warns about exactly this), so the ego walks to the quad and the
        ; distance is taken to a point it can never stand on.  Room 2's beach
        ; walk point (78,149) sits 3px below box 8's lower edge inside its AABB:
        ; measured 17 against SC_002's `<= 16` gate, i.e. "I can't reach it" on
        ; an object the ego was standing next to.
        ;
        ; The snap is ADJUSTXYTOBEINBOX ON BEHALF OF thing_a (ScummVM:
        ; acta->adjustXYToBeInBox), and box_locked's kBoxPlayerOnly test asks
        ; WALK_ACTOR_ID whose snap it is.  Unstaged, it held whichever actor
        ; walked last: Loom room 9 fences the player out of box 3 ($A0) while
        ; the elders move, an elder's id let the snap keep the egg's walk point
        ; inside box 3, the ego's own walk stopped outside it, and SC_7's
        ; `getDist >= 3` dropped the object Bobbin had just selected.  Stage
        ; thing_a (0 = "the player" when it is not an actor) and put the old
        ; id back, so an NPC walk in flight keeps its own.
        lda     WALK_ACTOR_ID
        pha
        lda     $0C13                   ; thing_a hi
        bne     @gd_anon
        lda     $0C12                   ; thing_a lo: an actor id?
        cmp     #16
        bcc     @gd_aid
@gd_anon:
        lda     #0
@gd_aid:
        sta     WALK_ACTOR_ID
        lda     POS_B
        sta     PARAM_X_LO
        lda     POS_B+1
        sta     PARAM_X_HI
        lda     POS_B+2
        sta     PARAM_Y_LO
        lda     #0
        sta     PARAM_Y_HI
        lda     #WALK_FUNC_SNAP
        ldx     #BANK_SCROLL
        jsr     do_rom_call
        lda     PARAM_X_LO
        sta     POS_B
        lda     PARAM_X_HI
        sta     POS_B+1
        lda     PARAM_Y_LO
        sta     POS_B+2
        pla
        sta     WALK_ACTOR_ID
@cheby:
        ; Chebyshev distance MAX(|dx|,|dy|) capped 254 — kept verbatim from
        ; the C inline asm (ScummVM getDist() uses MAX, not Manhattan; the
        ; Manhattan version made LS_202's `dist < 2` ~5x stricter and SC_111
        ; fired once per dozen attempts).  $22/$23 = BASIC-workspace scratch.
        pla
        tay                             ; Y = GD_* class of thing_b
        ldx     #0                      ; X = 1: thing_a lies left of thing_b
        sec                             ; --- |dx| into $22 ---
        lda     $03D2                   ; pos_a x_lo
        sbc     POS_B
        sta     $22                     ; dx_lo
        lda     $03D3                   ; pos_a x_hi
        sbc     POS_B+1
        sta     $23                     ; dx_hi
        bpl     @gdx_pos
        inx
        lda     #0                      ; negate: 0 - dx
        sec
        sbc     $22
        sta     $22
        lda     #0
        sbc     $23
        sta     $23
@gdx_pos:
        ; SCUMM64 stores x at half SCUMM width (view 0..159 vs 0..319) while y is
        ; 1:1, so |dx| is doubled back into SCUMM units before the MAX.  The
        ; thresholds these results are compared against come straight from the
        ; original bytecode and are in SCUMM units; without this every getDist
        ; proximity test reads twice as generous in x as the script intends.
        ; Room 3's fort poll is the visible case: the ego returns from room 80
        ; 5 SCUMM units from the fort's walk point, which halved reads as 2 and
        ; re-satisfies `dist <= 2` the instant the map reloads.
        lda     $23                     ; |dx| >= 256 -> doubling overflows
        bne     @gdx_sat
        asl     $22                     ; |dx| * 2
        bcc     @gdx_ok
@gdx_sat:
        lda     #$FE                    ; saturate at 254
        sta     $22
@gdx_ok:
        ; A room object's walk_x was halved with the odd SCUMM unit dropped,
        ; so its true x is 2*wx or 2*wx+1 and 2*|dx| can read 1 short when
        ; thing_a is to its LEFT.  Take the larger reading: a proximity poll
        ; then never fires before the original would.  Room 57's west exit
        ; lands the ego at SCUMM 166 against the Melee bridge's 169 — 3 in
        ; the original, read 2 here, so `getDist <= 2` re-sent the ego to the
        ; troll the instant the map loaded.  Not when level (true 0 or 1: an
        ; exact `== 0` test must stay reachable), not for actors (no halved
        ; data).  $FE+1 is caught as $FF below.
        cpy     #1                      ; GD_ROOM_OBJ
        bne     @gdx_nr
        dex
        bne     @gdx_nr
        inc     $22
@gdx_nr:
        sec                             ; --- |dy| in A ---
        lda     $03D4                   ; pos_a y
        sbc     POS_B+2
        bcs     @gdy_pos
        eor     #$FF                    ; negate
        clc
        adc     #1
@gdy_pos:
        cmp     $22                     ; --- max(|dx|, |dy|) -> A ---
        bcs     @gd_done                ; |dy| >= |dx| -> keep |dy|
        lda     $22                     ; else load |dx|
@gd_done:
        cmp     #$FF                    ; reserve $FF for pending
        bne     @gd_sto
        lda     #$FE
@gd_sto:
        sta     GETDIST_RESULT
        lda     #0
        sta     GETDIST_RESULT_HI
        rts

; ---------------------------------------------------------------------------
svc_getverb:
        lda     VM_GETVERB_RESULT
        cmp     #$FF
        beq     @go
        rts
@go:    lda     BUNDLE_RAM_BUF+4        ; bundle version >= 3 has the table
        cmp     #3
        bcs     :+
        jmp     @xroom
:
        clc                             ; ptr1 = BUNDLE + obj-script table off
        lda     BUNDLE_RAM_BUF+31
        adc     #<BUNDLE_RAM_BUF
        sta     ptr1
        lda     BUNDLE_RAM_BUF+32
        adc     #>BUNDLE_RAM_BUF
        sta     ptr1+1
        ldx     BUNDLE_RAM_BUF+30               ; entry count
        beq     @xroom
@scan:  ldy     #0                      ; entry: obj_lo obj_hi verb off_lo off_hi
        lda     (ptr1),y
        cmp     VM_GETVERB_OBJ_LO
        bne     @next
        iny
        lda     (ptr1),y
        cmp     VM_GETVERB_OBJ_HI
        bne     @next
        iny
        lda     (ptr1),y
        cmp     VM_GETVERB_VERB         ; exact verb match, OR...
        beq     @found
        cmp     #$FF                    ; ...the object's $FF default handler
        beq     @found                  ; (SCUMM getVerbEntryPoint semantics —
@next:  clc                             ; room-48 cable USE has only 90 + $FF)
        lda     ptr1
        adc     #5
        sta     ptr1
        bcc     :+
        inc     ptr1+1
:       dex
        bne     @scan
@xroom: ; not in this room's bundle — cross-room scan-only probe for tracked
        ; objects living elsewhere (inventory items from other rooms)
        lda     VM_GETVERB_OBJ_HI
        bne     @nf
        lda     VM_GETVERB_OBJ_LO
        beq     @nf
        cmp     #MAX_OBJECTS
        bcs     @nf
        ; static home room from the ROM obj_table (room byte dropped from RAM)
        ldx     #0
        jsr     _obj_get_initial_room   ; A = home room (0 if none)
        cmp     #0                      ; helper ends `ldx #0` -> test A, not Z
        beq     @nf
        cmp     _current_room
        beq     @nf                     ; same room -> table scan was authoritative
        pha                             ; src_room
        lda     VM_GETVERB_OBJ_LO
        sta     $CF68                   ; cross-room verb params (obj_class.s)
        lda     #0
        sta     $CF69
        lda     VM_GETVERB_VERB
        sta     $CF6D
        pla
        jsr     _lookup_room_bank       ; 0 = room not on this cart
        tay                             ; test A, NOT the jsr's Z (ldx #0 gotcha)
        beq     @nf
        lda     #$5A
        sta     $1868                   ; scan-only flag for the Bank-17 impl (moved from $3F40 2026-11-08)
        lda     #7
        sta     FUNC_ID
        lda     #17
        sta     $FB
        jsr     $0200                   ; ROM call trampoline
        lda     #0
        sta     $1868
        lda     RESULT                  ; $CF08 nonzero -> handler exists
        beq     @nf
@found: lda     #1
        bne     @sto                    ; always
@nf:    lda     #0
@sto:   sta     VM_GETVERB_RESULT
        rts
