; cam_gate.s — camera/scroll pipeline change-gate
;
; The main loop's per-iteration camera block: bounds guard, effective_x select, dead-zone,
; clamp, coarse-scroll predict, rom_scroll_update, Var[2] mirror,
; settled-cam mirror, pan-complete check.  All of it is 16-bit cc65
; int math — the "pushwysp <- _main" helper band, 8-12% of idle-bar
; time when profiled.  Every statement in the block is idempotent when
; its inputs are unchanged and the scroll mailbox is idle, so the main
; loop gates the whole block on this check.
;
; Inputs compared against a shadow copy:
;   $025A-$0261  pan target / panning / min / max / follow (8, contiguous)
;   _actor_x     (2)  — dead-zone + follow source
;   $CFEA/EB     scroll_x (2) — nonzero glide keeps the gate open
;   _room_width  (2)
;   $CFED        scroll_enabled (1)
; plus scroll_result2 ($CF09): nonzero = a column load is mid-flight →
; always dirty.  rom_scroll_update clears it on every call (including
; no-move), so a settled camera holds it at 0 and the gate can close.
;
; $D016 note: the block's rom_scroll_update also rewrites VIC_CTRL2
; per-frame, but switch_to_bitmap() (obj_class.s) re-asserts $D016
; every main-loop iteration regardless, so skipping the scroll-side
; write is safe.
;
; _cam_gate_force (DATA byte, in game.lbl): POKE nonzero to force the
; block to run every iteration — the live A/B toggle for measurements.

.export _cam_gate_dirty
.import _actor_x, _room_width
.include "ego_bound.inc"
; The x the camera follows: the ego's, or (dynamic ego) the followed actor's,
; refreshed at the top of every cam_gate_dirty (cam_follow_x).
.if GAME_EGO_DYNAMIC
.export cam_follow_x, cam_x
.import apos_xy                 ; game/actor_pos.s
.define CAM_X cam_x
.else
.define CAM_X _actor_x
.endif
.export _cam_gate_force

; Same names as rom/romcall.h — the collision checker treats a renamed
; equate at the same address as an alias.
VM_CAMERA_TARGET_X_LO = $025A   ; ..$0261: target lo/hi, panning,
                                ;  min lo/hi, max lo/hi, follow
VM_CAMERA_TARGET_X_HI = $025B
VM_CAMERA_PANNING     = $025C
CAM_REGS_LEN   = 8
SCROLL_X       = $CFEA          ; u16
SCROLL_ENABLED = $CFED
SCROLL_RESULT2 = $CF09
VM_CAMERA_ENGAGE = $416F        ; OP_FOLLOWCAM handshake: forces one run
VM_CAMERA_BUSY   = $4170        ; WAIT_CAMERA flag; cleared with PANNING

.if GAME_EGO_DYNAMIC
NPC_SLOT0_ACTOR = $02D8
NPC_SLOT1_ACTOR = $02D9
NPC1_X          = $0C00         ; slot 0 x lo/hi; slot 1 at +4
.segment "CODE"
cam_x:  .word 0
; cam_x = the x of the actor VM_CAMERA_FOLLOW names: the ego object's for the
; bound actor (or no follow), else its sprite slot's or remembered position.
cam_follow_x:
        ldx $0261               ; VM_CAMERA_FOLLOW
        beq @ego
        cpx VM_EGO_BOUND
        beq @ego
        ldy #0
        cpx NPC_SLOT0_ACTOR
        beq @slot
        ldy #4
        cpx NPC_SLOT1_ACTOR
        beq @slot
        jsr apos_xy             ; A = x lo, Y = x hi; C=1: never placed
        bcs @ego
        sta cam_x
        sty cam_x+1
        rts
@slot:  lda NPC1_X+1,y
        bmi @ego                ; parked at -100: not placed yet
        sta cam_x+1
        lda NPC1_X,y
        sta cam_x
        rts
@ego:   lda _actor_x
        sta cam_x
        lda _actor_x+1
        sta cam_x+1
        rts
.endif

.segment "DATA"          ; DATA, not BSSRAM, to spare BSS; zero-init is
shadow:          .res 15 ; fine, the first compare is dirty either way.
_cam_gate_force: .byte 0

