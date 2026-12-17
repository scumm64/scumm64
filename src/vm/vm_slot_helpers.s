; VM slot helpers: per-slot operations on ACTIVE_SLOT, the scheduler, nested
; script runs, cutscene/override state, the global-script stream window.
;
; Slot state is not contiguous, so it is reached through lookup tables:
; slots 0-3 at $CF31-$CF4C, slots 4-7 at $4060-$407B (MAIN VMSTATE).

.export _vm_set_slot_state
.export _vm_get_slot_bank
.export _vm_get_slot_rom_off
.export _vm_get_slot_msg_off
.export _vm_find_and_init_slot
.export _vm_is_script_running
.export _vm_stop_script
.export _vm_slot_stop
.export _vm_putact_enqueue
.export _vm_handle_getdist
.export _vm_handle_getverbentry
.export _vm_handle_delay_var
.export _vm_chain_save_locals
.export _vm_chain_restore_locals
.export _vm_freeze_scripts
.export _vm_unfreeze_scripts
.export _vm_set_cutscene_bit
.export _vm_clear_cutscene_bit
.export _vm_save_cutscene_ptr
.export _vm_clear_cutscene_ptr, _vm_override_sync
.export _vm_abort_cutscene_apply
.export _gscript_fill_buffer
.export _gscript_check_refill
.export _vm_lookup_global_index
.export _vm_eval_stack_save
.export _vm_eval_stack_restore
; Nested-script execution helpers
.export _vm_nest_push
.export _vm_nest_pop
.export _vm_run_slot_until_idle
.export _vm_run_all_slots
; Single-slot dispatch: game_change_room.s runs only the EX-script slot with
; it.  A full tick there would also resume surviving global scripts in the
; stale room-script context.
.export _vm_run_one_slot

.import _vm_step_impl
.ifdef VMTRACE
.import _vmtrace_emit
.endif
.import push_result_u8                ; vm_tick_phase1.s
; MAINCALL: synchronous call into a MAIN routine, through a trampoline in
; EasyFlash cart RAM (contract: rom/romcall_asm.s MAINCALL block).
; X = vector index * 2 on entry.
MAINCALL_ADDR          = $DFBE

; Lookup tables, shared with vm_tick_phase1.s
.export slot_base_lo, slot_base_hi, bit_masks
.export local_base_lo, local_base_hi, high_local_base_lo, high_local_base_hi
.export save_base_lo, save_base_hi

.include "game_limits.inc"   ; GAME_VERB_RANGES (vm_verb_slot_index)
.include "ego_bound.inc"     ; EGO_BIND_REQ
.include "vm_local_frames.inc" ; LF_MAP/LF_BASE: Local[7+] frames (OP_LOCALS)

.import _vm_eval_pop
.import _vm_fetch_byte

; Orphan-slot lifecycle ring (DEBUG, `make ORPHANTRACE=1`; vm/orphantrace.inc).
; Three hooks in this file feed it.
.ifdef ORPHANTRACE
.include "orphantrace.inc"
.endif

; Per-slot service counters (DEBUG, `make SLOTPROF=1`; vm/slotprof.inc).  One
; hook, in _vm_run_one_slot.
.ifdef SLOTPROF
.include "slotprof.inc"
.endif

; Memory locations (must match romcall.h)
ACTIVE_SLOT      = $CF4D
VM_GLOBAL_VAL_LO = $CF5B     ; Used for return values
VM_GLOBAL_VAL_HI = $CF5C
SCRIPT_BASE_LO   = $CF72
SCRIPT_BASE_HI   = $CF73
GSCRIPT_BUF_ORIGIN_LO = $026D
GSCRIPT_BUF_ORIGIN_HI = $026E
; The streaming window.  MUST match refill_data's baked destination
; (rom/romcall_asm.s) and GSCRIPT_BUF (rom/romcall.h): the copy stub writes it
; as a literal, so nothing here can detect a mismatch.
GSCRIPT_BUF           = $1C00
VM_SLOT_FREEZE_PROOF_MASK    = $1DAD     ; LO: slots 0-7
VM_SLOT_FREEZE_PROOF_MASK_HI = $1698     ; HI: slots 8-15
INIT_FREEZE_PROOF        = $0333   ; 1 = START_GLOBAL/CHAIN_GLOBAL, 0 = local/room script

; ZP pointers (shared with vm_fetch.s)
ZP_PTR_LO        = $F7
ZP_PTR_HI        = $F8

.segment "CODE"

; =============================================================================
; void __fastcall__ vm_set_slot_state(u8 state)
; A = state -> slot+2; VM_GLOBAL_VAL_LO = wait_type -> slot+3.
; =============================================================================
_vm_set_slot_state:
        pha                     ; Save state
        ; Load slot base address from table
        ldx ACTIVE_SLOT
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ; Write state at offset 2
        pla                     ; Restore state
        ldy #2
        sta (ZP_PTR_LO),y
        ; Write wait_type at offset 3
        lda VM_GLOBAL_VAL_LO
        iny
        sta (ZP_PTR_LO),y
        rts

; =============================================================================
; u8 vm_get_slot_bank(void)
; ACTIVE_SLOT's bank (slot+6) in A, X = 0.
; =============================================================================
_vm_get_slot_bank:
        ldx ACTIVE_SLOT
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #6
        lda (ZP_PTR_LO),y
        ldx #0                  ; cc65 ABI: u8 return must have X=0
        rts

; =============================================================================
; void vm_get_slot_rom_off(void)
; Returns ROM offset for ACTIVE_SLOT in VM_GLOBAL_VAL_LO/HI
; =============================================================================
_vm_get_slot_rom_off:
        ldx ACTIVE_SLOT
        lda rom_off_lo,x
        sta ZP_PTR_LO
        lda rom_off_hi,x
        sta ZP_PTR_HI
        ldy #0
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_LO
        iny
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_HI
        rts

; =============================================================================
; void vm_get_slot_msg_off(void)
; Returns message offset for ACTIVE_SLOT in VM_GLOBAL_VAL_LO/HI
; =============================================================================
_vm_get_slot_msg_off:
        ldx ACTIVE_SLOT
        lda msg_off_lo,x
        sta ZP_PTR_LO
        lda msg_off_hi,x
        sta ZP_PTR_HI
        ldy #0
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_LO
        iny
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_HI
        rts


; =============================================================================
; void vm_slot_stop(void)
; Clears PC, STATE, bank, and SCRIPT_ID_TABLE for ACTIVE_SLOT.
; Called from YIELD_STOP handlers in the scheduler.
; =============================================================================
_vm_slot_stop:
        ldx ACTIVE_SLOT
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
.ifdef ORPHANTRACE
        ; DEBUG: skip already-inactive slots (the scheduler re-stops them
        ; every pass; pure ring pressure).
        ldy #2
        lda (ZP_PTR_LO),y
        beq @ot_stop_skip
        lda #OT_EV_SLOTSTOP
        jsr ot_thunk
@ot_stop_skip:
.endif
        lda #0
        tay                     ; Y = 0 (PC_LO offset)
        sta (ZP_PTR_LO),y      ; PC_LO = 0
        iny
        sta (ZP_PTR_LO),y      ; PC_HI = 0
        iny
        sta (ZP_PTR_LO),y      ; STATE = INACTIVE (0)
        ldy #6
        sta (ZP_PTR_LO),y      ; BANK = 0
        sta SCRIPT_ID_TABLE,x  ; Clear script_id
        ; Clear the slot's freeze-proof bit (LO/HI mask by X).
        cpx #8
        bcs @slot_stop_gm_hi
        lda bit_masks,x
        eor #$FF
        and VM_SLOT_FREEZE_PROOF_MASK
        sta VM_SLOT_FREEZE_PROOF_MASK
        jmp @slot_stop_gm_done
@slot_stop_gm_hi:
        lda bit_masks,x
        eor #$FF
        and VM_SLOT_FREEZE_PROOF_MASK_HI
        sta VM_SLOT_FREEZE_PROOF_MASK_HI
@slot_stop_gm_done:
        ; If this slot had cutscene ownership, decrement cutscene_active
        ; and clear the ownership bit.  Slots 8+ use OWNER_HI.
        cpx #8
        bcs @cut_hi
        lda bit_masks,x
        and VM_CUTSCENE_OWNER
        beq @no_cut_owner       ; no ownership → skip
        lda bit_masks,x
        eor #$FF
        and VM_CUTSCENE_OWNER
        sta VM_CUTSCENE_OWNER   ; clear ownership bit (LO)
        jmp @cut_dec
@cut_hi:
        lda bit_masks,x
        and VM_CUTSCENE_OWNER_HI
        beq @no_cut_owner
        lda bit_masks,x
        eor #$FF
        and VM_CUTSCENE_OWNER_HI
        sta VM_CUTSCENE_OWNER_HI
@cut_dec:
        lda VM_CUTSCENE_ACTIVE
        beq @no_cut_owner       ; already 0 → skip
        sec
        sbc #1
        sta VM_CUTSCENE_ACTIVE
@no_cut_owner:
        ; Release any override this slot registered (X = slot, intact here).
        jmp _vm_slot_release_override

; =============================================================================
; void vm_slot_release_override(void) — X = slot index being terminated.
; If the dying slot registered an override (CUTSCENE_PTR[X] != 0), clear it;
; when no other slot holds a registered override and no cutscene is active,
; drop VM_OVERRIDE_ACTIVE too.  Scripts often stop with a live beginOverride
; and no endOverride (MI1 room 34's clerk); harmless in ScummVM, but SCUMM64
; also hides the verb UI on VM_OVERRIDE_ACTIVE (scene_active), so without
; this the UI would stay hidden.  Preserves X; clobbers A, Y.

; =============================================================================
VM_OVERRIDE_ACTIVE = $CFA6      ; = romcall.h VM_OVERRIDE_ACTIVE

; vm_override_sync: VM_OVERRIDE_ACTIVE = does any slot still hold an override?
; ScummVM keeps one per cutscene level, so an inner endCutscene or another
; script's endOverride leaves an outer one armed.  Clobbers A, Y; preserves X.
_vm_override_sync:
        ldy #15
@ovs:   lda CUTSCENE_PTR_LO,y
        ora CUTSCENE_PTR_HI,y
        bne @ovs_on
        dey
        bpl @ovs
        lda #0
        .byte $2C               ; BIT abs: skip the lda #1
@ovs_on:
        lda #1
        sta VM_OVERRIDE_ACTIVE
        rts

_vm_slot_release_override:
        lda CUTSCENE_PTR_LO,x
        ora CUTSCENE_PTR_HI,x
        beq @sro_done           ; this slot registered no override
        lda #0
        sta CUTSCENE_PTR_LO,x
        sta CUTSCENE_PTR_HI,x
        ldy #15                 ; any other slot still registered?
@sro_scan:
        lda CUTSCENE_PTR_LO,y
        ora CUTSCENE_PTR_HI,y
        bne @sro_done           ; yes — flag still owned elsewhere
        dey
        bpl @sro_scan
        lda VM_CUTSCENE_ACTIVE  ; mid-cutscene: ENDCUTSCENE owns the flag
        bne @sro_done
        lda #0
        sta VM_OVERRIDE_ACTIVE
@sro_done:
        rts

; =============================================================================
; Nested-script execution helpers: push / pop of the caller's frame, used
; by vm_run_slot_until_idle for OP_START_GLOBAL / OP_CALL / OP_START_SCRIPT_V.
;
; Frame layout written by vm_nest_push (4-byte stride; 4 frames at
; $1DE0-$1DEF, see NEST_DEPTH_MAX_VAL below):
;   +0 pc_lo, +1 pc_hi    caller's VM_PC at the spawn site
;   +2 active_slot        caller's ACTIVE_SLOT (0..15)
;   +3 script_id          caller's SCRIPT_ID_TABLE entry, to tell on pop
;                         whether the caller's slot still holds the caller
; The caller's SCRIPT_BASE is derived on pop, not saved (vm_nest_pop).
; =============================================================================

NEST_DEPTH_ADDR        = $1DAF
NEST_FRAME_BASE_ADDR   = $1DE0
; Four levels is the minimum MI1 needs: a door's walk-to is sentence script
; -> object script -> local script -> cutscene()'s nested begin script.  On
; overflow the child runs a tick later instead (queue-and-continue), by
; which time its arguments may have been overwritten.  ScummVM allows 15.
NEST_DEPTH_MAX_VAL     = 4

; -----------------------------------------------------------------------------
; nest_set_frame_ptr: ZP_PTR = NEST_FRAME_BASE + NEST_DEPTH * 4
; Local helper used by both push (after the cap check) and pop.
; Clobbers: A.
; -----------------------------------------------------------------------------
nest_set_frame_ptr:
        lda NEST_DEPTH_ADDR
        asl a
        asl a                   ; depth * 4 (depth <= 3, no carry)
        clc
        adc #<NEST_FRAME_BASE_ADDR
        sta ZP_PTR_LO
        lda #>NEST_FRAME_BASE_ADDR
        adc #0
        sta ZP_PTR_HI
        rts

; =============================================================================
; u8 vm_nest_push(void)
; Push the caller's frame (VM_PC, ACTIVE_SLOT, script id), bump NEST_DEPTH.
; Returns A = 0 (Z=1) on success, A = 1 (Z=0) on overflow.
;
; Clobbers: A, X, Y, ZP_PTR_LO/HI.
; =============================================================================
_vm_nest_push:
        lda NEST_DEPTH_ADDR
        cmp #NEST_DEPTH_MAX_VAL
        bcs @push_overflow
        jsr nest_set_frame_ptr
        ldy #0
        lda VM_PC_LO
        sta (ZP_PTR_LO),y
        iny
        lda VM_PC_HI
        sta (ZP_PTR_LO),y
        iny                             ; y=2
        lda ACTIVE_SLOT
        sta (ZP_PTR_LO),y
        tax
        iny                             ; y=3
        lda SCRIPT_ID_TABLE,x
        sta (ZP_PTR_LO),y
        inc NEST_DEPTH_ADDR
        lda #0
        ldx #0
        rts
@push_overflow:
        ; LDX before LDA: callers test Z (`beq @push_ok`), so the last
        ; load must be the nonzero A.
        ldx #0
        lda #1
        rts

; =============================================================================
; void vm_nest_pop(void)
; Pop NEST_DEPTH and restore the caller's VM_PC and ACTIVE_SLOT; derive its
; SCRIPT_BASE; invalidate the stream window origin, since GSCRIPT_BUF now
; holds the callee's bytes.  Freeze state is not restored: it lives on the
; slots, and a callee's freeze of another slot must persist.
;
; Every push is paired with one pop; a pop at depth 0 is refused (a wrapped
; depth would load a garbage ACTIVE_SLOT).
;
; Clobbers: A, X, Y, ZP_PTR_LO/HI.
; =============================================================================
_vm_nest_pop:
        lda NEST_DEPTH_ADDR
        bne @ok
        rts                             ; underflow — refuse to pop
@ok:
        dec NEST_DEPTH_ADDR
        jsr nest_set_frame_ptr
        ldy #0
        lda (ZP_PTR_LO),y
        sta VM_PC_LO
        iny
        lda (ZP_PTR_LO),y
        sta VM_PC_HI
        iny                             ; y=2
        lda (ZP_PTR_LO),y
        sta ACTIVE_SLOT
        ; Dead caller?  As in ScummVM's runScriptNested, the caller resumes
        ; only if its slot still holds it: a callee can stop its own caller,
        ; or the slot can be reused before the nest unwinds.  Verdict in
        ; NEST_PENDING_CALLEE for vm_run_slot_until_idle: 0 = alive.  (A slot
        ; reused by another id-0 script reads as alive.)
        tax
        bmi @pop_dead                   ; NO_CALLER: a MAIN-side start
        iny                             ; y=3
        lda (ZP_PTR_LO),y
        cmp SCRIPT_ID_TABLE,x
        bne @pop_dead                   ; another script holds the slot
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #2                          ; SLOT_OFF_STATE
        lda (ZP_PTR_LO),y
        beq @pop_dead                   ; stopped (vm_slot_stop zeroes it)
        lda #0
        .byte $2C                       ; BIT abs: skip the LDA #1
@pop_dead:
        lda #1
        sta NEST_PENDING_CALLEE
        ; SCRIPT_BASE = the room script base: right for a room-script caller
        ; and for NO_CALLER; a streaming caller's base is recomputed by the
        ; window refill its next fetch takes (origin invalidated below).
        lda SCRIPT_BASE_SAVE_LO
        sta SCRIPT_BASE_LO
        lda SCRIPT_BASE_SAVE_HI
        sta SCRIPT_BASE_HI
        ; Origin = $FF00, both bytes: gscript_check_refill tests the 16-bit
        ; PC - origin, and a PC below $0100 could otherwise read as inside.
        lda #0
        sta GSCRIPT_BUF_ORIGIN_LO
        lda #$FF
        sta GSCRIPT_BUF_ORIGIN_HI
        rts

; =============================================================================
; void vm_run_slot_until_idle(void)
;
; Run the slot named in PARAM_A ($CF04) to its next yield or stop, then
; resume the caller: ScummVM's runScriptNested.
;
; Contract:
;   - The caller's VM_PC is already past its spawn opcode.
;   - The child was just allocated by vm_find_and_init_slot (RUNNING, PC 0)
;     and its slot index is in PARAM_A.
;   - On nest overflow, return at once: the child runs in the next tick.
;
; Clobbers: A, X, Y, plus everything vm_step_impl touches.
; =============================================================================
NEST_PENDING_CALLEE  = $CFD6     ; 1-byte scratch, no cross-module use
GSCRIPT_ACTIVE_ADDR  = $026F     ; "current slot is streaming" flag
PARAM_A_ADDR         = $CF04
VM_OPCODE_COUNT_ADDR = $CFE1
YIELD_DELAY_K        = 2
YIELD_STOP_K         = 3
WAIT_NESTCHILD_K     = 18       ; vm_tick_phase1.s WAIT_NESTCHILD
YIELD_DEAD_K         = 4        ; vm_nest_pop: the caller's slot no longer
                                ; holds it; no write-back (vm_rom.c YIELD_DEAD)

; Slot record constants (must match vm_tick_phase1.s).
SLOT_RUNNING_K          = 1
SLOT_OFF_WAIT_TYPE_K    = 3

; ScummVM's per-slot `didexec`: a slot that already ran this frame (as a
; nested callee) is not run again by the frame loop, or a child in a higher
; slot would run past the yield that ended its turn (MI1's Melee-map pirate
; encounter: SC_111 ran on past its loadRoom).  Kept in the WAIT_TYPE byte,
; which matters only while WAITING (real wait types are < 18).  Set here,
; cleared for all slots at the start of _vm_run_all_slots.
DIDEXEC_K               = $FF

