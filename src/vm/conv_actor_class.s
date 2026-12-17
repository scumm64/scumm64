; conv_actor_class.s — OP_ACTOR_CLASS body (Bank 18 ROML).
;
; SCUMM keeps classes 20 NeverClip,
; 21 AlwaysClip and 22 IgnoreBoxes in _classData like any other class, but
; the ENGINE reads them, and in v3/v4 a setClass of 21/22 on an actor also
; sets the actor's _forceClip / _ignoreBoxes (ScummVM putClass ->
; Actor::classChanged; setClass(a, [0]) resets both).  SCUMM64 keeps all of it
; in one byte per actor, VM_ACTOR_CLASS (romcall.h):
;
;   bit 0  class 20 NeverClip      (_classData; the draw reads it)
;   bit 1  _forceClip != 0         (class 21)
;   bit 2  _ignoreBoxes            (class 22)
;   bit 3  class 21 in _classData  (classOfIs only)
;   bit 4  class 22 in _classData  (classOfIs only)
;
; Bank 17 (vm_fetch.s _vm_op_actor_class) pops the operands and calls here
; through the $1D00 trampoline with FUNC_ID CONV_FUNC_ACTOR_CLASS:
;
;   In:  Y = class byte, VM_GLOBAL_VAL_LO/HI = actor id
;          $80|cls  setClass(actor, [+cls])   cls 20..22, others no-op
;          cls      setClass(actor, [-cls])
;          0        setClass(actor, [0])      every bit
;          $40|cls  classOfIs(actor, [cls])
;   Out: C=1 for a query, the answer (the class bit, 0 = clear) in
;        VM_GLOBAL_VAL_LO/HI for Bank 17 to push; C=0 otherwise.
;
; An actor id >= 16 is a no-op and a query answers 0: objects carry no actor
; flags.  The masks are the v3/v4 shape; a v5 game would move only the class
; bits for 21/22 (the converter emits only NeverClip there, util.py).
; Pure RAM leaf: VMSTATE ($414D) is MAIN's lower half, visible in every
; cart mode.

.export _conv_actor_class_impl

VM_GLOBAL_VAL_LO = $CF5B
VM_GLOBAL_VAL_HI = $CF5C
VM_ACTOR_CLASS   = $414D        ; romcall.h

ACLASS_NEVERCLIP   = $01
ACLASS_FORCECLIP   = $02
ACLASS_IGNOREBOXES = $04
ACLASS_CD21        = $08
ACLASS_CD22        = $10

.segment "CODE"

_conv_actor_class_impl:
        tya
        and #$1F
        tax                     ; X = base class
        lda #$1F                ; class 0: every bit
        cpx #0
        beq @mask
        lda #0
        cpx #20
        bcc @mask
        cpx #23
        bcs @mask
        tya
        and #$40
        beq @w
        lda ac_qmask-20,x
        bne @mask               ; always (table bytes are non-zero)
@w:     lda ac_wmask-20,x
@mask:  ldx VM_GLOBAL_VAL_LO    ; X = actor
        sta VM_GLOBAL_VAL_LO    ; the mask, until a query's answer
        lda VM_GLOBAL_VAL_HI
        bne @bad
        cpx #16
        bcc @ok
@bad:   lda #0
        sta VM_GLOBAL_VAL_LO    ; mask 0: a write is a no-op, a query reads 0
        sta VM_GLOBAL_VAL_HI
        tax
@ok:    tya
        asl a                   ; C = set bit, N = query bit
        bmi @query
        lda VM_GLOBAL_VAL_LO
        bcs @set
        eor #$FF
        and VM_ACTOR_CLASS,x
        bcc @st                 ; always (C still clear)
@set:   ora VM_ACTOR_CLASS,x
@st:    sta VM_ACTOR_CLASS,x
        clc                     ; nothing to push
        rts
@query: lda VM_GLOBAL_VAL_LO
        and VM_ACTOR_CLASS,x
        sta VM_GLOBAL_VAL_LO    ; VAL_HI is 0 (checked, or zeroed at @bad)
        sec
        rts

; Classes 20/21/22.  Write: NeverClip is a class bit only; 21/22 move the
; class bit and the actor flag together.  Query: the class bit.
ac_wmask:
        .byte ACLASS_NEVERCLIP, ACLASS_CD21 | ACLASS_FORCECLIP, ACLASS_CD22 | ACLASS_IGNOREBOXES
ac_qmask:
        .byte ACLASS_NEVERCLIP, ACLASS_CD21, ACLASS_CD22
