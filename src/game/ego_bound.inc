; ego_bound.inc -- "is this actor the one the ego object represents?"
;
; SCUMM64's ego is a built-in object (its own sprites, walker and position).  In
; SCUMM it is just an actor, and a game may hand it to another one (Zak's kids;
; docs/plans/plan_zak_fmtowns_v3.md section 2).  game.json "ego": {"dynamic": true}
; gives the engine VM_EGO_BOUND, the actor id the ego object represents now;
; without it the ego is actor 1 and every macro here is the plain immediate
; the code always had (other games assemble byte-identical).
;
; EGO_LDX_ROOM clobbers X in a dynamic game only.

.include "game_limits.inc"      ; GAME_EGO_DYNAMIC, VM_EGO_BOUND

.ifndef EGO_BOUND_INC
EGO_BOUND_INC = 1

; The VMSTATE block behind VM_EGO_BOUND (vm/vm_main_state.s).
.if GAME_EGO_DYNAMIC
EGO_POS_XLO  = VM_EGO_BOUND + 1         ; [16]
EGO_POS_Y    = EGO_POS_XLO + 16         ; [16]
EGO_POS_XHI  = EGO_POS_Y + 16           ; [2]
EGO_FACE     = EGO_POS_XHI + 2          ; [16]
EGO_ST_COST  = EGO_FACE + 16            ; [16]
EGO_ST_ELEV  = EGO_ST_COST + 16         ; [32] lo, hi
EGO_SAVE_END = EGO_ST_ELEV + 32
EGO_BIND_REQ = EGO_SAVE_END             ; svc_ego_bind's actor
.endif

.macro EGO_CMP
.if GAME_EGO_DYNAMIC
        cmp VM_EGO_BOUND
.else
        cmp #1
.endif
.endmacro
.macro EGO_CPX
.if GAME_EGO_DYNAMIC
        cpx VM_EGO_BOUND
.else
        cpx #1
.endif
.endmacro
.macro EGO_LDA
.if GAME_EGO_DYNAMIC
        lda VM_EGO_BOUND
.else
        lda #1
.endif
.endmacro
.macro EGO_LDX
.if GAME_EGO_DYNAMIC
        ldx VM_EGO_BOUND
.else
        ldx #1
.endif
.endmacro
.macro EGO_LDY
.if GAME_EGO_DYNAMIC
        ldy VM_EGO_BOUND
.else
        ldy #1
.endif
.endmacro
; lda/sta the ego's entry of a 16-byte per-actor table.
.macro EGO_LDA_TAB tab
.if GAME_EGO_DYNAMIC
        ldx VM_EGO_BOUND
        lda tab,x
.else
        lda tab+1
.endif
.endmacro
.macro EGO_STA_TAB tab
.if GAME_EGO_DYNAMIC
        ldx VM_EGO_BOUND
        sta tab,x
.else
        sta tab+1
.endif
.endmacro
.endif