; ACTIVE_SLOT while a MAIN-side start (ss_param_run: a click's input script, a
; room hook, the inventory script) is at the bottom of the nest: there is no
; calling script.  Negative and >= 16, so vm_eval_stack_save/restore touch no
; save area; vm_nest_pop and step 10 test the sign.
NO_CALLER_K             = $FF

_vm_run_slot_until_idle:
        ; Stash callee slot index — PARAM_A may get reused below.
        lda PARAM_A_ADDR
        sta NEST_PENDING_CALLEE

        ; 1. Save caller's eval stack (ACTIVE_SLOT still names caller).
        jsr _vm_eval_stack_save

        ; 2. Push caller frame.
        jsr _vm_nest_push
        beq @push_ok
        ; Overflow → reload caller eval stack and bail (queue-and-continue).
        jsr _vm_eval_stack_restore
        rts
@push_ok:
        ; 3. Switch ACTIVE_SLOT to callee.
        lda NEST_PENDING_CALLEE
        sta ACTIVE_SLOT

        ; 4. Restore callee's eval stack (zeros — slot was just init'd by
        ;    vm_find_and_init_slot which clears the save area).
        jsr _vm_eval_stack_restore

        ; 5. Load callee PC from slot[ACTIVE_SLOT].pc → VM_PC_LO/HI.
        ldx ACTIVE_SLOT
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #0
        lda (ZP_PTR_LO),y
        sta VM_PC_LO
        iny
        lda (ZP_PTR_LO),y
        sta VM_PC_HI

        ; 5b. didexec: this is the callee's turn for the frame (see DIDEXEC_K).
        ldy #SLOT_OFF_WAIT_TYPE_K
        lda #DIDEXEC_K
        sta (ZP_PTR_LO),y

        ; 6. GSCRIPT_ACTIVE = callee's bank (slot+6).  A room-local callee
        ;    (bank 0) reads from the room script base, whatever the caller's
        ;    was (as vm_switch_to_slot).
        ldy #6
        lda (ZP_PTR_LO),y
        sta GSCRIPT_ACTIVE_ADDR
        beq @run_room_base
        lda ACTIVE_SLOT
        jsr _gscript_fill_buffer
        jmp @run_init_done
@run_room_base:
        lda SCRIPT_BASE_SAVE_LO
        sta SCRIPT_BASE_LO
        lda SCRIPT_BASE_SAVE_HI
        sta SCRIPT_BASE_HI
@run_init_done:
        lda #0
        sta VM_YIELD_FLAG
        sta VM_OPCODE_COUNT_ADDR

        ; 7. Inner dispatch loop.
@dispatch_loop:
        lda GSCRIPT_ACTIVE_ADDR
        beq @no_refill_chk
        lda ACTIVE_SLOT
        jsr _gscript_check_refill
@no_refill_chk:
        jsr _vm_step_impl
.ifdef VMTRACE
        jsr _vmtrace_emit       ; DEBUG trace ring (vm/vm_trace.s)
.endif
        inc VM_OPCODE_COUNT_ADDR
        lda VM_YIELD_FLAG
        beq @dispatch_loop      ; YIELD_NONE → continue

        ; Every yield here is a real one (breakHere, delay, a wait, stop), as
        ; in ScummVM.  Resolving a wait inline and continuing would spin a
        ; busy-wait loop: see getOwn at @yield_done.

@real_yield:
        ; 8a. Save callee eval stack and yield flag.  A callee that is
        ; itself a dead caller (YIELD_DEAD) gets no write-back.
        lda VM_YIELD_FLAG
        cmp #YIELD_DEAD_K
        beq @yield_done
        pha
        jsr _vm_eval_stack_save

        ; 8b. Store callee PC and apply yield disposition. Slot base in ZP_PTR.
        ldx ACTIVE_SLOT
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        lda VM_PC_LO
        ldy #0
        sta (ZP_PTR_LO),y
        lda VM_PC_HI
        iny
        sta (ZP_PTR_LO),y

        pla                     ; A = yield flag
        cmp #YIELD_DELAY_K
        bne @yield_check_stop
        ; YIELD_DELAY: STATE = SLOT_DELAYED, DELAY = VM_DELAY_COUNT (16-bit).
        lda #3
        ldy #2
        sta (ZP_PTR_LO),y
        lda VM_DELAY_COUNT
        ldy #4
        sta (ZP_PTR_LO),y
        lda VM_DELAY_COUNT_HI
        iny
        sta (ZP_PTR_LO),y
        jmp @yield_done
@yield_check_stop:
        cmp #YIELD_STOP_K
        bne @yield_done
        jsr _vm_slot_stop