.segment "CODE"

; u8 __fastcall__ cam_gate_dirty(void) — 1 = inputs changed (shadow
; refreshed) or a run is forced/mid-flight; 0 = camera settled, skip.
_cam_gate_dirty:
.if GAME_EGO_DYNAMIC
        jsr cam_follow_x
.endif
        lda _cam_gate_force
        ora SCROLL_RESULT2
        ora VM_CAMERA_ENGAGE    ; a fresh followCamera must run the block once
        beq @gate
        jmp @dirty_noshadow
@gate:
        ; Eager pan-complete, same exact test as the C block's check:
        ; camera-owner scripts (bar LS_201) re-issue PANCAMERA to the
        ; current position EVERY tick, so PANNING toggles 1->0 through
        ; the block and the gate would never close.  When the camera is
        ; already at the target, clearing PANNING here reproduces the
        ; block's only state change for a no-op pan, so the block can be
        ; skipped exactly.  A real pan (camera not yet on target) leaves
        ; PANNING armed and the compare below reports dirty.
        lda VM_CAMERA_PANNING
        beq @nopan
        lda SCROLL_X            ; center = scroll_x + 80
        clc
        adc #80
        tay
        lda SCROLL_X+1
        adc #0
        tax
        tya                     ; center == target?
        cmp VM_CAMERA_TARGET_X_LO
        bne @nopan
        cpx VM_CAMERA_TARGET_X_HI
        bne @nopan
        lda #0
        sta VM_CAMERA_PANNING
        sta VM_CAMERA_BUSY      ; the block would recompute it as 0 (follow is off
                                ;  while panning, so the latch cannot hold it)
@nopan:
        ldx #CAM_REGS_LEN-1
@cmp:   lda VM_CAMERA_TARGET_X_LO,x
        cmp shadow,x
        bne @dirty
        dex
        bpl @cmp
        lda CAM_X
        cmp shadow+8
        bne @dirty
        lda CAM_X+1
        cmp shadow+9
        bne @dirty
        lda SCROLL_X
        cmp shadow+10
        bne @dirty
        lda SCROLL_X+1
        cmp shadow+11
        bne @dirty
        lda _room_width
        cmp shadow+12
        bne @dirty
        lda _room_width+1
        cmp shadow+13
        bne @dirty
        lda SCROLL_ENABLED
        cmp shadow+14
        bne @dirty
        lda #0
        tax
        rts

@dirty: ; refresh the whole shadow, then report dirty
        ldx #CAM_REGS_LEN-1
@cpy:   lda VM_CAMERA_TARGET_X_LO,x
        sta shadow,x
        dex
        bpl @cpy
        lda CAM_X
        sta shadow+8
        lda CAM_X+1
        sta shadow+9
        lda SCROLL_X
        sta shadow+10
        lda SCROLL_X+1
        sta shadow+11
        lda _room_width
        sta shadow+12
        lda _room_width+1
        sta shadow+13
        lda SCROLL_ENABLED
        sta shadow+14
@dirty_noshadow:
        lda #1
        ldx #0
        rts

; ============================================================================
; Follow camera, ScummVM camera.cpp semantics.
;
; ScummVM's v4/v5 moveCamera() follows the actor with a LATCH, not a
; continuous centre: the camera holds still while the followed actor sits
; inside screen strips 10..30 (camera._leftTrigger / _rightTrigger, engine
; constants from resetScumm), latches camera._movingToActor when he leaves
; them, glides one strip per frame toward his CURRENT x while latched, and
; drops the latch when the camera strip equals his strip.  Walking, he is
; dragged at the trigger edge; once he stops he is centred.  A strip is
; 8 SCUMM px = 4 game px, so t < 10 is rel < 40 and t > 30 is rel >= 124
; (rel = actor_x - scroll_x).  Until this date SCUMM64 re-centred the ego on
; every pass with a +-60 lag clamp instead.  See docs/architecture.md
; "Camera follow".
;
; State (VMSTATE, romcall.h): VM_CAMERA_MOVING = the latch, VM_CAMERA_ENGAGE
; = OP_FOLLOWCAM's "run setCameraFollows' snap check" handshake (Bank 18
; cannot read actor_x), VM_CAMERA_BUSY = WAIT_CAMERA's flag.
; ============================================================================

