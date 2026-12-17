; npc_walk.s — walk starts and the NPC walk step (apply_actor_speed_to_slot,
; ego_walk_kick_npcs, npc_walk_update, walk_start_ws, drain_pending_walk).
;
; The two NPC sprite slots share one code path, indexed by slot s (0/1):
;   npc_x[s] / npc_y[s]  $0C00 + 4s / $0C02 + 4s  (scene_click.h npc1_x..)
;   target x / y         $0C08 + 4s / $0C0A + 4s
;   walking              $0C10 + s
;   vm walk-active       $02D6 + s,   slot actor  $02D8 + s
;   walker slot          npc_wslot[s], facing  npc_facing[s]   (this file)
; Walker slot rule: ego -> walker 0; NPC0 -> 1 if the ego walks, else 0;
; NPC1 -> 0 if NPC0 holds 1, else 1.  Slot 0 can go to an NPC, so every ego
; walk start kicks a slot-0 NPC first (ego_walk_kick_npcs): a walker slot
; holds the walk TARGET, and the ego's start would retarget the NPC.
;
; MAIN only (CODE / DATA): never ROM-side, never an IRQ.
;
; ---- rationale ----------------------------------------------------------------
; Apply cached actor walk-speed (at ASC_BASE $CB46+actor) to a walker slot.
; Writes to working set ($CFC8/$CFC9) if wslot is the active slot,
; else to backing[wslot]+24/25 (= $CB9A/$CB9B for slot 0, $CBBA/$CBBB
; for slot 1).
;
; An actor with no cached speed (entry == 0) gets ScummVM's initActor
; default (8, 2) — it used to keep whatever the slot's PREVIOUS walker
; left there.  A walker slot is a shared resource that persists across
; rooms (rom_walk_init runs once at boot), so a stale pair made a later
; actor's walk inherit it: Stan (never given a walkSpeed) was migrated to
; slot 1 by the ego's walk one opcode later, found (0, 8) there, got a
; zero X step, parked 4 px short of his target with the walk flag still
; set, and SC_056's WAIT_NPC0_WALK never released — no greeting, no menu,
; no ship.
;
; Free walker slot 0 before ego claims it. Ego always walks on slot 0; an
; NPC still pathing there shares the slot's WalkState (waypoint/final
; target), so starting ego's walk without this would step the NPC toward
; ego's destination every tick. Must be called before every
; rom_walk_start(0, ...) for ego — the VM walk path did this inline; the
; player-click paths didn't (the NPC-teleport bug).
;
; Evicting the NPC used to mean CANCELLING its walk, which silently threw
; the movement away: "walk an NPC, then walk the ego" is a stock SCUMM
; cutscene shape (MI1's SC_060 walks Meathook in, then the ego after him),
; and the NPC froze one frame into its walk — in room 37 that parked him
; outside the camera window for the whole scene. Migrate him to slot 1
; instead, re-pathing from where he stands to his recorded target; cancel
; only when the other NPC already holds slot 1 (two walker slots is a hard
; engine limit).
;
; walk_start_ws -- start a walk, the one shape both VM walk
; requests share (this used to exist twice, here and inline in
; main()'s walkActorToObject drain, 1,070 B of MAIN between them).
;   ego (1)        walker slot 0, always; an NPC using slot 0 is kicked to
;                  slot 1 or dropped (ego_walk_kick_npcs).
;   NPC slot 0     walker slot 1 if the ego is walking, else 0.
;   NPC slot 1     walker slot 1; slot 0 only if NPC0 holds slot 1 -- but
;                  NEVER while the ego is walking: the ego owns slot 0 for
;                  its whole walk, and starting an NPC there would hijack
;                  the ego's WalkState mid-walk (forest maze fireflies = both
;                  NPCs walking while the ego walks; the ego teleported after
;                  the firefly, the reverse of the NPC-shadows-ego bug).
;                  Kick NPC0 off slot 1 instead.
;   no slot        land_slotless: the walk lands at once (actor_pos.s
;                  apos_put -- ScummVM's not-in-room startWalkActor;
;                  dropping it left the actor's getActorX/Y frozen for any
;                  script polling it).  walkActorTo passes 1; the
;                  walkActorToObject drain passes 0 and DROPS the walk, as
;                  it always has: landing it too made the cart-2 chain's
;                  banana-to-monkey gives (part_3_getting_to_the_big_monkey
;                  events 346/349) fail while a control build passed, so
;                  that change is not a free one -- see the backlog.
; The target is remembered per NPC so ego_walk_kick_npcs() can re-issue the
; walk on slot 1 if the ego later claims slot 0.  A pending stop for this
; actor (animate 255, vm_stop_walk_actor) is cleared: its first walk ends it
; (only NPC slots ever read the stop, so this is inert for the ego).

.include "ego_bound.inc"        ; EGO_*: the actor the ego object represents

.export _ego_walk_kick_npcs, _npc_walk_update
.export _drain_pending_walk, walk_start_ws
.export ws_wa, ws_x, ws_y, ws_land
.export push_target, apply_speed
.export _npc_wslot, _npc1_wslot, _npc2_wslot
.export _npc_facing, _npc0_facing, _npc2_facing

.import pusha, pushax
.import _rom_walk_start, _rom_walk_update, _facing_from_delta
.import _apos_put, _apos_req
.import _walking, _actor_x, _actor_y, _room_y_max

NPC1_X          = $0C00      ; npc1_x (scene_click.h); low byte must be 0
NPC_TARGET         = NPC1_X + 8
NPC_WALKING        = NPC1_X + $10
.assert <NPC1_X = 0, error, "npc_walk.s: pointers are built as #>NPC1_X : offset"
VM_NPC0_WALK_ACTIVE = $02D6
NPC_SLOT0_ACTOR    = $02D8
VM_STOP_WALK_ACTOR = $CFB1
WALK_ACTOR_ID      = $DFAD
WALK_ACTIVE        = $CF74
VM_PENDING_WALK    = $CF65
VM_WALK_X_LO       = $CF66
VM_WALK_Y_LO       = $CF68
ASC_BASE           = $CB46      ; packed walk speed per actor (gfx/actor_speed.s)
ACTIVE_WALK_SLOT     = $CFCD      ; the walker slot in the working set
WS_WORKING_SX       = $CFC8      ; working set x/y speed
WS1_SPEED          = $CBBA      ; parked walker 1 x/y speed
WS0_SPEED          = $CB9A      ; parked walker 0 x/y speed

.segment "CODE"                 ; variables: MAIN is RAM (copied whole at boot);
                                ; HIRAM (BSS) and HITAIL (DATA) are the full regions
_npc_wslot:
_npc1_wslot:    .byte 1
_npc2_wslot:    .byte 1
_npc_facing:                    ; 0=E 1=W 2=S 3=N; boot default south
_npc0_facing:   .byte 2
_npc2_facing:   .byte 2
.if GAME_XNPC
                .byte 2, 2      ; the painted extra NPCs (npc_extra.s)
.import xn_swap_in, xn_walk_start, xn_walk_step
.endif

.segment "CODE"                 ; variables: MAIN is RAM (copied whole at boot);
                                ; HIRAM (BSS) and HITAIL (DATA) are the full regions
ws_wa:          .res 1, 0          ; walk_start_ws arguments
ws_x:           .res 2, 0
ws_y:           .res 2, 0
ws_land:        .res 1, 0          ; slotless actor: 1 = land at the target
slot:           .res 1, 0          ; s
slot4:          .res 1, 0          ; 4s
old_x:          .res 2, 0
old_y:          .res 2, 0
off:            .res 1, 0          ; npc_walk_start: block offset of the target
walker:         .res 1, 0          ; other_on: the walker asked about

.segment "CODE"

; Y = offset into the $0C00 block: push the int there.
push_npc:
        lda NPC1_X+1,y
        tax
        lda NPC1_X,y
        jmp pushax

; X = s: slot = s, slot4 = 4s.
set_slot:
        stx slot
        txa
        asl a
        asl a
        sta slot4
        rts

; A = actor, Y = walker slot: the actor's cached walk speed -> that walker.
; Actors 1..15 only; packed 0 = (sx 8, sy 2), a 0 nibble = 16.
apply_speed:
        sta WALK_ACTOR_ID
        tax
        dex
        cpx #15
        bcs @r
        lda ASC_BASE+1,x
        bne :+
        lda #$28
:       tax
        lsr a
        lsr a
        lsr a
        lsr a
        bne :+
        lda #16
:       pha                     ; sy
        txa
        and #$0F
        bne :+
        lda #16
:       tax                     ; sx
        cpy ACTIVE_WALK_SLOT
        beq @cur
.if GAME_XNPC
        cpy #2                  ; walkers 2/3: npc_extra.s, VMSTATE backing
        bcs @xn
.endif
        tya
        beq @s0
        stx WS1_SPEED
        pla
        sta WS1_SPEED+1
        rts
@s0:    stx WS0_SPEED
        pla
        sta WS0_SPEED+1
        rts
@cur:   stx WS_WORKING_SX
        pla
        sta WS_WORKING_SX+1
@r:     rts
.if GAME_XNPC
@xn:    beq @x2                 ; Y = 2 (from the cpy #2)
        stx VM_XN_WS+26+24
        pla
        sta VM_XN_WS+26+25
        rts
@x2:    stx VM_XN_WS+24
        pla
        sta VM_XN_WS+25
        rts
.endif

; rom_walk_start(A = walker, x, y, &npc_x[slot], &npc_y[slot]) with x/y the
; ints at block offsets Y and Y+2.  rom_walk_start only READS the position.
npc_walk_start:
        sty off                 ; pusha / pushax clobber Y
        jsr pusha
        ldy off
        jsr push_npc
        ldy off
        iny
        iny
        jsr push_npc
        lda slot4
        ldx #>NPC1_X
        jsr pushax
        lda slot4
        ora #2
        ldx #>NPC1_X
        jmp _rom_walk_start

; X = s, A = walker: C=1 if the OTHER slot walks on that walker.  X, Y kept.
other_on:
        sta walker
        txa
        eor #1
        tax
        lda NPC_WALKING,x
        beq @no
        lda _npc_wslot,x
        cmp walker
        bne @no
        sec
        .byte $24               ; bit zp: skip the clc
@no:    clc
        txa
        eor #1
        tax
        rts

; X = s, A = walker: stop the OTHER slot's walk if it holds that walker.
drop_other_on:
        jsr other_on
        bcc @r
        txa
        eor #1
        tax
        lda #0
        sta NPC_WALKING,x
        sta VM_NPC0_WALK_ACTIVE,x
@r:     rts

; ---------------------------------------------------------------------------
; void ego_walk_kick_npcs(void) — move a walking NPC off walker 0 (re-issue
; its walk on walker 1), or stop it when the other NPC holds walker 1; then
; the ego's speed -> walker 0 and walk_actor_id = 0 ("the player").
_ego_walk_kick_npcs:
        ldx #0
@lp:    jsr set_slot
        lda NPC_WALKING,x
        beq @next
        lda _npc_wslot,x
        bne @next
        lda #1                  ; other NPC on walker 1: stop this one
        jsr other_on
        bcc @rewalk
        ldx slot
        lda #0
        sta NPC_WALKING,x
        sta VM_NPC0_WALK_ACTIVE,x
        beq @next               ; always
@rewalk:
        ldx slot
        lda #1
        sta _npc_wslot,x
        lda NPC_SLOT0_ACTOR,x
        ldy #1                  ; walker 1
        jsr apply_speed
        lda slot4
        ora #<(NPC_TARGET - NPC1_X)
        tay
        lda #1
        jsr npc_walk_start
@next:  ldx slot
        inx
        cpx #2
        bcc @lp
        EGO_LDA
        ldy #0
        jsr apply_speed
        lda #0
        sta WALK_ACTOR_ID
        rts

; ---------------------------------------------------------------------------
; void npc_walk_update(void) — honour a stop request, then step each slot's
; walk and turn its sprite to the direction of travel.
_npc_walk_update:
        lda VM_STOP_WALK_ACTOR
        beq @slots
        EGO_CMP
        bne @npc_stop
        lda #0
        sta _walking
        sta VM_STOP_WALK_ACTOR
        beq @slots              ; always
@npc_stop:
        ldx #0
        cmp NPC_SLOT0_ACTOR
        beq :+
        inx
        cmp NPC_SLOT0_ACTOR+1
        bne @slots
:       lda #0
        sta NPC_WALKING,x
@slots: ldx #0
@lp:    jsr set_slot
        lda NPC_SLOT0_ACTOR,x
        beq @next
        lda NPC_WALKING,x
        beq @idle
        jsr npc_step
        jmp @next
@idle:  lda VM_NPC0_WALK_ACTIVE,x
        beq @next
        lda VM_STOP_WALK_ACTOR
        cmp NPC_SLOT0_ACTOR,x
        beq @next
        lda #0
        sta VM_NPC0_WALK_ACTIVE,x
@next:  ldx slot
        inx
        cpx #2
        bcc @lp
.if GAME_XNPC
        jmp xn_walk_step        ; the painted extra NPCs' own walks
.else
        rts
.endif

; X = s: one step of the slot's walk; the sprite turns to the direction of
; travel; the walk ends when the walker arrives.
npc_step:
        ldy slot4
        ldx #0
:       lda NPC1_X,y            ; old_x, old_y = the position before the step
        sta old_x,x
        iny
        inx
        cpx #4
        bne :-
        ldx slot                ; still = rom_walk_update(wslot, &x, &y)
        lda _npc_wslot,x
        jsr pusha
        lda slot4
        ldx #>NPC1_X
        jsr pushax
        lda slot4
        ora #2
        ldx #>NPC1_X
        jsr _rom_walk_update
        pha                     ; still
        ldy #0                  ; facing_from_delta(x - old_x, y - old_y)
        jsr delta
        jsr pushax
        ldy #2
        jsr delta
        jsr _facing_from_delta
        ldx slot
        cmp #$FF
        beq :+
        sta _npc_facing,x
:       pla
        bne @r
        sta NPC_WALKING,x
        sta VM_NPC0_WALK_ACTIVE,x
@r:     rts

; Y = 0 (x) / 2 (y): A/X = that coordinate of the slot minus its old value.
delta:
        sty off
        tya
        ora slot4
        tay
        ldx off
        lda NPC1_X,y
        sec
        sbc old_x,x
        pha
        lda NPC1_X+1,y
        sbc old_x+1,x
        tax
        pla
        rts
.assert old_y = old_x + 2, error, "npc_walk.s: old_x/old_y must be contiguous"

; ---------------------------------------------------------------------------
; void drain_pending_walk(void) — the VM's queued walk (OP_WALK mailbox).
; Two callers: the main loop once a pass (after the walkActorToObject drain),
; and OP_WALK itself via MAINCALL vector 7 (obj_class.s svc_mc7) when the
; mailbox still holds another actor's walk.  The second replaced a busy-retry
; that re-ran the opcode next tick and re-read its operands from scratch
; globals other scripts had since rewritten (room 209's fireflies: the ego
; walked to their targets).  ScummVM starts the walk inside the opcode too.
_drain_pending_walk:
        lda VM_PENDING_WALK
        beq @r
        sta ws_wa
        ldx #3
:       lda VM_WALK_X_LO,x      ; ws_x, ws_y (contiguous, as the mailbox)
        sta ws_x,x
        dex
        bpl :-
        lda #0
        sta VM_PENDING_WALK
        lda #1
        sta ws_land
        jmp walk_start_ws
@r:     rts
.assert ws_y = ws_x + 2, error, "npc_walk.s: ws_x/ws_y must be contiguous"

; ---------------------------------------------------------------------------
; walk_start_ws: arguments in ws_wa/ws_x/ws_y/ws_land.
; Ego -> walker 0; a slot NPC -> its walker (rule at the top); a slotless
; actor with land_slotless -> its remembered position (actor_pos.s).
walk_start_ws:
        lda ws_wa
        cmp VM_STOP_WALK_ACTOR
        bne :+
        lda #0
        sta VM_STOP_WALK_ACTOR
:       lda ws_wa
        EGO_CMP
        bne @npc
        ; The ego stands in 0..room_y_max: ego_sprite.s clamps actor_y there
        ; every frame.  A walk aimed outside that band (Loom room 24 LS_200,
        ; IgnoreBoxes on, walkActorTo(1,x,148): Bobbin steps off the bottom
        ; of the 144-row view) was pulled back each frame and never arrived,
        ; so its WaitForActor and the cutscene around it hung.  Aim the walk
        ; at the nearest row the ego can stand on instead.  (A box-obeying
        ; walk was already snapped into a box, which lies inside the band.)
        lda ws_y+1
        bmi @y0
        bne @ymax
        lda _room_y_max
        cmp ws_y
        bcs @y_ok
@ymax:  lda _room_y_max
        .byte $2C               ; bit abs: skip the lda #0
@y0:    lda #0
        sta ws_y
        lda #0
        sta ws_y+1
@y_ok:
        jsr _ego_walk_kick_npcs
        lda #0                  ; rom_walk_start(0, wx, wy, &actor_x, &actor_y)
        jsr push_target
        lda #<_actor_x
        ldx #>_actor_x
        jsr pushax
        lda #<_actor_y
        ldx #>_actor_y
        jsr _rom_walk_start
        lda WALK_ACTIVE
        sta _walking
        rts
@npc:   ldx #0
        cmp NPC_SLOT0_ACTOR
        beq @slot0
        inx
        cmp NPC_SLOT0_ACTOR+1
        beq @slot1
.if GAME_XNPC
        jsr xn_swap_in          ; painted: trade places with a slot actor that
        bcs @slotless           ;   stands still, C=0: X = its slot now
        lda ws_wa
        cpx #0
        beq @slot0
        bne @slot1              ; always
@slotless:
        jsr xn_walk_start       ; painted IgnoreBoxes actor: its own walker
        bcs :+
        rts
:
.endif
        lda ws_land             ; slotless
        bne :+
        rts
:
        lda ws_x
        sta _apos_req
        lda ws_x+1
        sta _apos_req+1
        lda ws_y
        sta _apos_req+2
        lda ws_wa
        jmp _apos_put
@slot0: ldy _walking            ; walker = ego walking ? 1 : 0
        beq @have
        ldy #1
        bne @have               ; always
@slot1: ldy #1                  ; walker = (!ego walking && NPC0 on 1) ? 0 : 1
        lda _walking
        bne @have
        lda #1
        jsr other_on
        bcc @have
        dey
@have:  jsr set_slot            ; X = s
        tya
        sta _npc_wslot,x
        ldy slot4               ; target, remembered for ego_walk_kick_npcs
        lda ws_x
        sta NPC_TARGET,y
        lda ws_x+1
        sta NPC_TARGET+1,y
        lda ws_y
        sta NPC_TARGET+2,y
        lda ws_y+1
        sta NPC_TARGET+3,y
        lda _npc_wslot,x
        jsr drop_other_on       ; the other NPC on this walker stops
        ldx slot
        ldy _npc_wslot,x
        lda ws_wa
        jsr apply_speed
        ldx slot
        lda _npc_wslot,x
        jsr push_target
        lda slot4
        ldx #>NPC1_X
        jsr pushax
        lda slot4
        ora #2
        ldx #>NPC1_X
        jsr _rom_walk_start
        ldx slot
        lda #1
        sta NPC_WALKING,x
        sta VM_NPC0_WALK_ACTIVE,x
@r:     rts

; pusha A, then push ws_x and ws_y.
push_target:
        jsr pusha
        lda ws_x
        ldx ws_x+1
        jsr pushax
        lda ws_y
        ldx ws_y+1
        jmp pushax