@yield_done:

        ; 8c. Did the callee park on a query (getDist) or on its own parked
        ;     child?  SCUMM answers getDist inline, so the caller never runs
        ;     on there; SCUMM64 cannot answer it inside the tick, so the
        ;     caller parks too: WAIT_NESTCHILD with the child's slot in
        ;     DELAY_LO, released by vm_tick_phase1 once the child has its
        ;     answer.  (Loom's SC_26 runs SC_7 three times in a row.)
        ;     Pushed: the parked child's slot, or $FF.

        ldx ACTIVE_SLOT
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #2                  ; SLOT_OFF_STATE
        lda (ZP_PTR_LO),y
        cmp #2                  ; SLOT_WAITING (frozen $82 does not match)
        bne @np
        iny                     ; SLOT_OFF_WAIT_TYPE
        lda (ZP_PTR_LO),y
        cmp #WAIT_GETDIST_VAL
        beq @parked
        cmp #WAIT_NESTCHILD_K
        beq @parked
@np:    ldx #$FF
@parked:
        txa
        pha

        ; 9. Pop frame (caller's VM_PC, SCRIPT_BASE, ACTIVE_SLOT).
        jsr _vm_nest_pop

        ; 10. Reload caller's eval stack and GSCRIPT_ACTIVE; clear the yield
        ;     flag so the outer dispatch keeps stepping the caller.
        jsr _vm_eval_stack_restore
        ldx ACTIVE_SLOT
        bmi @no_caller          ; MAIN-side start: nobody to resume or park
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #6
        lda (ZP_PTR_LO),y
        sta GSCRIPT_ACTIVE_ADDR
        lda #0
        sta VM_YIELD_FLAG
        pla                     ; 8c: parked child's slot, or $FF
        tax
        ; A dead caller (vm_nest_pop) runs no further this turn and must not
        ; have a PC or eval stack written back into what may now be another
        ; script's slot: YIELD_DEAD ends the dispatch loop with no write-back.
        lda NEST_PENDING_CALLEE
        beq @caller_alive
        lda #YIELD_DEAD_K
        sta VM_YIELD_FLAG
        rts
@caller_alive:
        ; Frozen caller?  runScriptNested resumes the caller only if its
        ; freezeCount is 0: a callee that opens a cutscene freezes it.  End
        ; its turn with the PC written back (YIELD_YIELD keeps the freeze
        ; bit); it resumes once unfrozen.  ZP_PTR = caller's slot (step 10).
        ldy #2                  ; SLOT_OFF_STATE
        lda (ZP_PTR_LO),y
        bpl @not_frozen
        lda #1                  ; YIELD_YIELD
        sta VM_YIELD_FLAG
        rts
@not_frozen:
        inx
        beq @ca_rts             ; $FF: the callee really yielded
        dex
        ; 8c: park the caller on its child.  ZP_PTR = caller's slot (step 10).
        txa
        ldy #4                  ; SLOT_OFF_DELAY_LO = child slot
        sta (ZP_PTR_LO),y
        dey                     ; SLOT_OFF_WAIT_TYPE
        lda #WAIT_NESTCHILD_K
        sta (ZP_PTR_LO),y
        dey                     ; SLOT_OFF_STATE
        lda #2                  ; SLOT_WAITING
        sta (ZP_PTR_LO),y
        lda #1                  ; YIELD_YIELD: end the caller's turn
        sta VM_YIELD_FLAG
@ca_rts:
        rts
@no_caller:
        pla                     ; 8c's child slot: no caller waits for it
        lda #0
        sta GSCRIPT_ACTIVE_ADDR
        sta VM_YIELD_FLAG
        rts

; =============================================================================
; void __fastcall__ vm_run_one_slot(u8 slot_idx)
; Run slot[slot_idx] until it yields, delays or stops; the caller has checked
; it is SLOT_RUNNING.  Restores, runs and saves its eval stack, writes its PC
; back, applies the yield (DELAY -> SLOT_DELAYED with the 16-bit count, STOP
; -> vm_slot_stop), and puts SCRIPT_BASE back to the room base after a
; streaming slot.  ACTIVE_SLOT is the entry index again on return.
;
; Input: A = slot index (cc65 fastcall).
; Clobbers: A, X, Y, ZP $F7-$F8, plus everything vm_step_impl touches.
; =============================================================================
SCRIPT_BASE_SAVE_LO   = $CF70   ; room-script base, set at room-load time
SCRIPT_BASE_SAVE_HI   = $CF71
SLOT_DELAYED_K        = 3

_vm_run_one_slot:
        sta ACTIVE_SLOT          ; ACTIVE_SLOT := slot_idx
        pha                      ; entry index, restored at exit: a CHAIN_GLOBAL
                                 ; tail call moves ACTIVE_SLOT (vm_switch_to_slot)
.ifdef SLOTPROF
        tax                      ; every slot service passes through here
        inc SLOTPROF_TAB,x
.endif

        ; Restore eval stack (uses ACTIVE_SLOT to pick save area)
        jsr _vm_eval_stack_restore

        ; Load slot base into ZP_PTR
        ldx ACTIVE_SLOT
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI

        ; Load PC (offsets 0/1) into VM_PC_LO/HI
        ldy #0
        lda (ZP_PTR_LO),y
        sta VM_PC_LO
        iny
        lda (ZP_PTR_LO),y
        sta VM_PC_HI

        ; Read bank (offset 6) → GSCRIPT_ACTIVE
        ldy #6
        lda (ZP_PTR_LO),y
        sta GSCRIPT_ACTIVE_ADDR
        beq @no_initial_fill
        lda ACTIVE_SLOT
        jsr _gscript_fill_buffer
@no_initial_fill:

        ; Reset yield flag and per-slot opcode budget
        lda #0
        sta VM_YIELD_FLAG
        sta VM_OPCODE_COUNT_ADDR

@dispatch_loop:
        lda GSCRIPT_ACTIVE_ADDR
        beq @no_refill_check
        lda ACTIVE_SLOT
        jsr _gscript_check_refill
@no_refill_check:
        jsr _vm_step_impl
.ifdef VMTRACE
        jsr _vmtrace_emit       ; DEBUG trace ring (vm/vm_trace.s)
.endif
        inc VM_OPCODE_COUNT_ADDR
.ifdef SLOTPROF
        ; Counts this loop only, not vm_run_slot_until_idle's (no room for a
        ; second hook): cycles/opcode from it is an upper bound.
        inc SLOTPROF_OPS         ; DEBUG: 16-bit whole-VM opcode counter
        bne :+
        inc SLOTPROF_OPS+1
:
.endif
        lda VM_YIELD_FLAG
        beq @dispatch_loop      ; YIELD_NONE → keep stepping

        ; Yielded: save eval stack, store PC back, apply disposition.
        ; YIELD_DEAD (the script was stopped or replaced while under a nested
        ; callee) writes nothing back.
        lda VM_YIELD_FLAG
        cmp #YIELD_DEAD_K
        beq @yield_done
        pha                     ; preserve yield flag across save
        jsr _vm_eval_stack_save

        ; Reload slot base — eval_stack_save may have clobbered ZP_PTR
        ldx ACTIVE_SLOT
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI

        ; Persist PC into slot record
        ldy #0
        lda VM_PC_LO
        sta (ZP_PTR_LO),y
        iny
        lda VM_PC_HI
        sta (ZP_PTR_LO),y

        pla                     ; A = yield flag
        cmp #YIELD_DELAY_K
        bne @check_stop
        ; YIELD_DELAY: STATE = SLOT_DELAYED, DELAY = VM_DELAY_COUNT (16-bit).
        lda #SLOT_DELAYED_K
        ldy #2
        sta (ZP_PTR_LO),y
        lda VM_DELAY_COUNT
        ldy #4
        sta (ZP_PTR_LO),y
        lda VM_DELAY_COUNT_HI
        iny
        sta (ZP_PTR_LO),y
        jmp @yield_done
@check_stop:
        cmp #YIELD_STOP_K
        bne @yield_done
        jsr _vm_slot_stop
@yield_done:

        ; If slot was streaming, restore SCRIPT_BASE to room-script base
        ; so the next slot's room-local script reads from the right buffer.
        lda GSCRIPT_ACTIVE_ADDR
        beq @ros_done
        lda SCRIPT_BASE_SAVE_LO
        sta SCRIPT_BASE_LO
        lda SCRIPT_BASE_SAVE_HI
        sta SCRIPT_BASE_HI
@ros_done:
        pla
        sta ACTIVE_SLOT          ; back to the slot we were asked to run
        rts

; =============================================================================
; void __fastcall__ vm_switch_to_slot(u8 slot)
; Make `slot` the running script of the CURRENT dispatch loop, in place of
; whatever ACTIVE_SLOT was: restore its eval stack, load its PC, mark it
; didexec, and set up streaming or the room script base.  The dispatch loop
; that ran the opcode continues in the new slot.
;
; OP_CHAIN_GLOBAL's tail call.  ScummVM's chainScript runs the chained
; script at once, inside the caller's turn, and MI1's scripts rely on that:
; anything run in between can rewrite the arguments staged in globals.  A
; tail call costs no nest frame.
;
; The caller's slot must already be stopped; its eval stack is abandoned.
; Input: A = slot index.  Clobbers: A, X, Y, ZP_PTR.
; =============================================================================
.export _vm_switch_to_slot
_vm_switch_to_slot:
        sta ACTIVE_SLOT
        jsr _vm_eval_stack_restore
        ldx ACTIVE_SLOT
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #0
        lda (ZP_PTR_LO),y
        sta VM_PC_LO
        iny
        lda (ZP_PTR_LO),y
        sta VM_PC_HI
        ldy #SLOT_OFF_WAIT_TYPE_K
        lda #DIDEXEC_K
        sta (ZP_PTR_LO),y
        ldy #6
        lda (ZP_PTR_LO),y
        sta GSCRIPT_ACTIVE_ADDR
        beq @sw_room
        lda ACTIVE_SLOT
        jmp _gscript_fill_buffer ; streaming: sets SCRIPT_BASE for the window
@sw_room:
        lda SCRIPT_BASE_SAVE_LO  ; room-local: the bundle's script base
        sta SCRIPT_BASE_LO
        lda SCRIPT_BASE_SAVE_HI
        sta SCRIPT_BASE_HI
        rts

; =============================================================================
; void vm_run_all_slots(void)
; Top-level scheduler: vm_run_one_slot on each SLOT_RUNNING slot not yet run
; this frame, round-robin, up to the budget below.  The loop index is
; ACTIVE_SLOT itself (vm_run_one_slot restores it).
; =============================================================================
VM_NUM_SLOTS_K = 16

; ---------------------------------------------------------------------------
; Round-robin slot budget: at most N running slots per tick, resuming where
; the last tick stopped.  One byte: hi nibble = budget (0 = default, so junk
; cannot wedge the VM), lo nibble = cursor.  Poke the hi nibble to retune live
; (`> cf91 3x` = budget 3).
;
; The default is unthrottled, and should stay so.  Throttling raises the
; pass rate, but a click is a chain of scripts each waiting its turn, so what
; a player feels is the per-slot rate, fps(budget) x budget / running slots,
; and measured that only falls: budget 1 bought 2.3x fps for a 7x share loss.
; A policy that favours newly runnable slots could keep the fps win; not
; attempted.
;
; The scan/budget counters ride the 6502 stack across vm_run_one_slot: a
; script can start a walk, whose BFS scratch reaches $03BF.
; ---------------------------------------------------------------------------
VM_RR_STATE    = $CF91          ; hi nibble budget, lo nibble cursor
VM_RR_DEFAULT  = 15             ; no throttle (see above)

; Set by MAIN (vm_msg_tick.s) on a pass where the screen scrolled outside a
; cutscene: that tick services one running script, so scrolling stays smooth
; (script time is untouched: phase 1 still counts delays every tick).
VM_SCROLL_BUDGET = $1BF5


_vm_run_all_slots:
        ; New frame: clear every slot's didexec mark (ScummVM runAllScripts).
        ldx #VM_NUM_SLOTS_K-1
@clr_didexec:
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #SLOT_OFF_WAIT_TYPE_K
        lda (ZP_PTR_LO),y
        cmp #DIDEXEC_K
        bne :+
        lda #0
        sta (ZP_PTR_LO),y
:       dex
        bpl @clr_didexec
        lda VM_RR_STATE
        and #$0F
        sta ACTIVE_SLOT         ; resume where the last tick stopped
        lda VM_RR_STATE
        lsr a
        lsr a
        lsr a
        lsr a                   ; budget
        bne :+
        lda #VM_RR_DEFAULT      ; 0 = uninitialised -> default (never wedge)
:       ldx VM_SCROLL_BUDGET    ; screen scrolling (MAIN, vm_msg_tick.s):
        beq :+
        lda #1                  ;   one running script per tick
:       ora #$F0                ; pack: hi nibble = 15 scan steps left
        pha
@slot_loop:                     ; stack top = (scan << 4) | budget
        ldx ACTIVE_SLOT
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #2                  ; SLOT_OFF_STATE
        lda (ZP_PTR_LO),y
        cmp #SLOT_RUNNING_K
        bne @next_slot
        ldy #SLOT_OFF_WAIT_TYPE_K
        lda (ZP_PTR_LO),y
        cmp #DIDEXEC_K
        beq @next_slot          ; ran nested this frame: it has had its turn
        lda ACTIVE_SLOT
        jsr _vm_run_one_slot
        pla
        sec
        sbc #1                  ; budget-- (low nibble; it was >= 1)
        pha
        and #$0F
        beq @stop               ; budget spent -> resume here next tick
@next_slot:
        inc ACTIVE_SLOT
        lda ACTIVE_SLOT
        and #VM_NUM_SLOTS_K-1   ; wrap the cursor
        sta ACTIVE_SLOT
        pla
        sec
        sbc #$10                ; scan--
        pha
        bcs @slot_loop          ; borrow out of the scan nibble = all 16 seen
                                ; (not `cmp #$10`: one short, the cursor never
                                ; rotates and one slot starves forever)
@stop:
        pla                     ; drop the packed counter
        lda VM_RR_STATE
        and #$F0                ; keep the budget nibble
        sta VM_RR_STATE
        lda ACTIVE_SLOT
        clc
        adc #1                  ; next tick starts AFTER the last one serviced
        and #$0F
        ora VM_RR_STATE
        sta VM_RR_STATE
        rts

; =============================================================================
; void vm_copy_args_to_locals(void)
;
; Copy Global[20..23] ($CC48-$CC4F), the staged args, into Local[0..3] of
; LAST_INIT_SLOT, as SCUMM's runScript(script, args).  Global scripts get
; this from the converter's prologue; a room-local script has none, so every
; path that starts one with args calls this (vm_start_local_nested_impl,
; OP_START_SCRIPT_V).  Unconditional: with no args staged, the callee gets
; whatever Global[20..23] last held, as global scripts do.
; =============================================================================
.export _vm_copy_args_to_locals
_vm_copy_args_to_locals:
        ldx LAST_INIT_SLOT
        lda local_base_lo,x
        sta ZP_PTR_LO
        lda local_base_hi,x
        sta ZP_PTR_HI
        ldy #7
@cal:   lda $CC48,y
        sta (ZP_PTR_LO),y
        dey
        bpl @cal
        rts

; =============================================================================
; u8 vm_find_and_init_slot(void)
; Find an inactive slot (0..15; direction below) and initialize it.
; Input (set by C caller before call):
;   $CF54 = PC_LO  (script offset lo, or 0 for global)
;   $CF55 = PC_HI  (script offset hi, or 0 for global)
;   $CFE0 = bank   (0 for local script, bank# for global)
;   $0335 = rom_off_lo  (only used when bank != 0)
;   $0336 = rom_off_hi  (only used when bank != 0)
;   $0337 = msg_off_lo  (only used when bank != 0)
;   $0338 = msg_off_hi  (only used when bank != 0)
; Returns: A=0 (success), A=1 (all slots busy). X=0 for cc65 ABI.
; =============================================================================
INIT_BANK = $CFE0
INIT_SCRIPT_ID = $0339
; Slot-scan direction (0 = ascend, $0F = descend via EOR).  Reuses
; TEMP_RESULT_LO, which no one holds across this call.
ALLOC_DIR_MASK = $CF52
; Set when the caller has stopped its own slot (startScript of itself); the
; start opcode reads it after the nested run to halt the dead caller.
VM_SELF_RESTART = $CFF0
VM_PENDING_MSG_OWNER = $19C2 ; romcall.h: slot that set VM_PENDING_MSG raw
DLG_OWNER_SLOT = $1DAC       ; slot that ran DIALOGUE_BEGIN (vm_rom.c)
SCRIPT_ID_TABLE = $1688      ; 16 bytes: script_id per slot

.ifdef ORPHANTRACE
; ----------------------------------------------------------------------------
; ot_thunk (DEBUG) - jump to the orphan-ring emitter in MAIN's LOWCODE via
; OT_VECTOR ($DFBC, published by install_trampoline).  A plain indirect JMP
; (LOWCODE is RAM with the cart mapped): it preserves A, X and flags, and
; adds no stack level, so ot_emit can read the hooked routine's own caller.
; See game/orphan_trace_main.s.
; ----------------------------------------------------------------------------
ot_thunk:
        jmp (OT_VECTOR)
.endif

_vm_find_and_init_slot:
        ; Non-recursive runScript: stop any slot already running this id
        ; (ScummVM `if (!recursive) stopScript(script)`).  Id 0 (room-object
        ; verb scripts, which may coexist) is exempt.  vm_stop_script takes
        ; its target in INIT_BANK, so the bank is saved around it.
        lda INIT_SCRIPT_ID
        beq @no_kill
        ldx INIT_BANK
        sta INIT_BANK
        txa
        pha
        jsr _vm_stop_script
        pla
        sta INIT_BANK
@no_kill:
        ; --- Self-restart ---------------------------------------------------
        ; ACTIVE_SLOT inactive mid-opcode means the running script just
        ; stopped itself (a STOP_SCRIPT of itself, or the kill above): SCUMM's
        ; runScript self-restart, a fresh instance from the top.  The new
        ; instance must not take the dead caller's slot, or the caller's halt
        ; (vm_slot_stop) would clear it; the start opcode halts the caller.
        lda #0
        sta VM_SELF_RESTART
        ldx ACTIVE_SLOT
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #2
        lda (ZP_PTR_LO),y
        bne @not_self_restart
        lda #1
        sta VM_SELF_RESTART
@not_self_restart:
        ; -------------------------------------------------------------------
        ; Allocation direction: room-local scripts (id >= 200) take slots
        ; high-first, everything else low-first, so a room full of animation
        ; scripts does not push the click/verb chain into high slots, whose
        ; run order breaks its same-tick hand-offs.  Both directions scan
        ; all 16 slots.
        lda #0
        sta ALLOC_DIR_MASK
        lda INIT_SCRIPT_ID
        cmp #200
        bcc @dir_set            ; < 200 → ascend (mask 0)
        lda #$0F
        sta ALLOC_DIR_MASK      ; >= 200 → descend (15..0)
@dir_set:
        ldx #0                  ; Loop counter 0..15
@find_loop:
        txa
        eor ALLOC_DIR_MASK
        tax                     ; X = candidate slot (undone at @skip_active)
        ; On a self-restart, skip the caller's own (now-dead) slot.
        lda VM_SELF_RESTART
        beq @no_self_skip
        cpx ACTIVE_SLOT
        beq @skip_active
@no_self_skip:
        ; Load slot base address
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ; Check STATE (offset +2) == SLOT_INACTIVE (0)
        ldy #2
        lda (ZP_PTR_LO),y
        beq @found              ; A==0 means inactive (X = real slot index)
@skip_active:
        txa
        eor ALLOC_DIR_MASK
        tax                     ; X = loop counter again
        inx
        cpx #16
        bne @find_loop
@busy:
        ; All slots busy.  Reset INIT_FREEZE_PROOF, as the success path does,
        ; so it cannot leak into the next allocation.
        lda #0
        sta INIT_FREEZE_PROOF
        lda #1
        ldx #0                  ; cc65 ABI
        rts

@found:
        ; X = slot index, ZP_PTR = slot base
        ; Write PC (offset +0, +1)
        ldy #0
        lda $CF54               ; PC_LO
        sta (ZP_PTR_LO),y
        iny
        lda $CF55               ; PC_HI
        sta (ZP_PTR_LO),y
        ; Write STATE=RUNNING (offset +2)
        ldy #2
        lda #1                  ; SLOT_RUNNING
        sta (ZP_PTR_LO),y
        ; Write WAIT_TYPE=0 (offset +3)
        iny
        lda #0
        sta (ZP_PTR_LO),y
        ; Write DELAY_LO=0 (offset +4), DELAY_HI=0 (offset +5)
        iny
        sta (ZP_PTR_LO),y
        iny
        sta (ZP_PTR_LO),y
        ; Write bank (offset +6)
        ldy #6
        lda INIT_BANK
        sta (ZP_PTR_LO),y

        ; Write script_id to per-slot table
        lda INIT_SCRIPT_ID
        sta SCRIPT_ID_TABLE,x

        ; A fresh script does not own its slot's previous occupant's line:
        ; the message router (vm_rom.c) gates on VM_PENDING_MSG_OWNER, a slot
        ; number, and a slot freed and reused in one tick would re-route the
        ; old script's raw message as its own (carried items' Look-at).
        cpx VM_PENDING_MSG_OWNER
        bne :+
        lda #$FF
        sta VM_PENDING_MSG_OWNER
:
        ; Same for the dialogue menu's owner: dlg_cmd.s tears the menu down
        ; when that slot goes idle, which a slot reused in one tick never
        ; does.  $FF = no owner, so the next dlg_cmd_tick tears it down.
        cpx DLG_OWNER_SLOT
        bne :+
        lda #$FF
        sta DLG_OWNER_SLOT
:

.ifdef ORPHANTRACE
        ; DEBUG: log the allocation and our caller.  Relies on the stack
        ; depth here equalling the entry depth (vm/orphan_trace.s).
        lda #OT_EV_ALLOC
        jsr ot_thunk
.endif

        ; Freeze-proof bit from INIT_FREEZE_PROOF (not INIT_BANK: streaming
        ; room scripts have a bank too).  LO/HI mask by slot.
        lda INIT_FREEZE_PROOF
        beq @clear_global_bit
        ; Global script (START_GLOBAL/CHAIN_GLOBAL): set bit N
        cpx #8
        bcs @set_gm_hi
        lda VM_SLOT_FREEZE_PROOF_MASK
        ora bit_masks,x
        sta VM_SLOT_FREEZE_PROOF_MASK
        jmp @set_gm_done
@set_gm_hi:
        lda VM_SLOT_FREEZE_PROOF_MASK_HI
        ora bit_masks,x
        sta VM_SLOT_FREEZE_PROOF_MASK_HI
@set_gm_done:
        lda #0
        sta INIT_FREEZE_PROOF      ; reset flag
        jmp @check_rom_off
@clear_global_bit:
        ; Non-global script: clear bit N
        cpx #8
        bcs @clr_gm_hi
        lda bit_masks,x
        eor #$FF
        and VM_SLOT_FREEZE_PROOF_MASK
        sta VM_SLOT_FREEZE_PROOF_MASK
        jmp @clr_gm_done
@clr_gm_hi:
        lda bit_masks,x
        eor #$FF
        and VM_SLOT_FREEZE_PROOF_MASK_HI
        sta VM_SLOT_FREEZE_PROOF_MASK_HI
@clr_gm_done:

@check_rom_off:
        ; If bank != 0 (global or streaming), write ROM offset and MSG offset
        lda INIT_BANK
        beq @clear_locals       ; bank==0 means local, skip ROM/MSG

        ; Write ROM offset via rom_off table
        lda rom_off_lo,x
        sta ZP_PTR_LO
        lda rom_off_hi,x
        sta ZP_PTR_HI
        ldy #0
        lda $0335               ; rom_off_lo
        sta (ZP_PTR_LO),y
        iny
        lda $0336               ; rom_off_hi
        sta (ZP_PTR_LO),y

        ; Write MSG offset via msg_off table
        lda msg_off_lo,x
        sta ZP_PTR_LO
        lda msg_off_hi,x
        sta ZP_PTR_HI
        ldy #0
        lda $0337               ; msg_off_lo
        sta (ZP_PTR_LO),y
        iny
        lda $0338               ; msg_off_hi
        sta (ZP_PTR_LO),y

@clear_locals:
        ; Clear low-half locals (idx 0-3): 8 bytes for this slot
        lda local_base_lo,x
        sta ZP_PTR_LO
        lda local_base_hi,x
        sta ZP_PTR_HI
        lda #0
        ldy #7
@clear_loop:
        sta (ZP_PTR_LO),y
        dey
        bpl @clear_loop

        ; Clear high-half locals (idx 4-6): 6 bytes for this slot
        lda high_local_base_lo,x
        sta ZP_PTR_LO
        lda high_local_base_hi,x
        sta ZP_PTR_HI
        lda #0
        ldy #5
@clear_loop_hh:
        sta (ZP_PTR_LO),y
        dey
        bpl @clear_loop_hh
        ; No Local[7+] frame (A=0).  The one place a slot becomes active, so
        ; it also frees the previous script's frame (vm_local_frames.inc).
        sta LF_MAP,x

        ; Clear the slot's eval-stack save area + STACKPTR_SAVE.  Phase 1
        ; clears inactive slots once per tick, but a slot reused within the
        ; tick would otherwise start with its previous owner's stack.

        lda save_base_lo,x
        sta ZP_PTR_LO
        lda save_base_hi,x
        sta ZP_PTR_HI
        lda #0
        ldy #15
@clear_save:
        sta (ZP_PTR_LO),y
        dey
        bpl @clear_save
        lda #0
        sta STACKPTR_SAVE,x

        ; Save slot index for vm_chain_restore_locals
        stx LAST_INIT_SLOT

        ; Success: return 0
        lda #0
        ldx #0                  ; cc65 ABI
        rts

; =============================================================================
; void vm_is_script_running(void)
; Checks if any active slot is running the script specified in $CFE0.
; Output: VM_GLOBAL_VAL_LO = 0 (not running) or 1 (running)
;         VM_GLOBAL_VAL_HI = 0
; =============================================================================
_vm_is_script_running:
        lda #0
        sta VM_GLOBAL_VAL_HI
        ldx #0                  ; Start at slot 0
@isr_loop:
        ; Load slot base address
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ; Check STATE (offset +2) != INACTIVE (0)
        ldy #2
        lda (ZP_PTR_LO),y
        beq @isr_next           ; Slot inactive, skip
        ; Check script_id_table[X] == target
        lda SCRIPT_ID_TABLE,x
        cmp $CFE0               ; target script_id
        beq @isr_found
@isr_next:
        inx
        cpx #16
        bne @isr_loop
        ; Not found
        lda #0
        sta VM_GLOBAL_VAL_LO
        rts
@isr_found:
        lda #1
        sta VM_GLOBAL_VAL_LO
        rts

; =============================================================================
; void vm_stop_script(void)
; Stops any script matching script_id at $CFE0. Scans SCRIPT_ID_TABLE and
; sets matching slot STATE to INACTIVE (0).
; =============================================================================
_vm_stop_script:
        ldx #0
@ss_loop:
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #2
        lda (ZP_PTR_LO),y
        beq @ss_next            ; Slot inactive, skip
        lda SCRIPT_ID_TABLE,x
        cmp $CFE0               ; target script_id
        bne @ss_next
.ifdef ORPHANTRACE
        lda #OT_EV_STOPSCR      ; DEBUG: before the clear
        jsr ot_thunk
.endif
        ; Found: set STATE to 0 (INACTIVE)
        lda #0
        ldy #2
        sta (ZP_PTR_LO),y
        sta SCRIPT_ID_TABLE,x   ; Clear stale script_id
        ; Drop any override the victim registered (preserves X).
        jsr _vm_slot_release_override
        ; Clear the freeze-proof bit (LO/HI mask by X).
        cpx #8
        bcs @ss_gm_hi
        lda bit_masks,x
        eor #$FF
        and VM_SLOT_FREEZE_PROOF_MASK
        sta VM_SLOT_FREEZE_PROOF_MASK
        jmp @ss_next
@ss_gm_hi:
        lda bit_masks,x
        eor #$FF
        and VM_SLOT_FREEZE_PROOF_MASK_HI
        sta VM_SLOT_FREEZE_PROOF_MASK_HI
@ss_next:
        inx
        cpx #16
        bne @ss_loop
        rts

; =============================================================================
; u8 vm_putact_enqueue(void)   __fastcall__ (cc65 u8 return: A = value, X = 0)
;
; Enqueue one PUTACT entry: actor $CF56, x/room $02ED, y $02EE/$02EF.
; Returns 0 = enqueued, 1 = queue full (nothing written).  The caller must
; then yield without advancing the PC, so the opcode re-runs next tick after
; the game loop drains; putActor and putActorInRoom both re-enter cleanly.
; Never drop the entry instead: the placement would silently vanish.
;
; Queue in EasyFlash cart RAM; keep in sync with romcall.h (PUTACT block) and
; game/drain_putact.s.
PUTACT_COUNT = $DF7A
PUTACT_BASE  = $DF7B
PUTACT_DEPTH = 12
VM_PENDING_WALK = $CF65   ; romcall.h: walk mailbox (actor id, 0 = none)

_vm_putact_enqueue:
        ldx PUTACT_COUNT
        cpx #PUTACT_DEPTH
        bcs @pq_full            ; no room — refuse, caller retries next tick
        ; Compute offset: X * 4  (X < 12, so max 44 — no page concerns)
        txa
        asl a
        asl a
        tax
        lda $CF56               ; actor_id (or actor_id | 0x80 for room mode)
        sta PUTACT_BASE,x
        lda $02ED               ; x_lo (or room_id for room mode)
        sta PUTACT_BASE+1,x
        lda $02EE               ; y_lo
        sta PUTACT_BASE+2,x
        lda $02EF               ; y_hi
        sta PUTACT_BASE+3,x
        inc PUTACT_COUNT
        ; ScummVM's putActor stops a moving actor.  A walk queued this tick
        ; still sits in the mailbox (the main loop drains it after the PUTACT
        ; queue) and would otherwise start after the put; drain_putact.s
        ; @set_ego stops a walk already running.
        lda $CF56               ; actor (bit 7 = putActorInRoom: left alone)
        cmp VM_PENDING_WALK
        bne :+
        lda #0
        sta VM_PENDING_WALK
:       ldx #0                  ; cc65 u8 return: X must be 0 ...
        lda #0                  ; ... and A last, so Z describes the result
        rts                     ;     (cc65 may emit a bare `beq` after the jsr)
@pq_full:
        ldx #0
        lda #1
        rts

; =============================================================================
; void vm_handle_getdist(void)
; OP_GETDIST handler: both thing_a and thing_b from eval stack (1-byte opcode).
; Pop order: thing_b first (top of stack), then thing_a.
; Write to comm, mark pending, advance PC+1, set WAITING+WAIT_GETDIST.
; =============================================================================
VM_GETDIST_THING_A_LO  = $0C12
VM_GETDIST_THING_A_HI  = $0C13
VM_GETDIST_THING_B_LO  = $0C14
VM_GETDIST_THING_B_HI  = $0C15
VM_GETDIST_RESULT      = $19C0  ; $FF = pending
VM_GETDIST_OWNER       = $CFF7  ; slot that queued the current getDist ($FF = none):
                                ; phase 1 delivers only to it
VM_PC_LO            = $CF4E
VM_PC_HI            = $CF4F
VM_YIELD_FLAG       = $CF58
VM_DELAY_COUNT      = $CF59
VM_DELAY_COUNT_HI   = $CF9A      ; delay frames hi
SLOT_WAITING        = 2
WAIT_GETDIST_VAL    = 14
YIELD_YIELD_VAL     = 1

_vm_handle_getdist:
        ; Serialize getDist: the things and the result are one shared
        ; VM<->game channel, and the result is written before the waiting
        ; slot consumes it (a tick later).  So while ANY slot waits on
        ; WAIT_GETDIST, yield and retry; testing the result byte is not enough.
        ldx #0
@scan:  lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #2                   ; SLOT_OFF_STATE
        lda (ZP_PTR_LO),y
        cmp #SLOT_WAITING
        bne @next
        iny                      ; SLOT_OFF_WAIT_TYPE
        lda (ZP_PTR_LO),y
        cmp #WAIT_GETDIST_VAL
        beq @busy
@next:  inx
        cpx #16
        bne @scan
        jmp @free                ; nobody waiting → this slot owns the channel
@busy:  lda #YIELD_YIELD_VAL
        sta VM_YIELD_FLAG
        rts
@free:
        jsr _vm_eval_pop         ; pop thing_b (top of stack) — 16-bit
        lda VM_GLOBAL_VAL_LO
        sta VM_GETDIST_THING_B_LO
        lda VM_GLOBAL_VAL_HI
        sta VM_GETDIST_THING_B_HI
        jsr _vm_eval_pop         ; pop thing_a — 16-bit
        lda VM_GLOBAL_VAL_LO
        sta VM_GETDIST_THING_A_LO
        lda VM_GLOBAL_VAL_HI
        sta VM_GETDIST_THING_A_HI
        lda ACTIVE_SLOT          ; record owner slot so Phase 1 can't deliver
        sta VM_GETDIST_OWNER     ; the result to anyone else
        lda #$FF
        sta VM_GETDIST_RESULT    ; pending (0xFF = not ready)
        ; Advance PC by 1
        inc VM_PC_LO
        bne :+
        inc VM_PC_HI
:       ; Set WAITING with WAIT_GETDIST
        lda #WAIT_GETDIST_VAL
        sta VM_GLOBAL_VAL_LO
        lda #SLOT_WAITING
        jsr _vm_set_slot_state
        lda #YIELD_YIELD_VAL
        sta VM_YIELD_FLAG
        rts

; =============================================================================
; void vm_handle_delay_var(void)
; OP_DELAY_VAR handler: pop 16-bit delay from stack, write directly to slot's
; delay fields, set state to SLOT_DELAYED, advance PC, yield.
; =============================================================================
SLOT_DELAYED = 3

_vm_handle_delay_var:
        jsr _vm_eval_pop         ; pop -> VM_GLOBAL_VAL_LO/HI
        ; Write delay directly to slot's delay_lo/delay_hi
        ldx ACTIVE_SLOT
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #4                   ; SLOT_OFF_DELAY_LO
        lda VM_GLOBAL_VAL_LO
        sta (ZP_PTR_LO),y
        iny                      ; SLOT_OFF_DELAY_HI
        lda VM_GLOBAL_VAL_HI
        sta (ZP_PTR_LO),y
        ; Set state to DELAYED
        ldy #2
        lda #SLOT_DELAYED
        sta (ZP_PTR_LO),y
        ; Advance PC by 1
        inc VM_PC_LO
        bne :+
        inc VM_PC_HI
:       ; Save PC back to slot
        ldy #0
        lda VM_PC_LO
        sta (ZP_PTR_LO),y
        iny
        lda VM_PC_HI
        sta (ZP_PTR_LO),y
        ; Signal yield
        lda #YIELD_YIELD_VAL
        sta VM_YIELD_FLAG
        rts

; =============================================================================
; void vm_freeze_scripts(void)
; Freeze every live slot except the active one and the freeze-proof ones by
; setting bit 7 of STATE (their state compares then fail).  Called from the
; outermost CUTSCENE only (OP_CUTSCENE skips when one is active).
;
; BAND-AID: VM_SLOT_FREEZE_PROOF_MASK(_HI) marks every script started as a
; global freeze-proof, a coarse stand-in for SCUMM's per-script
; freezeResistant bit.  It is over-broad (sentence state can be torn down
; mid-cutscene), but dropping it deadlocks global-driven cutscene chains.
; The proper fix, and a decision table for each INIT_FREEZE_PROOF site:
; docs/plans/plan_cutscene_freeze_per_script.md
; =============================================================================
ACTIVE_SLOT_ADDR = $CF4D

_vm_freeze_scripts:
        ldx #15
@floop:
        cpx ACTIVE_SLOT_ADDR
        beq @fnext
        ; Skip freeze-proof slots (LO mask 0-7, HI mask 8-15).
        cpx #8
        bcs @check_gm_hi
        lda VM_SLOT_FREEZE_PROOF_MASK
        and bit_masks,x
        bne @fnext              ; freeze-proof → don't freeze
        jmp @check_state
@check_gm_hi:
        lda VM_SLOT_FREEZE_PROOF_MASK_HI
        and bit_masks,x
        bne @fnext              ; freeze-proof → don't freeze
@check_state:
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #2                  ; SLOT_OFF_STATE
        lda (ZP_PTR_LO),y
        beq @fnext              ; skip inactive (0)
        ora #$80                ; set freeze bit
        sta (ZP_PTR_LO),y
@fnext:
        dex
        bpl @floop
        rts

; =============================================================================
; void vm_unfreeze_scripts(void)
; Clears bit 7 of STATE on all slots, restoring their original state.
; Called from ENDCUTSCENE (when counter reaches 0) and cutscene skip.
; =============================================================================
_vm_unfreeze_scripts:
        ldx #15
@uloop:
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #2                  ; SLOT_OFF_STATE
        lda (ZP_PTR_LO),y
        and #$7F                ; clear freeze bit
        sta (ZP_PTR_LO),y
        dex
        bpl @uloop
        rts

; =============================================================================
; Per-slot cutscene ownership (ScummVM's per-slot cutsceneOverride): which
; slots called CUTSCENE without a matching ENDCUTSCENE.  vm_slot_stop and
; vm_kill_room_slots decrement cutscene_active for a stopped owner.  Must
; stay out of $C000-$CB41, which a wide room's mask copy overwrites.

; =============================================================================
VM_CUTSCENE_OWNER    = $1DAE     ; LO byte: slots 0-7
VM_CUTSCENE_OWNER_HI = $DF11     ; HI byte: slots 8-15, cart RAM (see above)
VM_CUTSCENE_ACTIVE = $CFA5

; void vm_set_cutscene_bit(void) — set bit for ACTIVE_SLOT in OWNER LO/HI
_vm_set_cutscene_bit:
        ldx ACTIVE_SLOT_ADDR
        cpx #8
        bcs @set_hi
        lda bit_masks,x
        ora VM_CUTSCENE_OWNER
        sta VM_CUTSCENE_OWNER
        rts
@set_hi:
        lda bit_masks,x
        ora VM_CUTSCENE_OWNER_HI
        sta VM_CUTSCENE_OWNER_HI
        rts

; void vm_clear_cutscene_bit(void) — clear bit for ACTIVE_SLOT in OWNER LO/HI
_vm_clear_cutscene_bit:
        ldx ACTIVE_SLOT_ADDR
        cpx #8
        bcs @clr_hi
        lda bit_masks,x
        eor #$FF
        and VM_CUTSCENE_OWNER
        sta VM_CUTSCENE_OWNER
        rts
@clr_hi:
        lda bit_masks,x
        eor #$FF
        and VM_CUTSCENE_OWNER_HI
        sta VM_CUTSCENE_OWNER_HI
        rts

; =============================================================================
; Per-slot cutscene-resume PC: ScummVM's vm.cutScenePtr[].  Set by
; OP_BEGINOVERRIDE (vm_save_cutscene_ptr), cleared by OP_ENDOVERRIDE
; (vm_clear_cutscene_ptr), consumed by the skip key (vm_abort_cutscene_apply,
; from vm_tick_impl).
;
; 16 slots x 2 bytes at $1B00-$1B1F: the cc65 stack's initial sp (never
; written; the first push goes to $1AFF) up to COL_BANK_TABLE ($1B20).
; Must stay out of $C000-$CB41 (the wide-room mask copy), and any future
; loader blob that sweeps low RAM must preserve it.
; =============================================================================
CUTSCENE_PTR_LO = $1B00         ; 16 bytes, indexed by slot
CUTSCENE_PTR_HI = $1B10         ; 16 bytes, indexed by slot
VAR_OVERRIDE_GLOBAL = $CC2A     ; Global[5] = VAR_OVERRIDE (lo byte at +0)
VM_OVERRIDE_ADDR_LO = $CFA7     ; written by OP_BEGINOVERRIDE in vm_rom.c
VM_OVERRIDE_ADDR_HI = $CFA8

; void vm_save_cutscene_ptr(void)
; CUTSCENE_PTR[ACTIVE_SLOT] = VM_OVERRIDE_ADDR (written by OP_BEGINOVERRIDE).
_vm_save_cutscene_ptr:
        ldx ACTIVE_SLOT_ADDR
        lda VM_OVERRIDE_ADDR_LO
        sta CUTSCENE_PTR_LO,x
        lda VM_OVERRIDE_ADDR_HI
        sta CUTSCENE_PTR_HI,x
        rts

; void vm_clear_cutscene_ptr(void)
; Zero CUTSCENE_PTR[ACTIVE_SLOT].  Called from OP_ENDOVERRIDE.
_vm_clear_cutscene_ptr:
        ldx ACTIVE_SLOT_ADDR
        lda #0
        sta CUTSCENE_PTR_LO,x
        sta CUTSCENE_PTR_HI,x
        rts

; u8 vm_abort_cutscene_apply(void)
; Skip key: find the lowest cutscene-owner slot with a registered override,
; resume it at CUTSCENE_PTR (STATE = RUNNING, wait cleared), clear its
; owner bit and pointer, decrement vm_cutscene_active (unfreezing at 0), and
; set Var[5] (VAR_OVERRIDE) = 1 for the script to branch on.
; Returns A = 1 on success, 0 if nothing was skippable (vm_rom.c ignores it).
_vm_abort_cutscene_apply:
        ldx #0
@scan_loop:
        cpx #8
        bcs @scan_hi
        lda bit_masks,x
        and VM_CUTSCENE_OWNER
        jmp @check_owner
@scan_hi:
        lda bit_masks,x
        and VM_CUTSCENE_OWNER_HI
@check_owner:
        beq @next
        ; Owner bit set; require a registered override (CUTSCENE_PTR != 0)
        lda CUTSCENE_PTR_LO,x
        ora CUTSCENE_PTR_HI,x
        bne @found
@next:
        inx
        cpx #16
        bcc @scan_loop
        ; No cutscene owner: a bare override is skippable too (ScummVM's
        ; abortCutscene acts on the pointer alone; MI2's SC_48).  Count up
        ; first so @after_clr's decrement leaves it unchanged.
        ldx #15
@bare:  lda CUTSCENE_PTR_LO,x
        ora CUTSCENE_PTR_HI,x
        bne @bare_found
        dex
        bpl @bare
        lda #0                  ; no skippable cutscene
        ldx #0
        rts
@bare_found:
        inc VM_CUTSCENE_ACTIVE

@found:
        ; X = winning slot.  Restore slot[X].PC from CUTSCENE_PTR[X].
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #0                  ; SLOT_OFF_PC_LO
        lda CUTSCENE_PTR_LO,x
        sta (ZP_PTR_LO),y
        iny
        lda CUTSCENE_PTR_HI,x   ; SLOT_OFF_PC_HI
        sta (ZP_PTR_LO),y
        iny                     ; Y = 2 (SLOT_OFF_STATE)
        lda #SLOT_RUNNING_K
        sta (ZP_PTR_LO),y
        iny                     ; Y = 3 (SLOT_OFF_WAIT_TYPE)
        lda #0
        sta (ZP_PTR_LO),y       ; clear pending wait
        ; Clear CUTSCENE_PTR[X] so a stray re-trigger doesn't double-fire.
        lda #0
        sta CUTSCENE_PTR_LO,x
        sta CUTSCENE_PTR_HI,x
        ; Clear cutscene-owner bit for slot X.
        cpx #8
        bcs @clr_hi
        lda bit_masks,x
        eor #$FF
        and VM_CUTSCENE_OWNER
        sta VM_CUTSCENE_OWNER
        jmp @after_clr
@clr_hi:
        lda bit_masks,x
        eor #$FF
        and VM_CUTSCENE_OWNER_HI
        sta VM_CUTSCENE_OWNER_HI
@after_clr:
        ; Decrement vm_cutscene_active (clamped at 0); unfreeze when 0.
        lda VM_CUTSCENE_ACTIVE
        beq @set_var_override
        sec
        sbc #1
        sta VM_CUTSCENE_ACTIVE
        bne @set_var_override
        jsr _vm_unfreeze_scripts
@set_var_override:
        ; Var[5] (VAR_OVERRIDE) = 1.  Globals are 16-bit lo/hi pairs.
        lda #1
        sta VAR_OVERRIDE_GLOBAL
        lda #0
        sta VAR_OVERRIDE_GLOBAL+1
        lda #1                  ; success
        ldx #0
        rts

; =============================================================================
; void vm_handle_getverbentry(void)
; OP_GET_VERB_ENTRY: Pop obj and verb from eval stack, write to comm area,
; mark pending, advance PC+1, set WAITING+WAIT_GETVERBENTRY.
; Stack: [obj, verb] -> (result pushed by Phase 1 when ready)
; =============================================================================
VM_GETVERB_OBJ_LO  = $CFBB
VM_GETVERB_OBJ_HI  = $CFBC
VM_GETVERB_VERB     = $CFBD
VM_GETVERB_RESULT   = $CFBE
WAIT_GETVERBENTRY   = 15

_vm_handle_getverbentry:
        jsr _vm_eval_pop         ; pop verb (top of stack) — 16-bit
        lda VM_GLOBAL_VAL_LO
        sta VM_GETVERB_VERB
        jsr _vm_eval_pop         ; pop obj — 16-bit
        lda VM_GLOBAL_VAL_LO
        sta VM_GETVERB_OBJ_LO
        lda VM_GLOBAL_VAL_HI
        sta VM_GETVERB_OBJ_HI
        lda #$FF
        sta VM_GETVERB_RESULT    ; pending (0xFF = not ready)
        ; Advance PC by 1
        inc VM_PC_LO
        bne :+
        inc VM_PC_HI
:       ; Set WAITING with WAIT_GETVERBENTRY
        lda #WAIT_GETVERBENTRY
        sta VM_GLOBAL_VAL_LO
        lda #SLOT_WAITING
        jsr _vm_set_slot_state
        lda #YIELD_YIELD_VAL
        sta VM_YIELD_FLAG
        rts

; =============================================================================
; void vm_chain_save_locals(void)
; Saves ACTIVE_SLOT's locals to two temp buffers:
;   Low-half  (idx 0-3): 8 bytes at $CFD4-$CFDB
;   High-half (idx 4-6): 6 bytes at $CF28-$CF2D
; Must be called before vm_find_and_init_slot clears the new slot's locals.
; =============================================================================
CHAIN_LOCALS_TMP    = $CFD4   ; 8 bytes temp (low-half)
CHAIN_LOCALS_TMP_HH = $CF28   ; 6 bytes temp (high-half, idx 4-6)
CHAIN_FRAME_TMP     = $CF2E   ; 1 byte: the slot's LF_MAP entry (Local[7+] frame)

_vm_chain_save_locals:
        ldx ACTIVE_SLOT
        ; Low-half
        lda local_base_lo,x
        sta ZP_PTR_LO
        lda local_base_hi,x
        sta ZP_PTR_HI
        ldy #7
@save:  lda (ZP_PTR_LO),y
        sta CHAIN_LOCALS_TMP,y
        dey
        bpl @save
        ; High-half
        lda high_local_base_lo,x
        sta ZP_PTR_LO
        lda high_local_base_hi,x
        sta ZP_PTR_HI
        ldy #5
@save_hh:
        lda (ZP_PTR_LO),y
        sta CHAIN_LOCALS_TMP_HH,y
        dey
        bpl @save_hh
        ; Local[7+]: the frame travels with the locals (restore moves it)
        lda LF_MAP,x
        sta CHAIN_FRAME_TMP
        rts

; =============================================================================
; void vm_chain_restore_locals(void)
; Copies saved locals (both halves) back onto the most recently initialized slot.
; Must be called after vm_find_and_init_slot.
; =============================================================================
_vm_chain_restore_locals:
        ldx LAST_INIT_SLOT
        ; Low-half
        lda local_base_lo,x
        sta ZP_PTR_LO
        lda local_base_hi,x
        sta ZP_PTR_HI
        ldy #7
@rest:  lda CHAIN_LOCALS_TMP,y
        sta (ZP_PTR_LO),y
        dey
        bpl @rest
        ; High-half
        lda high_local_base_lo,x
        sta ZP_PTR_LO
        lda high_local_base_hi,x
        sta ZP_PTR_HI
        ldy #5
@rest_hh:
        lda CHAIN_LOCALS_TMP_HH,y
        sta (ZP_PTR_LO),y
        dey
        bpl @rest_hh
        ; Local[7+] frame moves to the new slot.  The old slot (ACTIVE_SLOT,
        ; still RUNNING until the caller's vm_slot_stop) keeps a stale entry
        ; for that instant; it stops right after, which ends its claim.
        lda CHAIN_FRAME_TMP
        sta LF_MAP,x
        rts

LAST_INIT_SLOT = $CFDC

; =============================================================================
; vm_op_locals — OP_LOCALS ($A7, 1 byte): give ACTIVE_SLOT a Local[7+] frame.
; The converter puts it first in every script whose top local is >= 7.
;   * the slot already has one (moved here by chainScript): keep it;
;   * else take the first frame no active slot points at, and zero it;
;   * pool full: yield without advancing and retry next tick (the started
;     script waits, never the engine path that started it).
; A frame whose only claimants are inactive slots is free (lazy release,
; vm_local_frames.inc).  Scratch: TEMP_SCRATCH (candidate frame lo) and
; TEMP_BITNUM (scanned slot), opcode-local.
; =============================================================================
TEMP_SCRATCH = $CF54
TEMP_BITNUM  = $CF55
.export _vm_op_locals
.import _vm_inc_pc
_vm_op_locals:
        ldx ACTIVE_SLOT
        lda LF_MAP,x
        bne @done
        lda #<LF_BASE
@cand:  sta TEMP_SCRATCH
        ldy #15
@scan:  lda LF_MAP,y
        cmp TEMP_SCRATCH
        bne @next
        sty TEMP_BITNUM            ; slot Y points here: taken if it is active
        lda slot_base_lo,y
        sta ZP_PTR_LO
        lda slot_base_hi,y
        sta ZP_PTR_HI
        ldy #2                  ; STATE
        lda (ZP_PTR_LO),y
        ldy TEMP_BITNUM
        cmp #0
        bne @taken
@next:  dey
        bpl @scan
        lda TEMP_SCRATCH            ; free: claim and zero it
        sta LF_MAP,x
        sta ZP_PTR_LO
        lda #>LF_BASE
        sta ZP_PTR_HI
        ldy #LOCAL_FRAME_BYTES-1
        lda #0
@zero:  sta (ZP_PTR_LO),y
        dey
        bpl @zero
@done:  jmp _vm_inc_pc
@taken: lda TEMP_SCRATCH
        clc
        adc #LOCAL_FRAME_BYTES
        cmp #<(LF_BASE + LOCAL_FRAMES * LOCAL_FRAME_BYTES)
        bcc @cand
        lda #YIELD_YIELD_VAL    ; pool full: wait here
        sta VM_YIELD_FLAG
        rts

; =============================================================================
; Per-slot eval stack save/restore
;
; Save areas: slots 0-7 at $40BC-$413B (MAIN VMSTATE, vm/vm_main_state.s),
; slots 8-15 at $1608-$1687; depths in STACKPTR_SAVE.
; =============================================================================
EVAL_SAVE_BASE = $40BC          ; 128 bytes: slots 0-7 x 16 (8-15: save_base_*)
STACKPTR_SAVE  = $1699          ; 16 bytes: depth per slot
EVAL_STACK_BASE_SH = $40AC      ; Must match vm_fetch.s EVAL_STACK_BASE
STACK_PTR_SH       = $CF30      ; Must match vm_fetch.s STACK_PTR

; void vm_eval_stack_save(void)
; Saves the shared eval stack (16 bytes) and STACK_PTR to ACTIVE_SLOT's
; save area.  ACTIVE_SLOT >= 16 (NO_CALLER) saves nothing.
_vm_eval_stack_save:
        ldx ACTIVE_SLOT
        cpx #16
        bcs @bail_save
        ; Copy only the live entries (most yields are at depth 0).  Entries
        ; past the depth keep stale bytes; nothing reads them (restore is
        ; depth-bounded, phase 1 wakes write [0..1] and depth 1).  A corrupt
        ; depth > 8 copies all 8 but is saved raw.

        lda STACK_PTR_SH
        sta STACKPTR_SAVE,x     ; save depth (sta preserves Z from lda)
        beq @bail_save          ; depth 0 → nothing live to copy
        cmp #9
        bcc @sv_depth_ok
        lda #8                  ; clamp corrupt depth to full stack
@sv_depth_ok:
        asl                     ; entries → bytes (2 B/entry)
        tay
        dey                     ; Y = 2*depth - 1
        lda save_base_lo,x
        sta ZP_PTR_LO
        lda save_base_hi,x
        sta ZP_PTR_HI
@sv_loop:
        lda EVAL_STACK_BASE_SH,y
        sta (ZP_PTR_LO),y
        dey
        bpl @sv_loop
@bail_save:
        rts

; void vm_eval_stack_restore(void)
; Restores the shared eval stack and STACK_PTR from ACTIVE_SLOT's save area.
; Called before each slot runs.  ACTIVE_SLOT >= 16 restores nothing.
_vm_eval_stack_restore:
        ldx ACTIVE_SLOT
        cpx #16
        bcs @bail_restore
        ; Depth-bounded, as the save: entries past the depth hold the
        ; previous slot's leftovers, visible only to an underflow bug.
        lda STACKPTR_SAVE,x
        sta STACK_PTR_SH        ; restore depth (sta preserves Z from lda)
        beq @bail_restore       ; depth 0 → nothing live to load
        cmp #9
        bcc @rs_depth_ok
        lda #8                  ; clamp corrupt depth to full stack
@rs_depth_ok:
        asl                     ; entries → bytes
        tay
        dey                     ; Y = 2*depth - 1
        lda save_base_lo,x
        sta ZP_PTR_LO
        lda save_base_hi,x
        sta ZP_PTR_HI
@rs_loop:
        lda (ZP_PTR_LO),y
        sta EVAL_STACK_BASE_SH,y
        dey
        bpl @rs_loop
@bail_restore:
        rts

; =============================================================================
; void __fastcall__ gscript_fill_buffer(u8 slot_idx)
; Initial buffer fill for a streaming script slot.
; Sets BUF_ORIGIN = VM_PC, computes source = $8000 + rom_off + VM_PC,
; calls refill at $031C, sets SCRIPT_BASE = GSCRIPT_BUF - VM_PC.
; Input: A = slot index (0-15)
; Clobbers: A, X, Y, ZP $F7-$F9
; =============================================================================
_gscript_fill_buffer:
        tax
        ; Set BUF_ORIGIN = VM_PC
        lda VM_PC_LO
        sta GSCRIPT_BUF_ORIGIN_LO
        lda VM_PC_HI
        sta GSCRIPT_BUF_ORIGIN_HI
        ; Get bank from slot structure (offset +6)
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #6
        lda (ZP_PTR_LO),y
        sta $F9                 ; bank for refill
        ; Read rom_off and compute source = $8000 + rom_off + VM_PC
        lda rom_off_lo,x
        sta ZP_PTR_LO
        lda rom_off_hi,x
        sta ZP_PTR_HI
        ldy #0
        clc
        lda (ZP_PTR_LO),y      ; rom_off_lo value
        adc VM_PC_LO            ; + VM_PC_LO (carry set if overflow)
        pha                     ; save source_lo
        iny
        lda (ZP_PTR_LO),y      ; rom_off_hi value
        adc VM_PC_HI            ; + VM_PC_HI + carry from lo
        ora #$80                ; + $8000 base
        sta $F8                 ; source_hi
        pla
        sta $F7                 ; source_lo
        ; Call refill (copies 32 bytes from ROM to GSCRIPT_BUF)
        jsr $031C
        ; Set SCRIPT_BASE = GSCRIPT_BUF - VM_PC
        sec
        lda #<GSCRIPT_BUF
        sbc VM_PC_LO
        sta SCRIPT_BASE_LO
        lda #>GSCRIPT_BUF
        sbc VM_PC_HI
        sta SCRIPT_BASE_HI
        rts

; =============================================================================
; void __fastcall__ gscript_check_refill(u8 slot_idx)
; Check if buffer needs refill: the 16-bit travel distance
; d = VM_PC - BUF_ORIGIN must satisfy 0 <= d < 20, else refill (a
; backward jump borrows out of the high byte; >= 256 ahead leaves it
; nonzero).  If needed: updates BUF_ORIGIN, refills buffer, updates
; SCRIPT_BASE.  $FF in BUF_ORIGIN_HI is the invalidation sentinel and
; still forces a refill: d's high byte is then VM_PC_HI + 1 (or
; VM_PC_HI), which is zero only for VM_PC_HI = $FF - impossible for a
; script offset.
; Input: A = slot index (0-15)
; Clobbers: A, X, Y, ZP $F7-$F9
; =============================================================================
_gscript_check_refill:
        tax
        ; d = VM_PC - BUF_ORIGIN, 16-bit: hi != 0 is a backward jump or
        ; >= 256 ahead, so out of the window either way.
        sec
        lda VM_PC_LO
        sbc GSCRIPT_BUF_ORIGIN_LO
        tay                     ; Y = d lo (X holds the slot index)
        lda VM_PC_HI
        sbc GSCRIPT_BUF_ORIGIN_HI
        bne @do_refill          ; d < 0 or d >= 256 → refill
        cpy #20
        bcc @no_refill          ; 0 <= d < 20 → buffer still covers PC
@do_refill:
        ; Update BUF_ORIGIN = VM_PC
        lda VM_PC_LO
        sta GSCRIPT_BUF_ORIGIN_LO
        lda VM_PC_HI
        sta GSCRIPT_BUF_ORIGIN_HI
        ; Get bank from slot structure (offset +6)
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #6
        lda (ZP_PTR_LO),y
        sta $F9                 ; bank for refill
        ; Read rom_off and compute source = $8000 + rom_off + VM_PC
        lda rom_off_lo,x
        sta ZP_PTR_LO
        lda rom_off_hi,x
        sta ZP_PTR_HI
        ldy #0
        clc
        lda (ZP_PTR_LO),y      ; rom_off_lo value
        adc VM_PC_LO
        pha                     ; save source_lo
        iny
        lda (ZP_PTR_LO),y      ; rom_off_hi value
        adc VM_PC_HI
        ora #$80
        sta $F8                 ; source_hi
        pla
        sta $F7                 ; source_lo
        ; Refill
        jsr $031C
        ; SCRIPT_BASE = GSCRIPT_BUF - VM_PC
        sec
        lda #<GSCRIPT_BUF
        sbc VM_PC_LO
        sta SCRIPT_BASE_LO
        lda #>GSCRIPT_BUF
        sbc VM_PC_HI
        sta SCRIPT_BASE_HI
@no_refill:
        rts

; =============================================================================
; void __fastcall__ vm_lookup_global_index(u8 script_num)
; Compute index entry address ($8000 + script_num * 5) in BANK_GSCRIPT_IDX (34)
; and refill 32 bytes to GSCRIPT_BUF ($1C00).
; Side effect: stores script_num to $CF54 (callers' PC_LO scratch, which they
;              then zero) and $CFDC, and copies entry[1..4] (rom_off, msg_off)
;              to the staging area at $0335-$0338 that vm_find_and_init_slot
;              reads.
; Input: A = script_num
; Clobbers: A, X, Y, ZP $F7-$F9
; =============================================================================
STAGE_ROM_OFF_LO = $0335        ; +1 hi, +2/+3 msg_off lo/hi (see
                                ; vm_find_and_init_slot's input contract)
_vm_lookup_global_index:
        sta $CF54               ; stash for adc below + caller scratch
        sta $CFDC               ; INIT_SCRIPT_ID save
        ; script_num * 5 = (script_num << 2) + script_num
        asl a                   ; A = *2 lo, C = overflow
        tax                     ; X = *2 lo
        lda #0
        rol a                   ; A = *2 hi
        tay                     ; Y = *2 hi
        txa                     ; A = *2 lo
        asl a                   ; A = *4 lo, C = overflow
        tax                     ; X = *4 lo
        tya                     ; A = *2 hi
        rol a                   ; A = *4 hi
        tay                     ; Y = *4 hi
        txa                     ; A = *4 lo
        clc
        adc $CF54               ; A = *5 lo
        sta $F7
        tya                     ; A = *4 hi
        adc #$80                ; A = *5 hi + $80 (base $8000)
        sta $F8
        lda #34                 ; BANK_GSCRIPT_IDX
        sta $F9
        jsr $031C               ; refill 32 B -> GSCRIPT_BUF
        ; entry[1..4] -> staging ($0335-$0338).
        ldx #3
@stage: lda GSCRIPT_BUF+1,x
        sta STAGE_ROM_OFF_LO,x
        dex
        bpl @stage
        rts

; =============================================================================
; verb_table helpers
; =============================================================================
; verb_table[] is a 5-field SOA at $1460-$1538.  Each OP_VERB_OPS sub-op maps
; its verb id to a slot with the lookup below.

; u8 vm_verb_slot_index(u8 verb_id)
; cc65 fastcall: A = verb_id; returns slot in A (0..GAME_VERB_SLOT_COUNT-1),
; or $FF if no range holds the id.  X cleared for cc65 u8-return convention.
; The id -> slot map is game data (game.json "verb_slots", generated into
; game_limits.inc as GAME_VERB_RANGES: lo, end, off rows; slot = id - off).
.export _vm_verb_slot_index
_vm_verb_slot_index:
        ldx #0
@loop:  cmp verb_ranges,x       ; id < lo?
        bcc @next
        cmp verb_ranges+1,x     ; id >= end?
        bcs @next
        sec
        sbc verb_ranges+2,x     ; slot = id - off
        ldx #0
        rts
@next:  inx
        inx
        inx
        cpx #GAME_VERB_RANGE_COUNT*3
        bne @loop
        lda #$FF
        ldx #0
        rts

verb_ranges:
        GAME_VERB_RANGES


; =============================================================================
; Lookup tables for slot addresses (in ROM)
; =============================================================================
.segment "RODATA"

; Slot structure base addresses (7 bytes each)
; Slots 0-3:  $CF31, $CF38, $CF3F, $CF46
; Slots 4-7:  $4060, $4067, $406E, $4075  (MAIN VMSTATE, vm_main_state.s)
; Slots 8-15: $1540 + (i-8)*7
; No slot state may live in $C000-$CB41 (the wide-room mask copy).
slot_base_lo:
        .byte $31, $38, $3F, $46, $60, $67, $6E, $75
        .byte $40, $47, $4E, $55, $5C, $63, $6A, $71
slot_base_hi:
        .byte $CF, $CF, $CF, $CF, $40, $40, $40, $40
        .byte $15, $15, $15, $15, $15, $15, $15, $15

; ROM offset addresses (u16 each)
; Slots 0-3:  $0265, $0267, $0269, $026B
; Slots 4-7:  $409C, $409E, $40A0, $40A2
; Slots 8-15: $15E8 + (i-8)*2
rom_off_lo:
        .byte $65, $67, $69, $6B, $9C, $9E, $A0, $A2
        .byte $E8, $EA, $EC, $EE, $F0, $F2, $F4, $F6
rom_off_hi:
        .byte $02, $02, $02, $02, $40, $40, $40, $40
        .byte $15, $15, $15, $15, $15, $15, $15, $15

; Message offset addresses (u16 each)
; Slots 0-3:  $1DA0, $1DA2, $1DA4, $1DA6
; Slots 4-7:  $40A4, $40A6, $40A8, $40AA
; Slots 8-15: $15F8 + (i-8)*2
msg_off_lo:
        .byte $A0, $A2, $A4, $A6, $A4, $A6, $A8, $AA
        .byte $F8, $FA, $FC, $FE, $00, $02, $04, $06
msg_off_hi:
        .byte $1D, $1D, $1D, $1D, $40, $40, $40, $40
        .byte $15, $15, $15, $15, $16, $16, $16, $16

; Low-half (IDX 0-3) local base addresses (8 bytes per slot)
; Slots 0-3:  $023A, $0242, $024A, $0252
; Slots 4-7:  $407C, $4084, $408C, $4094
; Slots 8-15: $1578 + (i-8)*8
.include "vm_local_tables.inc"
        VM_LOCAL_LO_TABLES local_base_lo, local_base_hi

; High-half (IDX 4-6) local base per slot: stride 6
; Slots 0-3:  $3F43, $3F49, $3F4F, $3F55
; Slots 4-7:  $3F5B, $3F61, $3F67, $3F6D
; Slots 8-15: $15B8 + (i-8)*6
        VM_LOCAL_HI_TABLES high_local_base_lo, high_local_base_hi

; Eval stack save area base addresses (16 bytes per slot)
; Slots 0-7:  $40BC + i*16  (MAIN VMSTATE)
; Slots 8-15: $1608 + (i-8)*16
save_base_lo:
        .byte $BC, $CC, $DC, $EC, $FC, $0C, $1C, $2C
        .byte $08, $18, $28, $38, $48, $58, $68, $78
save_base_hi:
        .byte $40, $40, $40, $40, $40, $41, $41, $41
        .byte $16, $16, $16, $16, $16, $16, $16, $16

; Bit (N mod 8) for slot N, indexable by slot; callers pick the LO or HI
; mask byte with `cpx #8`.
bit_masks:
        .byte $01, $02, $04, $08, $10, $20, $40, $80
        .byte $01, $02, $04, $08, $10, $20, $40, $80


.segment "CODE"                 ; back from RODATA: code follows

; =============================================================================
; MAINCALL thunks — the ONLY way vm_rom.c may reach MAINCALL.
;
; Never call the trampoline from C with an inline `ldx #n / jsr $DFBE`: cc65
; can strip the register load from inline asm, leaving a bare jsr.  Each
; thunk tail-jumps (5 bytes, and smaller call sites than the inline form).
; Hand-written asm may use `ldx #n / jsr MAINCALL_ADDR` directly.
; =============================================================================
.export _mc_classofis, _mc_getstate, _mc_findobj, _mc_invcount, _mc_findinv
.export _mc_actorfrompos
.export maincall_sync
_mc_classofis:  ldx #0                  ; MAINCALL_IDX_CLASSOFIS * 2
                jmp maincall_sync
_mc_getstate:   ldx #2                  ; MAINCALL_IDX_GETSTATE  * 2
                jmp maincall_sync
_mc_findobj:    ldx #4                  ; MAINCALL_IDX_FINDOBJ   * 2
                jmp maincall_sync
_mc_invcount:   ldx #6                  ; MAINCALL_IDX_INVCOUNT  * 2
                jmp maincall_sync
_mc_findinv:    ldx #8                  ; MAINCALL_IDX_FINDINV   * 2
                jmp maincall_sync
_mc_actorfrompos:
                ldx #12                 ; MAINCALL_IDX_ACTORFROMPOS * 2
                jmp maincall_sync
.if GAME_SENTENCE_STACK
; A sentence queued and not yet dispatched is about to be overwritten in the
; mailbox: push it (ScummVM doSentence, _sentence[_sentenceNum++]).  A full
; stack drops it, where ScummVM asserts.
.export _vm_sent_push
SENT_MBX_VERB   = $19C3                 ; romcall.h: verb, obj1 u16, obj2 u16
_vm_sent_push:  lda $CFE7               ; VM_PENDING_SENTENCE
                beq @r
                ldx SENT_STACK_N
                cpx #SENT_STACK_MAX
                bcs @r
                txa                     ; * 5 (C = 0)
                asl a
                asl a
                adc SENT_STACK_N
                tax
                ldy #0
@c:             lda SENT_MBX_VERB,y
                sta SENT_STACK,x
                inx
                iny
                cpy #5
                bne @c
                inc SENT_STACK_N
@r:             rts
.endif
.if GAME_EGO_DYNAMIC
; Dynamic ego (game/ego_bind.s): bind the actor being followed / Var[VAR_EGO]
; if it is playable and not the bound one.
.export _vm_ego_follow, _vm_ego_sync
_vm_ego_sync:   lda VAR_EGO_ADDR
                jmp ego_bind_call
_vm_ego_follow: lda $CF96               ; VM_INV_DIRTY |= OWNER: ScummVM
                ora #1                  ;   setCameraFollows ends with
                sta $CF96               ;   runInventoryScript(0)
                lda $03B3               ; FCAM_AID (vm/conv_vmops.c)
ego_bind_call:  sta EGO_BIND_REQ
                ldy #7                  ; vector 7 is shared: Y=7 = ego bind
                ldx #14                 ; MAINCALL_IDX_STARTOBJ * 2
                jmp maincall_sync
.endif
; Start the walk queued in the VM walk mailbox now (game/npc_walk.s
; drain_pending_walk): OP_WALK's answer to a mailbox still holding another
; actor's walk.

.export _mc_walkflush
_mc_walkflush:  ldy #4                  ; vector 7 is shared: Y=4 = walk flush
                ldx #14                 ; MAINCALL_IDX_STARTOBJ * 2
                jmp maincall_sync
.if GAME_HAS_IMAGE_VERBS
; Image verbs (plan_loom_ega_v3.md M5.1): game/ui_verbimg.s svc_verbimg binds
; and draws/erases the verb the OP_VERB_OPS sub-op just changed.
.export _mc_verbimg
_mc_verbimg:    ldy #0                  ; vector 7 is shared: Y=0 = verb image
                ldx #14                 ; MAINCALL_IDX_VERBIMG * 2
                jmp maincall_sync
.endif

.if GAME_HAS_LABEL_FONT
; =============================================================================
; vm_print_glyph / vm_draw_box — OP_PRINT_GLYPH ($B8) / OP_DRAW_BOX ($B9),
; converter side: scumm2mi64/glyph_print.py.
;
;   x y colour [obj]  B8 flags len text[len]   flags: 1 = centre, 2 = getName
;   x1 y1 x2 y2 colour  B9
;
; Operands are staged in the shared name buffer ($03C0, unused during a VM
; opcode: its MAIN users format a name after the tick), then MAINCALL vector
; 7 renders synchronously (game/ui_verbimg.s svc_glyph Y=2, svc_box Y=3):
;   $03C0..  text (len <= 9, zero-terminated) | getName: obj lo/hi
;            | drawBox: x2 lo/hi, y2
;   $03CA/B  x (x1) lo/hi    $03CC y (y1)    $03CD colour
;   $03CE    flags           $03CF len
; The renderer may stream an object name (ROM name bank) through the script
; window, so the window origin is poisoned afterwards ($FF00, as vm_nest_pop
; does): a streaming caller refills before its next opcode.
; =============================================================================
.import _vm_pc_advance          ; (_vm_inc_pc: imported above vm_op_locals)
.export _vm_print_glyph, _vm_draw_box
GLY_TEXT  = OBJ_NAME_BUFFER
GLY_X     = OBJ_NAME_BUFFER+10
GLY_Y     = OBJ_NAME_BUFFER+12
GLY_COL   = OBJ_NAME_BUFFER+13
GLY_FLAGS = OBJ_NAME_BUFFER+14
GLY_LEN   = OBJ_NAME_BUFFER+15
OBJ_NAME_BUFFER = $03C0

_vm_print_glyph:
                lda #1
                jsr _vm_fetch_byte
                sta GLY_FLAGS
                lda #2
                jsr _vm_fetch_byte
                sta GLY_LEN
                lda #0
                sta GLY_COL             ; copy index (colour is popped later)
@cp:            lda GLY_COL
                cmp GLY_LEN
                bcs @cp_done
                adc #3                  ; C=0: text starts at operand 3
                jsr _vm_fetch_byte
                ldx GLY_COL
                sta GLY_TEXT,x
                inc GLY_COL
                bne @cp                 ; always (len <= 9)
@cp_done:       ldx GLY_LEN
                lda #0
                sta GLY_TEXT,x
                lda GLY_FLAGS
                and #2
                beq @no_obj
                jsr _vm_eval_pop
                lda VM_GLOBAL_VAL_LO
                sta GLY_TEXT
                lda VM_GLOBAL_VAL_HI
                sta GLY_TEXT+1
@no_obj:        jsr _vm_eval_pop
                lda VM_GLOBAL_VAL_LO
                sta GLY_COL
                jsr pop_xy
                lda GLY_LEN
                clc
                adc #3
                jsr _vm_pc_advance
                ldy #2                  ; vector 7, Y=2: svc_glyph
                bne glyph_call          ; always

_vm_draw_box:
                jsr _vm_eval_pop        ; colour
                lda VM_GLOBAL_VAL_LO
                sta GLY_COL
                jsr _vm_eval_pop        ; y2
                lda VM_GLOBAL_VAL_LO
                sta GLY_TEXT+2
                jsr _vm_eval_pop        ; x2
                lda VM_GLOBAL_VAL_LO
                sta GLY_TEXT
                lda VM_GLOBAL_VAL_HI
                sta GLY_TEXT+1
                jsr pop_xy              ; y1, x1
                jsr _vm_inc_pc
                ldy #3                  ; vector 7, Y=3: svc_box
glyph_call:     ldx #14                 ; MAINCALL_IDX_STARTOBJ * 2 (shared)
                jsr maincall_sync
                lda #0
                sta GSCRIPT_BUF_ORIGIN_LO
                lda #$FF
                sta GSCRIPT_BUF_ORIGIN_HI
                rts

; pop y then x (x keeps both bytes; SCUMM x reaches 319)
pop_xy:         jsr _vm_eval_pop
                lda VM_GLOBAL_VAL_LO
                sta GLY_Y
                jsr _vm_eval_pop
                lda VM_GLOBAL_VAL_LO
                sta GLY_X
                lda VM_GLOBAL_VAL_HI
                sta GLY_X+1
                rts
.endif

; =============================================================================
; void vm_startobj_sync(void)
;
; ScummVM's startObject: the object's verb script starts and runs to its
; first yield before the caller's next opcode, so the caller sees what it
; wrote (e.g. Loom's hover icon in Var[104]).
;
; The caller (OP_STARTOBJ[_V]) has staged obj/verb/args and advanced its PC.
; MAIN's svc_startobj does the lookup and slot start (the click path), which
; sets SCRIPT_BASE to the room base, so the caller's is saved around it.  On
; a nest overflow the slot runs on its own turn.
; =============================================================================
.export _vm_startobj_sync
VM_STARTOBJ_DONE = $CFAA
_vm_startobj_sync:
                lda SCRIPT_BASE_LO
                pha
                lda SCRIPT_BASE_HI
                pha
                ldy #1                  ; vector 7 is shared: Y=1 = startObject
                ldx #14                 ; MAINCALL_IDX_STARTOBJ * 2
                jsr maincall_sync
                pla
                sta SCRIPT_BASE_HI
                pla
                sta SCRIPT_BASE_LO
                lda VM_STARTOBJ_DONE
                beq @so_none
                lda LAST_INIT_SLOT
                sta PARAM_A_ADDR
                jmp _vm_run_slot_until_idle
@so_none:       rts

; =============================================================================
; maincall_sync - the one door from a VM opcode to a MAIN-side servicer.
;
; A synchronous servicer runs inside the opcode while the script window
; (GSCRIPT_BUF, $1C00) is live, so no servicer may write the window; none
; does today.  If one ever must, invalidate the window here (origin = $FF00).
; A plain JMP passes A, X, Y and flags through.  An opcode that fetches
; operands after its MAINCALL relies on the window staying valid.
; =============================================================================
maincall_sync:
                jmp MAINCALL_ADDR

.if GAME_TEXT_POSITION
; =============================================================================
; Slot-0 text position
;
; SCUMM's _string[0] (every actor print, printEgo and the narrator share it).
; The DEFAULT record is engine RAM in the save vector (romcall.h
; TEXT_SLOT_DEF, saveload.s region 6):
;   +0/1 x   +2/3 y   (SCUMM px, 16-bit)   +4 flags: TS_CENTER, TS_OVERHEAD,
;   bit 7 = a CURRENT record is pending in TS_CUR
; The CURRENT record only lives from OP_TEXT_SLOT to the print right after
; it (no yield in between: the converter emits [OP_MSGHI] + the print next),
; so it is scratch in the shared name buffer, unused during a VM opcode (the
; same reason vm_print_glyph stages there).
;
; OP_TEXT_SLOT ($BA) runs in front of a print that carries position parts:
;   [push x] [push y]  BA flags
;   flags bit0 = x,y pushed (Pos); bit1 = set center; bit2 = set overhead;
;         bit3 = clear center; bit4 = clear overhead; bit5 = save x,y to the
;         default (v3); bit6 = no print follows; bit7 = save default
; It is SCUMM's loadDefault + the parts: cur = def, then the Pos/flag edits
; (the converter folds the parts' order into the set/clear bits).  bit7 (the
; parse had no text part) is saveDefault: def = cur, nothing pending.
; bit5 is v3's copy of x/y (only) into the default after a print with text
; (ScummVM decodeParseStringTextString).  Unless bit6 or bit7, cur is marked
; pending for the next print only.
;
; vm_text_slot_resolve runs where a speech print posts its message: it takes
; the pending cur (consuming it), else def, and stages the line's anchor
; (col << 1 | left) in VM_PRINT_AT_COL and its row in VM_PRINT_AT_ROW for
; the speech dispatch (game/vm_msg_tick.s; romcall.h MSG_ANCHOR).  "pos" mode: Overhead

; text is screen-centred at the record's row.  vm_text_slot_drop discards a
; pending cur when the print does not post (a held $FE message).
; =============================================================================
.if !GAME_HAS_LABEL_FONT
.import _vm_pc_advance
.endif
.export _vm_op_text_slot, _vm_text_slot_resolve, _vm_text_slot_drop

TEXT_SLOT_DEF = $1BF9           ; romcall.h (5 B, saveload.s region 6)
TS_DEF     = TEXT_SLOT_DEF
TS_DEF_FL  = TS_DEF+4
.ifndef OBJ_NAME_BUFFER
OBJ_NAME_BUFFER = $03C0
.endif
TS_CUR     = OBJ_NAME_BUFFER    ; scratch during the opcode
TS_CUR_FL  = TS_CUR+4
TS_CENTER   = 1
TS_OVERHEAD = 2
TS_PENDING  = $80
VM_PRINT_AT_COL = $CFF9
VM_PRINT_AT_ROW = $CFFA
.if GAME_TEXT_POSITION >= 2
VM_MSG_ACTOR_ADDR     = $02D5   ; romcall.h VM_MSG_ACTOR (the speaker)
VM_GETACTOR_QUERY     = $02F7   ; vm/vm_getactor.s query channel
VM_GETACTOR_ID        = $02F8
VM_GETACTOR_RESULT_LO = $02F9
VM_GETACTOR_RESULT_HI = $02FA
MAINCALL_IDX_GETACTOR = 5
SCROLL_X              = $CFEA   ; u16, engine units (game/coord_xform.s)
.endif

; cur = def (flags without the pending bit)
ts_load:        ldx #3
@cp:            lda TS_DEF,x
                sta TS_CUR,x
                dex
                bpl @cp
                lda TS_DEF_FL
                and #$7F
                sta TS_CUR_FL
                rts

_vm_op_text_slot:
                lda #1
                jsr _vm_fetch_byte
                pha                     ; opcode flags
                jsr _vm_text_slot_drop  ; a new parse cancels any pending cur
                jsr ts_load             ; loadDefault
                pla
                pha
                lsr a
                bcc @no_pos
                jsr _vm_eval_pop        ; y (pushed last)
                lda VM_GLOBAL_VAL_LO
                sta TS_CUR+2
                lda VM_GLOBAL_VAL_HI
                sta TS_CUR+3
                jsr _vm_eval_pop        ; x
                lda VM_GLOBAL_VAL_LO
                sta TS_CUR
                lda VM_GLOBAL_VAL_HI
                sta TS_CUR+1
@no_pos:        pla
                pha
                lsr a                   ; clear bits 3-4 -> 0-1
                lsr a
                lsr a
                and #3
                eor #$FF
                and TS_CUR_FL
                sta TS_CUR_FL
                pla
                pha
                lsr a                   ; set bits 1-2 -> 0-1
                and #3
                ora TS_CUR_FL
                sta TS_CUR_FL
                pla
                asl a                   ; C = bit7; bit7 = bit6, bit6 = bit5
                bcc @not_all
                lda TS_CUR_FL           ; saveDefault: def = cur (all of it,
                sta TS_DEF_FL           ; pending bit clear)
                lda #$C0                ; copy x,y below; nothing pending
@not_all:       pha
                and #$40
                beq @no_xy
                ldx #3                  ; def x,y = cur x,y
@save:          lda TS_CUR,x
                sta TS_DEF,x
                dex
                bpl @save
@no_xy:         pla
                bmi @adv                ; no print follows (or saveDefault)
                lda TS_DEF_FL
                ora #TS_PENDING
                sta TS_DEF_FL
@adv:           lda #2
                jmp _vm_pc_advance

.if GAME_TEXT_POSITION >= 3
; A = svc_getactor query for the speaker (VM_MSG_ACTOR); result in
; VM_GETACTOR_RESULT_LO/HI, 0 when unanswered.  Leaves the channel idle.
ts_query:       sta VM_GETACTOR_QUERY
                lda VM_MSG_ACTOR_ADDR
                sta VM_GETACTOR_ID
                lda #$FF
                sta VM_GETACTOR_RESULT_HI
                ldx #MAINCALL_IDX_GETACTOR * 2
                jsr maincall_sync
                lda #0
                sta VM_GETACTOR_ID
                ldx VM_GETACTOR_QUERY
                beq @ok
                sta VM_GETACTOR_QUERY
                sta VM_GETACTOR_RESULT_LO
                sta VM_GETACTOR_RESULT_HI
@ok:            rts
.endif

_vm_text_slot_drop:
                lda TS_DEF_FL
                and #$7F
                sta TS_DEF_FL
                rts

_vm_text_slot_resolve:
                lda TS_DEF_FL
                bmi @pending
                jsr ts_load             ; no pending cur: use the default
                jmp @go
@pending:       and #$7F
                sta TS_DEF_FL           ; consume cur
@go:            ; col = x >> 3, clamped to 0..39 (negative x -> 0)
                lda TS_CUR+1
                cmp #2
                bcc @x_ok
                asl a                   ; C = sign
                lda #39
                bcc @col
                lda #0
                beq @col                ; always
@x_ok:          lsr a                   ; C = bit 8
                lda TS_CUR
                ror a
                lsr a
                lsr a
                cmp #40
                bcc @col
                lda #39
@col:           asl a                   ; anchor = col << 1 (C = 0)
                sta VM_PRINT_AT_COL
                lda TS_CUR_FL
                and #TS_OVERHEAD
.if GAME_TEXT_POSITION >= 2
                bne @ovh
@to_not_ovh:    jmp @not_ovh            ; (branch-range trampoline)
@ovh:
                ; "overhead_x": centre on the speaker's screen X (ScummVM
                ; displayDialog: x = actor x - camera, clamped to 80..240 =
                ; engine units 40..120, cols 10..30).  The speaker is
                ; VM_MSG_ACTOR, stamped by the print before this call.  No
                ; actor (narrator 255, 0) or no answer: ScummVM has no `a`
                ; either and uses the record's own x -> not-overhead path.
                lda VM_MSG_ACTOR_ADDR
                beq @to_not_ovh
                cmp #16
                bcs @to_not_ovh
                sta VM_GETACTOR_ID
                lda #1                  ; query 1 = getActorX
                sta VM_GETACTOR_QUERY
                lda #$FF
                sta VM_GETACTOR_RESULT_HI
                ldx #MAINCALL_IDX_GETACTOR * 2
                jsr maincall_sync       ; svc_getactor (game/vm_queries.s)
                lda VM_GETACTOR_QUERY   ; 0 = answered
                beq @ovh_x
                lda #0
                sta VM_GETACTOR_ID      ; leave the channel idle
                sta VM_GETACTOR_QUERY
                beq @to_not_ovh         ; always
@ovh_x:         lda #0
                sta VM_GETACTOR_ID      ; idle between opcodes (vm_getactor.s)
                lda VM_GETACTOR_RESULT_LO
                sec
                sbc SCROLL_X
                tay
                lda VM_GETACTOR_RESULT_HI
                sbc SCROLL_X+1          ; A:Y = screen x, engine units
                bmi @ovh_lo
                bne @ovh_hi
                cpy #40
                bcc @ovh_lo
                cpy #121
                bcs @ovh_hi
                tya
                bcc @ovh_col            ; always (C = 0)
@ovh_lo:        lda #40
                bne @ovh_col            ; always
@ovh_hi:        lda #120
@ovh_col:       lsr a                   ; engine x / 4 = column
                lsr a
                asl a                   ; anchor = col << 1, centred
                sta VM_PRINT_AT_COL
.if GAME_TEXT_POSITION >= 3
                ; "overhead": the row too, by the v4 VAR_V5_TALK_STRING_Y
                ; rule (ScummVM displayDialog): if the var is negative,
                ; y = var + actor y + elevation (MI1 SC_007: -80, above the
                ; head); otherwise y = var (room 25: 14).  @row clamps.
                lda TALK_Y_ADDR+1
                bmi @ty_rel
                lda TALK_Y_ADDR
                sta TS_CUR+2
                lda TALK_Y_ADDR+1
                sta TS_CUR+3
                jmp @row
@ty_rel:        lda #2                  ; query 2 = getActorY
                jsr ts_query
                clc
                lda TALK_Y_ADDR
                adc VM_GETACTOR_RESULT_LO
                sta TS_CUR+2
                lda TALK_Y_ADDR+1
                adc VM_GETACTOR_RESULT_HI
                sta TS_CUR+3
                lda #8                  ; query 8 = getActorElevation
                jsr ts_query
                clc
                lda TS_CUR+2
                adc VM_GETACTOR_RESULT_LO
                sta TS_CUR+2
                lda TS_CUR+3
                adc VM_GETACTOR_RESULT_HI
                sta TS_CUR+3
.endif
                jmp @row
.else
                beq @not_ovh
                lda #40                 ; "pos" mode: overhead -> screen centre
                sta VM_PRINT_AT_COL
                bne @row                ; always
.endif
@not_ovh:       lda TS_CUR_FL
                and #TS_CENTER
                bne @row
                inc VM_PRINT_AT_COL     ; left-aligned
@row:           ; row = y >> 3, clamped to 0..24 (negative y -> 0)
                lda TS_CUR+3
                bmi @r0
                bne @r24                ; y >= 256
                lda TS_CUR+2
                lsr a
                lsr a
                lsr a
                cmp #25
                bcc @rset
@r24:           lda #24
                .byte $2C               ; BIT abs: skip the lda #0
@r0:            lda #0
@rset:          sta VM_PRINT_AT_ROW
                rts
.endif

; =============================================================================
; Script-start opcodes and entry points (CALL*, START_GLOBAL, START_SCRIPT_V,
; CHAIN_GLOBAL, the VM_FUNC entries), sharing one staging path.
;
; Staging contract of vm_find_and_init_slot: INIT_BANK $CFE0, PC $CF54/55,
; rom_off/msg_off $0335-$0338, INIT_SCRIPT_ID $0339, INIT_FREEZE_PROOF $0333.
; On success it leaves the new slot index in LAST_INIT_SLOT $CFDC (which the
; callers also use for the script number until then).
;
; Opcode handlers return A = 1 (X = 0) when every slot is busy: YIELD_YIELD is
; set and vm_step_impl must return without advancing PC (skipping the
; pending-message block after the dispatch chain); else A = 0.
; =============================================================================
.export _vm_op_call, _vm_op_start_global, _vm_op_start_script_v
.export _vm_op_chain_global
.export _vm_start_global_nested_impl, _vm_start_global_main_impl
.export _vm_start_local_nested_impl
.import _vm_fetch_byte, _vm_pc_advance, _vm_eval_pop

; Names already defined above in this file: PARAM_A_ADDR, VM_GLOBAL_VAL_LO/HI,
; VM_YIELD_FLAG, LAST_INIT_SLOT, INIT_BANK, VM_SELF_RESTART, INIT_FREEZE_PROOF,
; STAGE_ROM_OFF_LO, INIT_SCRIPT_ID, GSCRIPT_BUF_ORIGIN_HI, GSCRIPT_BUF,
; SCRIPT_ID_TABLE.  PC staging is $CF54/$CF55 (literal, as vm_find_and_init_slot
; reads it).
SS_YIELD_NONE    = 0
SS_YIELD_YIELD   = 1
SS_YIELD_STOP    = 3
SS_NEST_GATE     = $CFDB        ; START_SCRIPT_V: a slot was allocated
ROOM_SCRIPT_BANK       = $CFE3  ; romcall.h (0 = room scripts in RAM)
ROOM_SCRIPT_ROM_OFF_LO = $CFE4  ; romcall.h
ROOM_SCRIPT_ROM_OFF_HI = $CFE5
VM_CACHED_OP     = $CFE9        ; vm_fetch.s VM_CACHED_OP_ADDR
BUNDLE_RAM_BUF   = $0C20        ; room bundle: [40] ls_count, [41..42] ls_table off

.segment "CODE"

; ss_room_alloc: slot init for a room-local script (CALL, LS starts).
; In: A = INIT_FREEZE_PROOF, X = INIT_SCRIPT_ID, PC staged.  The child streams
; from the room's bank when the room's scripts do (msg_off $FFFF = sentinel).
; Out: C = 1 all slots busy.
ss_room_alloc:
        sta INIT_FREEZE_PROOF
        stx INIT_SCRIPT_ID
        lda ROOM_SCRIPT_BANK
        sta INIT_BANK
        beq ss_alloc
        lda ROOM_SCRIPT_ROM_OFF_LO
        sta STAGE_ROM_OFF_LO
        lda ROOM_SCRIPT_ROM_OFF_HI
        sta STAGE_ROM_OFF_LO+1
        lda #$FF
        sta STAGE_ROM_OFF_LO+2
        sta STAGE_ROM_OFF_LO+3
ss_alloc:
        jsr _vm_find_and_init_slot
        lsr a                   ; 0 ok / 1 busy -> C (Z is X's after the call)
        rts

; ss_global_lookup: A = script_num -> bank-34 index entry (stages rom_off/
; msg_off, $CFDC = script_num), window origin invalidated (the refill wrote
; GSCRIPT_BUF), INIT_BANK = entry bank, PC = 0.  Out: A = bank, Z = absent.
ss_global_lookup:
        jsr _vm_lookup_global_index
        lda #$FF
        sta GSCRIPT_BUF_ORIGIN_HI
        lda #0
        sta $CF54               ; PC_LO
        sta $CF55               ; PC_HI
        lda GSCRIPT_BUF
        sta INIT_BANK
        rts

; ss_global_alloc: after a present lookup.  Globals are freeze-proof
; (vm_find_and_init_slot ORs the global-mask bit).  Out: C = 1 busy.
ss_global_alloc:
        lda LAST_INIT_SLOT
        sta INIT_SCRIPT_ID
        lda #1
        sta INIT_FREEZE_PROOF
        bne ss_alloc            ; always

; ss_ls_start: A = room-local script_num.  Stop any running instance
; (SCUMM's non-recursive start), then find it in the bundle's LS table
; (3-byte entries id, off_lo, off_hi).  Out: C = 1 not in this room (PC 0).
ss_ls_start:
        sta LAST_INIT_SLOT
        sta INIT_BANK        ; vm_stop_script's script_id input
        jsr _vm_stop_script
        lda #0
        sta $CF54               ; PC_LO
        sta $CF55               ; PC_HI
        ldx BUNDLE_RAM_BUF+40        ; ls_count
        beq @miss
        clc
        lda BUNDLE_RAM_BUF+41
        adc #<BUNDLE_RAM_BUF
        sta ZP_PTR_LO
        lda BUNDLE_RAM_BUF+42
        adc #>BUNDLE_RAM_BUF
        sta ZP_PTR_HI
@loop:  ldy #0
        lda (ZP_PTR_LO),y
        cmp LAST_INIT_SLOT
        beq @hit
        clc
        lda ZP_PTR_LO
        adc #3
        sta ZP_PTR_LO
        bcc :+
        inc ZP_PTR_HI
:       dex
        bne @loop
@miss:  sec
        rts
@hit:   iny
        lda (ZP_PTR_LO),y
        sta $CF54               ; PC_LO
        iny
        lda (ZP_PTR_LO),y
        sta $CF55               ; PC_HI
        clc
        rts

; CALL / CALL_BG / CALL_REC / CALL_BG_REC  offset_lo offset_hi script_num:
; start a room-local script at an offset.  All three operands are read before
; any staging write (the id rides the stack).  BG = freeze-proof (SCUMM's
; freezeResistant flag); plain CALL clears the flag so a stale 1 cannot leak
; in.  REC (recursive):
; stage id 0, vm_find_and_init_slot's no-kill sentinel, so a running instance
; survives, then patch the real id into the new slot so stopScript(N) /
; isScriptRunning(N) see it.
_vm_op_call:
        lda #1
        jsr _vm_fetch_byte
        sta $CF54               ; PC_LO
        lda #2
        jsr _vm_fetch_byte
        sta $CF55               ; PC_HI
        lda #3
        jsr _vm_fetch_byte
        pha                     ; script id, for the REC patch below
        tax                     ; X = INIT_SCRIPT_ID
        lda VM_CACHED_OP        ; $2A CALL, $63 BG, $AA REC, $E3 BG_REC:
        asl a                   ; C = bit 7 = REC
        bcc :+
        ldx #0                  ; REC: no-kill sentinel
:       asl a                   ; C = bit 6 = BG
        lda #0
        rol a                   ; A = INIT_FREEZE_PROOF
        jsr ss_room_alloc
        pla                     ; (keeps C)
        bcs ss_busy
        bit VM_CACHED_OP
        bpl :+                  ; non-recursive: id already in the slot
        ldx LAST_INIT_SLOT
        sta SCRIPT_ID_TABLE,x
:       lda #4
        ldx #1
        bne ss_finish           ; always

; START_GLOBAL script_num: start a global script (PC 0) from the bank-34
; index; an absent script (bank 0) is skipped.
_vm_op_start_global:
        lda #1
        jsr _vm_fetch_byte
        jsr ss_global_lookup
        tax                     ; X = 0: absent, nothing to run
        beq @fin
        jsr ss_global_alloc
        bcs ss_busy
        ldx #1
@fin:   lda #2
        bne ss_finish           ; always

; ss_finish: A = PC delta, X != 0 when a slot was allocated.  The caller's PC
; advances first so the nest push captures its resume point; then the child
; runs nested to its first yield/stop (the caller may read its result next).
; startScript(self): the caller's slot was already stopped and the new
; instance got another, so halt the caller now (ScummVM's runScript frees
; it).  The self-restart verdict is read before the nested run, which can
; overwrite it.  Returns A = X = 0.
ss_finish:
        jsr _vm_pc_advance      ; (keeps X)
        txa
        beq ss_ret0
        lda VM_SELF_RESTART
        pha
        lda LAST_INIT_SLOT
        sta PARAM_A_ADDR
        jsr _vm_run_slot_until_idle
        pla
        beq ss_ret0
        lda #SS_YIELD_STOP
        sta VM_YIELD_FLAG
ss_ret0:
        lda #0
        tax
        rts

ss_busy:                        ; all slots busy: retry next tick
        lda #SS_YIELD_YIELD
        sta VM_YIELD_FLAG
        ldx #0                  ; returns A = 1
        rts

; START_SCRIPT_V: pop the script number (startScript with a variable id, e.g.
; SC_70's startScript(Local[1])) and dispatch: >= 200 room-local through the
; bundle's LS table (args -> Local[0..3], vm_copy_args_to_locals), else
; global.  A script not present is skipped silently, as SCUMM does.
_vm_op_start_script_v:
        jsr _vm_eval_pop
        lda #0
        sta SS_NEST_GATE
        lda VM_GLOBAL_VAL_LO
        ldx VM_GLOBAL_VAL_HI
        bne @room
        cmp #200
        bcs @room
        sta LAST_INIT_SLOT
        sta INIT_BANK        ; kill a running instance first
        jsr _vm_stop_script
        lda LAST_INIT_SLOT
        jsr ss_global_lookup
        beq @fin
        jsr ss_global_alloc
        bcs ss_busy
        bcc @armed              ; always
@room:  jsr ss_ls_start
        bcs @fin                ; not in this room: skip
        lda #0                  ; room-local: not freeze-proof
        ldx LAST_INIT_SLOT
        jsr ss_room_alloc
        bcs ss_busy
        jsr _vm_copy_args_to_locals
@armed: inc SS_NEST_GATE        ; 0 -> 1
@fin:   ldx SS_NEST_GATE
        lda #1
        bne ss_finish           ; always

; CHAIN_GLOBAL script_num: SCUMM chainScript — stop this slot, start the
; global with this slot's locals, and run it now: free this slot and let the
; dispatch loop continue in the new one (vm_switch_to_slot).  Busy: the
; YIELD_STOP stays, PC is not advanced.  Absent script: step past the opcode.
_vm_op_chain_global:
        lda #1
        jsr _vm_fetch_byte
        jsr ss_global_lookup
        bne @present
        lda #2
        ldx #0
        beq ss_finish           ; always: advance, nothing to run
@present:
        jsr _vm_chain_save_locals
        lda #SS_YIELD_STOP
        sta VM_YIELD_FLAG
        jsr ss_global_alloc
        bcs @out                ; (void to C: no busy result needed)
        jsr _vm_chain_restore_locals
        jsr _vm_slot_stop
        lda LAST_INIT_SLOT
        jsr _vm_switch_to_slot
        lda #SS_YIELD_NONE
        sta VM_YIELD_FLAG
@out:   rts

; Start global script PARAM_A and run it to its first yield/stop.  PARAM_A =
; $FF if absent or slots busy.  Two entries:
;   _vm_start_global_nested_impl  from an opcode (vm_rom.c, the cutscene
;       begin/end scripts): ACTIVE_SLOT names the caller, whose eval stack
;       vm_run_slot_until_idle saves first.
;   _vm_start_global_main_impl  VM_FUNC_START_GLOBAL_NESTED (6), from MAIN
;       between ticks (a click's input script, room hooks, the inventory
;       script).  No script is the caller, so the run is made under
;       NO_CALLER_K: ACTIVE_SLOT is just where the last tick's scan stopped,
;       and pushing that slot as the caller would save into, and could park,
;       an unrelated script.  The allocation still sees the real ACTIVE_SLOT.
_vm_start_global_nested_impl:          ; cutscene opcodes: a real caller
        jsr ss_param_alloc
        bcs ss_param_fail
ss_param_run:
        lda LAST_INIT_SLOT             ; PARAM_A = callee
        sta PARAM_A_ADDR
        jmp _vm_run_slot_until_idle

_vm_start_global_main_impl:            ; VM_FUNC 6: MAIN, no caller
        jsr ss_param_alloc
        bcs ss_param_fail
ss_main_run:
        lda ACTIVE_SLOT
        pha
        lda #NO_CALLER_K
        sta ACTIVE_SLOT
        jsr ss_param_run
        pla
        sta ACTIVE_SLOT
        rts

ss_param_alloc:                        ; C = 1: absent, or slots busy
        lda PARAM_A_ADDR
        jsr ss_global_lookup
        bne :+
        sec
        rts
:       jmp ss_global_alloc
ss_param_fail:
        lda #$FF
        sta PARAM_A_ADDR
        rts

; VM_FUNC_START_LOCAL_NESTED (8): PARAM_A = room-local script (>= 200), run
; nested like the above, when VAR_VERB_SCRIPT names a room script (SCUMM's
; runInputScript redirect).  Args Global[20..] -> Local[0..3].  PARAM_A =
; $FF if the script is not in this room (the caller falls back to the global
; input script) or slots are busy.

_vm_start_local_nested_impl:
        lda PARAM_A_ADDR
        jsr ss_ls_start
        bcs ss_param_fail
        lda #0
        ldx LAST_INIT_SLOT
        jsr ss_room_alloc
        bcs ss_param_fail
        jsr _vm_copy_args_to_locals
        jmp ss_main_run