.export _cam_select_x, _cam_post, _cam_outside, _cam_target

VM_CAMERA_FOLLOW     = $0261
VM_PENDING_SETCAMERA = $0262
VM_SETCAMERA_X_LO    = $0263
VM_SETCAMERA_X_HI    = $0264
VM_CAMERA_MOVING     = $416E

.segment "DATA"
_cam_outside: .byte 0           ; ego beyond the follow triggers (settled Var[2])
_cam_target:  .word 0           ; clamped scroll destination this pass (cam_block)
rel_lo:       .byte 0

.segment "CODE"

; u16 cam_select_x(void) — the camera block's effective_x (camera centre the
; scroll updater steers to).  Also refreshes _cam_outside and seeds
; _cam_target = scroll_x (cam_block overwrites it with the clamped target
; in a wide room).
;   panning          -> the pan target                   (kPanningCameraMode)
;   follow off       -> stay put, latch dropped          (kNormalCameraMode)
;   follow on        -> the latch above; a pending ENGAGE first runs
;                       setCameraFollows(): latch dropped, and an ego beyond
;                       the triggers AND over half a screen from the camera
;                       centre gets setCameraAt(ego x) — a snap through the
;                       pending-setCameraAt repaint, with no glide step on
;                       that pass.  Nearer, the latch below glides there.
_cam_select_x:
        lda SCROLL_X
        sta _cam_target
        lda SCROLL_X+1
        sta _cam_target+1
        sec                     ; rel = actor_x - scroll_x; X = rel hi
        lda CAM_X
        sbc SCROLL_X
        sta rel_lo
        lda CAM_X+1
        sbc SCROLL_X+1
        tax
        ldy #1                  ; outside unless 40 <= rel < 124
        txa
        bne @outset             ; rel < 0 or rel >= 256
        lda rel_lo
        cmp #40
        bcc @outset
        cmp #124
        bcs @outset
        dey
@outset:
        sty _cam_outside

        lda VM_CAMERA_PANNING
        beq @notpan
        lda VM_CAMERA_TARGET_X_LO
        ldx VM_CAMERA_TARGET_X_HI
        rts
@notpan:
        lda VM_CAMERA_FOLLOW
        bne @follow
        sta VM_CAMERA_MOVING    ; A = 0
        beq @centre             ; always
@follow:
        lda VM_CAMERA_ENGAGE
        beq @latch
        lda #0
        sta VM_CAMERA_ENGAGE
        sta VM_CAMERA_MOVING
        lda _cam_outside
        beq @centre             ; inside the triggers: nothing to do
        lda SCROLL_ENABLED
        beq @latch
        ; |rel - 80| > 80  <=>  rel < 0 or rel > 160   (X = rel hi still)
        txa
        bne @snap
        lda rel_lo
        cmp #161
        bcc @latch
@snap:  lda CAM_X
        sta VM_SETCAMERA_X_LO
        lda CAM_X+1
        sta VM_SETCAMERA_X_HI
        lda #1
        sta VM_PENDING_SETCAMERA
        bne @centre             ; always
@latch:
        lda _cam_outside
        beq @held
        sta VM_CAMERA_MOVING    ; A = 1
@held:
        lda VM_CAMERA_MOVING
        beq @centre
        lda CAM_X
        ldx CAM_X+1
        rts
@centre:                        ; scroll_x + 80
        lda SCROLL_X
        clc
        adc #80
        tay
        lda SCROLL_X+1
        adc #0
        tax
        tya
        rts

; void cam_post(void) — after the scroll step and the pan-complete check.
;  1. The latch drops once the camera strip equals the ego strip
;     (ScummVM: camera._cur.x/8 == actor x/8): (scroll_x+80)>>2 == actor_x>>2.
;  2. VM_CAMERA_BUSY = panning || (latched && scroll_x != clamped target):
;     ScummVM's waitForCamera condition camera._cur.x/8 != camera._dest.x/8.
;     A latch held open by a camera bound is not busy — the camera already
;     sits at its (clamped) destination, as in ScummVM.
_cam_post:
        lda VM_CAMERA_MOVING
        beq @busy
        lda SCROLL_X
        clc
        adc #80
        tay
        lda SCROLL_X+1
        adc #0
        cmp CAM_X+1
        bne @busy
        tya
        eor CAM_X
        and #$FC
        bne @busy
        sta VM_CAMERA_MOVING    ; A = 0
