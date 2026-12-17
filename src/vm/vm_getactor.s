; vm_getactor.s — the getActorX/Y/Room/WalkBox/Moving arm.
;
; Writes the shared query mailbox ($02F7-$02FA: query, actor id, result
; lo/hi), resolves it SYNCHRONOUSLY through MAINCALL(svc_getactor), and
; pushes the answer.
;
; HISTORY, because the shape of this file only makes sense with it.  The
; mailbox holds exactly ONE request, and this arm used to park the slot in
; SLOT_WAITING and wait for vm_service_queries to answer it once per
; main-loop pass.  But a VM tick dispatches every slot before the servicer
; runs, so two scripts querying in the same tick both wrote the mailbox and
; the LAST writer won; worse, phase1 delivered the single answer to the first
; waiter of EACH of three wait types (WAIT_GETACTOR / WAIT_GETACTROOM /
; WAIT_GETACTWALKBOX), so a getActorX poller running beside a getActorWalkBox
; poller read a WALKBOX INDEX as an X coordinate.
;
; That was the circus-grounds camera bug: room 52 runs three per-tick pollers
; (LS_201 getActorX as the camera director, LS_202 + LS_203 getActorWalkBox).
; Entering from the right, LS_201's first read is a genuine X so it pans
; right; its next read is LS_203's walkbox index (0..18, always below the
; script's x>114 threshold), so it pans back LEFT and never sees a high X
; again — camera stuck at the left edge, follow-cam disengaged, right-hand
; exit unreachable.
;
; The fix then was arbitration: one request in flight, a second requester
; yields WITHOUT advancing its PC and re-executes next tick.  Resolving
; synchronously makes that structural instead — the channel is armed and
; consumed inside a single opcode, so there is no window in which a second
; requester can observe it in flight.  The busy-retry arm at @busy is kept as
; insurance: if some future path ever arms the channel and returns, refusing
; is right and overwriting it is how the crosstalk came back.
;
; "Busy" is exactly VM_GETACTOR_ID != 0, and this routine clears it before
; returning, so the channel is idle between opcodes.

.import maincall_sync
.export _vm_getactor_arm

.import _vm_fetch_byte, _vm_pc_advance, _vm_read_global, _vm_eval_push
.include "ego_bound.inc"        ; GAME_EGO_DYNAMIC; game_limits.inc: GAME_GETACTOR_POP
.if GAME_GETACTOR_POP
.import _vm_eval_pop
.endif

; ---- mailboxes / VM state (must match rom/romcall.h) ----
VM_CACHED_OP          = $CFE9
VM_YIELD_FLAG         = $CF58
VM_GLOBAL_IDX         = $CF5A
VM_GLOBAL_VAL_LO      = $CF5B
VM_GETACTOR_QUERY     = $02F7
VM_GETACTOR_ID        = $02F8
VM_GETACTOR_RESULT_LO = $02F9
VM_GETACTOR_RESULT_HI = $02FA
VM_GLOBAL_VAL_HI      = $CF5C

; MAINCALL (rom/romcall_asm.s): X = vector index * 2.
MAINCALL_ADDR         = $DFBE
MAINCALL_IDX_GETACTOR = 5

YIELD_YIELD        = 1          ; @busy only — see the header

; Opcodes served (bit 7 = var form: operand is a global index, 3-byte opcode)
OP_GETACTX         = $43        ; + $C3 var form
OP_GETACTY         = $44        ; + $C4 var form
OP_GETACTROOM      = $5E
OP_GETACTWALKBOX   = $61
OP_GETACTMOVING    = $75        ; + $F5 var form
OP_GETACTCOSTUME   = $56        ; + $D6 var form
OP_GETACTFACING    = $45        ; + $C5 var form
GETACTELEV_TAG     = $06        ; internal retag only, never in bytecode (see @var)

.segment "CODE"

; =============================================================================
; void vm_getactor_arm(void)
;
; Arms the getActor* channel for the opcode currently in VM_CACHED_OP, parks the
; active slot on the matching wait type and yields.  If the channel is already
; busy, yields WITHOUT advancing the PC so the opcode re-executes next tick.
; =============================================================================
_vm_getactor_arm:
        lda VM_GETACTOR_ID
        beq @free
        ; BUSY.  Unreachable in practice now — the channel is armed and
        ; consumed inside one opcode, so no second requester can observe it in
        ; flight; that was the whole point of the room-52 camera arbitration
        ; (see the header).  Kept belt-and-braces in case a future caller arms
        ; the channel and leaves it armed: yield WITHOUT advancing the PC, so
        ; the opcode re-executes next tick.
        ;
        ; Inlined here.  It used to be a `bne @busy` to a tail block
        ; at the end of the routine, which the getActorFacing remap pushed out
        ; of branch range.
        lda #YIELD_YIELD
        sta VM_YIELD_FLAG
        rts
@free:

        ; ---- query number from the opcode (var form differs only in bit 7) ----
        lda VM_CACHED_OP
        and #$7F
        ldx #1                  ; 1 = getActorX
        cmp #OP_GETACTX
        beq @setq
        inx                     ; 2 = getActorY
        cmp #OP_GETACTY
        beq @setq
        inx                     ; 3 = getActorRoom
        cmp #OP_GETACTROOM
        beq @setq
        inx                     ; 4 = getActorWalkBox
        cmp #OP_GETACTWALKBOX
        beq @setq
        inx                     ; 5 = getActorMoving
        cmp #OP_GETACTMOVING
        beq @setq
        inx                     ; 6 = getActorCostume
        cmp #OP_GETACTCOSTUME
        beq @setq
        inx                     ; 7 = getActorFacing ($45) — the only one left
