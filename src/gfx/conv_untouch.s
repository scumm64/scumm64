; SCUMM64 — class-24 (untouchable) set/clear, Bank 18
; ============================================================
; Synchronous body for the OP_SETSTATE untouchable sentinels (state $FE =
; set untouchable, $FF = clear).  The VM dispatcher (vm_fetch.s,
; _vm_op_setstate) stages obj_id/value into the SETSTATE comm bytes, sets
; FUNC_ID = CONV_FUNC_SET_UNTOUCH ($54) and `jsr $1D00` — the same
; Bank-17→18 cart-on trampoline OP_DRAW_OBJECT uses (conv_drawobj.s).
;
; Synchronous application matters: SCUMM entry scripts issue several
; setClass(…,24) back to back with no yield between them (e.g. room 35's
; entry sets three objects untouchable in a row).  The old route posted
; them through the single-slot VM_PENDING_SETSTATE mailbox, which is only
; drained once per tick — so all but the last write in a dispatch run were
; silently dropped.
;
; The runtime untouchable mask at $CEC4 is indexed by the object's INDEX
; in current_room_objects (NOT by obj_id low byte).  Index-based bits make
; the mask alias-free: several rooms carry object pairs whose ids collide
; in the low byte (e.g. foyer 630/886, 631/887), and high ids like 935
; (LeChuck) would otherwise fold onto unrelated ids.  This routine scans
; the room object list for a full 16-bit id match and toggles bit
; (index>>3, index&7).  An id with no match (setClass on an object that is
; not in the current room) is a no-op — the mask is rebuilt from static
; class data on every room entry anyway (obj_seed_untouchable).
;
; Pure RAM leaf — no calls into Bank-17 ROM, no cc65 runtime/stack.
; PC advance stays caller-side in vm_fetch.s.
;
; Comm bytes (staged by _vm_op_setstate before the trampoline call):
;   $02F1/$02F2  obj_id lo/hi
;   $02F3        value ($FE = set, $FF = clear)
;   $0288        index counter (scratch, shared with conv_drawobj's deltas
;                — both are written and read synchronously within one call)
;   $0289        id-lo compare temp (scratch)
; ============================================================

.export _conv_set_untouch_impl
.import cl24_set_hook

.include "game_limits.inc"      ; MAX_OBJECTS

ZP_PTR_LO               = $F7         ; free zero-page from Bank 18's view
ZP_PTR_HI               = $F8         ; (bank-18 cc65 ZP is $02-$1B)
CURRENT_ROOM_OBJECTS_LO = $CF18
CURRENT_ROOM_OBJECTS_HI = $CF19
UNTOUCH_BASE            = $CEC4
OBJ_STATE_BASE          = $1DF4   ; obj_state[], stride 2 {state, owner}
VM_PENDING_SETSTATE     = $02F0
VM_SETSTATE_OBJ_LO      = $02F1
VM_SETSTATE_OBJ_HI      = $02F2
VM_SETSTATE_VALUE       = $02F3
SU_IDX                  = $0288
SU_CMP                  = $0289

.segment "CODE"