@busy:
        lda VM_CAMERA_PANNING
        bne @set                ; 1
        lda VM_CAMERA_MOVING
        beq @set                ; 0
        lda SCROLL_X
        cmp _cam_target
        bne @one
        lda SCROLL_X+1
        cmp _cam_target+1
        bne @one
        lda #0
        beq @set
@one:   lda #1
@set:   sta VM_CAMERA_BUSY
        rts

; ============================================================================
; void cam_block(void) — the main loop's per-iteration camera block; every
; compare is signed 16-bit:
;   gate (cam_gate_dirty) -> bounds guard -> effective_x = clamp(cam_select_x,
;   min, max) -> coarse predict (target clamp, pan-target write-back,
;   bmptext_clear, _cam_target) -> rom_scroll_update -> Var[2] mirror ->
;   settled Var[2] -> pan-complete -> cam_post.
; The settled clamp's "if (min <= max)" test is gone: the guard at the top
; already enforces it this pass, and only the VM / game_change_room.s write
; the bounds (nothing this block calls does).
; ZP ptr1-ptr3 are scratch between calls only; values that must survive a
; call live in DATA (eff, cen).
; ============================================================================

.export _cam_block
.import _bmptext_clear, _rom_scroll_update, pushax
.importzp ptr1, ptr2, ptr3

VM_CAMERA_MIN_X_LO = $025D      ; ..$0260: min lo/hi, max lo/hi
VM_CAMERA_MIN_X_HI = $025E
VM_CAMERA_MAX_X_LO = $025F
VM_CAMERA_MAX_X_HI = $0260
VM_SETTLED_CAM_VAR2 = $0285
SCUMM_VAR2     = $CC24          ; VAR_CAMERA_POS_X

.assert ptr3 = ptr2 + 2, lderror, "cam_block: ptr2/ptr3 must be adjacent"

.segment "DATA"
eff:    .word 0                 ; effective_x
cen:    .word 0                 ; scroll_x + 80 after the scroll step

.segment "CODE"

_cam_block:
        jsr _cam_gate_dirty
        lsr                     ; A = 1 dirty / 0 settled
        bcs @run
        rts
@run:
        ; Guard against corrupted bounds (min > max), which can stall
        ; WAIT_CAMERA: reset to "no constraint" (0..511).
        lda VM_CAMERA_MAX_X_LO
        cmp VM_CAMERA_MIN_X_LO
        lda VM_CAMERA_MAX_X_HI
        sbc VM_CAMERA_MIN_X_HI
        bvc :+
        eor #$80
:       bpl @bok
        lda #0
        sta VM_CAMERA_MIN_X_LO
        sta VM_CAMERA_MIN_X_HI
        lda #$FF
        sta VM_CAMERA_MAX_X_LO
        lda #1
        sta VM_CAMERA_MAX_X_HI
@bok:
        ; effective_x: ScummVM moveCamera() centre (see cam_select_x), clamped
        ; to the RoomScroll bounds.
        jsr _cam_select_x
        sta ptr1
        stx ptr1+1
        jsr bounds_clamp
        lda ptr1
        sta eff
        lda ptr1+1
        sta eff+1

        ; Coarse-scroll predict.  ScummVM clamps the pan DESTINATION to the
        ; reachable range, so a pan past the room edge completes AT the edge:
        ; write the clamped centre back (room 11 cliff fall: 640 SCUMM in a
        ; 480-wide room held WAIT_CAMERA forever).
        lda SCROLL_ENABLED
        beq @noscr
        sec                     ; target = effective_x - 80, clamped 0..width-160
        lda ptr1
        sbc #80
        sta ptr1
        bcs :+
        dec ptr1+1
:       jsr room_clamp
        lda VM_CAMERA_PANNING
        beq @np
        clc
        lda ptr1
        adc #80
        sta VM_CAMERA_TARGET_X_LO
        lda ptr1+1
        adc #0
        sta VM_CAMERA_TARGET_X_HI