@setq:  stx VM_GETACTOR_QUERY

        ; ---- actor id: operand byte at PC+1, indirected through a global
        ;      for the var forms (the converter pre-stages a local there) ----
        lda #1
        jsr _vm_fetch_byte
        ldx VM_CACHED_OP
        bmi @var
        ; Literal form: the operand IS the actor id — unless bit 7 is set,
        ; which is getActorElevation riding on getActorFacing's literal
        ; opcode ($45).  The opcode map has no unused number left (0x53/0xD3
        ; collide with ACTOROPS), and actor ids are < 16, so bit 7 of a
        ; literal actor byte is otherwise always clear.  Only the converter's
        ; get_actor_elevation emitter sets it (literal actors only — the three
        ; sites in MI1 are rooms 29 and 41).  Query 8 reads ACTOR_ELEV_LO/HI
        ; in svc_getactor.  The cached opcode is retagged to SCUMM's own
        ; getActorElevation number ($06, bit 7 clear so the PC advance below
        ; stays 2) so that @answered's facing remap does not touch the result.
.if GAME_GETACTOR_POP          ; dynamic ego, or patches.json get_actor_room_pop
        cmp #$FF                ; getActorRoom/WalkBox(Var[n]): the actor is on
        bne @notpop             ;   the eval stack
        jsr _vm_eval_pop
        lda VM_GLOBAL_VAL_LO
        jmp @store
@notpop:
.endif
        cmp #$80
        bcc @store
        and #$7F
        ldx #8
        stx VM_GETACTOR_QUERY
        ldx #GETACTELEV_TAG
        stx VM_CACHED_OP
        bne @store              ; always (tag is nonzero)
@var:   sta VM_GLOBAL_IDX
        jsr _vm_read_global
        lda VM_GLOBAL_VAL_LO
@store: sta VM_GETACTOR_ID

        ; ---- past the opcode: 2 bytes literal, 3 bytes var ----
        lda VM_CACHED_OP
        asl a                   ; var-form bit 7 -> carry
        lda #2
        adc #0
        jsr _vm_pc_advance

        ; ---- resolve SYNCHRONOUSLY and push the answer ----
        ; This used to park the slot
        ; on one of three wait types and wait a frame for phase1 to deliver.
        lda #0                  ; the id's high byte for svc_getactor's object
        ldx VM_CACHED_OP        ;   path (v4 getActorX/Y on an object id):
        bpl :+                  ;   a var operand's VAL_HI, else 0
        lda VM_GLOBAL_VAL_HI
:       sta VM_GETACTOR_RESULT_LO
        lda #$FF
        sta VM_GETACTOR_RESULT_HI       ; mark pending for svc_getactor's gate
        ldx #MAINCALL_IDX_GETACTOR * 2
        jsr maincall_sync       ; the shared VM->MAIN door; see
                                ; maincall_sync in vm_slot_helpers.s for why
                                ; it no longer invalidates the window.

        ; "Answered" is QUERY==0 — svc_getactor clears it when it stores.
        ; Do NOT test RESULT_HI for $FF: getActorX/Y return a SIGNED coord
        ; whose high byte is legitimately $FF for any actor at x/y in
        ; [-256,-1], which is the off-screen-actor freeze that hung the
        ; sword-training fight (memory/project_getactor_negative_coord_hang).
        lda VM_GETACTOR_QUERY
        beq @answered
        ; Unanswered — svc_getactor declines actor id 0.  Push 0 rather than
        ; the pending sentinel; the old code parked such a slot forever.
        lda #0
        sta VM_GETACTOR_RESULT_LO
        sta VM_GETACTOR_RESULT_HI
@answered:
        ; ---- getActorFacing: engine code -> SCUMM old-style direction ----
        ; ScummVM's o5_getActorFacing returns newDirToOldDir(Actor::_facing),
        ; i.e. 0=west, 1=east, 2=south, 3=north.  svc_getactor answers SCUMM64's
        ; OWN facing code (ego_facing / npcN_facing: 0=East, 1=West, 2=South, 3=North -- the
        ; costume-pool row index), so east and west are swapped and south and
        ; north agree: flip bit 0 for codes below 2.
        ;
        ; The remap is HERE and not in svc_getactor because the SCUMM
        ; encoding belongs to the VM layer.  The two halves are a pair --
        ; change one and you must change the other.
        ldx VM_CACHED_OP
        lda VM_GETACTOR_RESULT_LO
        cpx #OP_GETACTFACING
        beq @facing
        cpx #OP_GETACTFACING | $80
        bne @store_lo
@facing:
        cmp #2                  ; 2/3 (south/north) mean the same in both
        bcs @store_lo
        eor #1                  ; 0 (E) <-> 1 (W)
@store_lo:
        sta VM_GLOBAL_VAL_LO
        lda VM_GETACTOR_RESULT_HI
        sta VM_GLOBAL_VAL_HI
        jsr _vm_eval_push
        lda #0
        sta VM_GETACTOR_ID              ; channel idle again
        rts                             ; no yield: the answer is already on
                                        ; the eval stack