_conv_set_untouch_impl:
        jsr cl24_set_hook       ; global class-24 store (conv_class24.s)
        ; Disarm the setstate mailbox ($02F0): the sentinel op overwrote the
        ; staging bytes $02F1-$02F3 shared with the <$FE path.  If an earlier
        ; <$FE setState in this run left the flag armed, the game-loop drain
        ; would apply $FE/$FF as a LITERAL state — nibble $E/$F reads as
        ; "drawn" forever (deserted-bar sleeping-pirate scroll ghost /
        ; invisible-mug bug).  The state that armed the flag was
        ; already applied WITH its dirty bit by conv_set_state.s — no blit
        ; is lost.  Lives HERE (Bank 18) because Bank 17 is byte-starved.
        lda #0
        sta VM_PENDING_SETSTATE

        ; ---- persistent class-24 override, BEFORE the room scan ----
        ; The mask below is index-based and therefore room-scoped: a setClass
        ; on an object that is not in the CURRENT room found no match and did
        ; nothing at all.  SCUMM does not work that way — putClass mutates the
        ; global _classData[] wherever the object lives.  MI1 relies on it:
        ; SC_044 (the dam explosion, which runs in room 15) reveals room 40's
        ; rope with setClass(582, 24-clear) and hides the corpse/high rope with
        ; setClass(572/583, 24-set).  All three were dropped, so the pond's rope
        ; stayed unreachable and the puzzle could not be finished.
        ;
        ; So the persistent bit is written FIRST and unconditionally; the mask
        ; update afterwards is best-effort for the room we happen to be in.
        ; Bit 5 of obj_state[id].state carries it — already in the save vector,
        ; so it survives both room changes and saves.  _obj_seed_untouchable
        ; consults it when it rebuilds the mask on room entry.
        ; (The bit is folded in with X rather than staged in a temp byte.)
        lda VM_SETSTATE_OBJ_HI
        bne @su_p_skip                  ; id >= 256 -> room-only, no state slot
        lda VM_SETSTATE_OBJ_LO
        beq @su_p_skip
        cmp #MAX_OBJECTS
        bcs @su_p_skip
        ldx VM_SETSTATE_VALUE           ; $FE = set untouchable, $FF = clear
        asl a                           ; id*2; C = bit 8
        bcc @su_p_lo
        tay
        lda OBJ_STATE_BASE+$100,y
        and #$DF
        cpx #$FE
        beq :+
        ora #$20                        ; revealed -> remember it
:       sta OBJ_STATE_BASE+$100,y
        jmp @su_p_skip
@su_p_lo:
        tay
        lda OBJ_STATE_BASE,y
        and #$DF
        cpx #$FE
        beq :+
        ora #$20
:       sta OBJ_STATE_BASE,y
@su_p_skip:

        lda CURRENT_ROOM_OBJECTS_LO
        sta ZP_PTR_LO
        lda CURRENT_ROOM_OBJECTS_HI
        sta ZP_PTR_HI
        ora ZP_PTR_LO
        beq @su_done
        lda #0
        sta SU_IDX

@su_scan:
        ; Read obj_id at ptr+0/1; end-of-table marker is obj_id == 0
        ldy #0
        lda (ZP_PTR_LO),y
        sta SU_CMP
        iny
        lda (ZP_PTR_LO),y
        ora SU_CMP
        beq @su_done

        ; Compare with target obj_id (full 16 bits)
        lda (ZP_PTR_LO),y
        cmp VM_SETSTATE_OBJ_HI
        bne @su_next
        lda SU_CMP
        cmp VM_SETSTATE_OBJ_LO
        bne @su_next

        ; --- Match: toggle bit SU_IDX in the mask ---
        lda SU_IDX
        lsr
        lsr
        lsr
        tax                             ; X = byte index
        lda SU_IDX
        and #$07
        tay                             ; Y = bit index
        lda VM_SETSTATE_VALUE
        cmp #$FE
        bne @su_clear                   ; $FF (clear untouchable)
        lda UNTOUCH_BASE,x
        ora su_bits,y
        sta UNTOUCH_BASE,x
        rts
@su_clear:
        lda su_bits,y
        eor #$FF
        and UNTOUCH_BASE,x
        sta UNTOUCH_BASE,x
        rts
@su_done:
        rts

@su_next:
        inc SU_IDX
        ; ptr += 11 (RoomObject record size)
        clc
        lda ZP_PTR_LO
        adc #11
        sta ZP_PTR_LO
        bcc :+
        inc ZP_PTR_HI
        ; jmp, not a relative branch: the persistence block below pushed
        ; @su_scan out of branch range.
:       jmp @su_scan

.rodata
su_bits: .byte $01,$02,$04,$08,$10,$20,$40,$80