@np:    lda ptr1
        sta _cam_target
        ldx ptr1+1
        stx _cam_target+1
        cmp SCROLL_X
        bne @clr
        cpx SCROLL_X+1
        beq @noscr
@clr:   jsr _bmptext_clear
@noscr:
        ; rom_scroll_update(effective_x, room_width, scroll_enabled)
        lda eff
        ldx eff+1
        jsr pushax
        lda _room_width
        ldx _room_width+1
        jsr pushax
        lda SCROLL_ENABLED
        jsr _rom_scroll_update

        ; Var[2] = (scroll_x + 80) << 1 — VAR_CAMERA_POS_X in SCUMM coordinates
        ; every frame, as ScummVM does (SC_056's Stan swag waits on it).
        clc
        lda SCROLL_X
        adc #80
        sta cen
        sta ptr1
        lda SCROLL_X+1
        adc #0
        sta cen+1
        sta ptr1+1
        lda ptr1
        asl a
        sta SCUMM_VAR2
        lda ptr1+1
        rol a
        sta SCUMM_VAR2+1

        ; Settled Var[2] (VM_SETTLED_CAM_VAR2): where Var[2] lands once the
        ; camera has settled on the ego — OP_FOLLOWCAM copies it into Var[2]
        ; on re-engage (room 37 LS_201's chicken; see the C history in git).
        ; The glide stops on the ego's strip (actor_x & ~3).
        lda _cam_outside
        ora VM_CAMERA_MOVING
        beq @sc
        lda CAM_X
        and #$FC
        sta ptr1
        lda CAM_X+1
        sta ptr1+1
@sc:    jsr bounds_clamp
        sec
        lda ptr1
        sbc #80
        sta ptr1
        bcs :+
        dec ptr1+1
:       jsr room_maxs
        bit ptr3+1              ; max scroll < 0 -> 0
        bpl :+
        lda #0
        sta ptr3
        sta ptr3+1
:       jsr clamp
        clc
        lda ptr1
        adc #80
        tay
        lda ptr1+1
        adc #0
        tax
        tya
        asl a
        sta VM_SETTLED_CAM_VAR2
        txa
        rol a
        sta VM_SETTLED_CAM_VAR2+1

        ; Pan complete: EXACTLY at the (clamped) target, as ScummVM's
        ; moveCamera (a +-2 window parked Loom room 2's pan one step short).
        lda VM_CAMERA_PANNING
        beq @post
        lda cen
        cmp VM_CAMERA_TARGET_X_LO
        bne @post
        lda cen+1
        cmp VM_CAMERA_TARGET_X_HI
        bne @post
        lda #0
        sta VM_CAMERA_PANNING
@post:  jmp _cam_post           ; latch drop + WAIT_CAMERA's busy flag

; ptr1 = clamp(ptr1, camera min, camera max)
bounds_clamp:
        ldx #3
:       lda VM_CAMERA_MIN_X_LO,x
        sta ptr2,x
        dex
        bpl :-
        bmi clamp               ; always

; ptr1 = clamp(ptr1, 0, room_width - 160)
room_clamp:
        jsr room_maxs
        ; fall through
; ptr1 = ptr1 < ptr2 ? ptr2 : ptr1, then ptr1 > ptr3 ? ptr3 : ptr1 (signed;
; the low bound first, as the C did, so a negative ptr3 wins).
clamp:  lda ptr1
        cmp ptr2
        lda ptr1+1
        sbc ptr2+1
        bvc :+
        eor #$80
:       bpl @hi
        lda ptr2
        sta ptr1
        lda ptr2+1
        sta ptr1+1
@hi:    lda ptr3
        cmp ptr1
        lda ptr3+1
        sbc ptr1+1
        bvc :+
        eor #$80
:       bpl @ok
        lda ptr3
        sta ptr1
        lda ptr3+1
        sta ptr1+1
@ok:    rts

; ptr2 = 0, ptr3 = room_width - 160
room_maxs:
        lda #0
        sta ptr2
        sta ptr2+1
        sec
        lda _room_width
        sbc #160
        sta ptr3
        lda _room_width+1
        sbc #0
        sta ptr3+1
        rts
