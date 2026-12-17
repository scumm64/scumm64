; ============================================================================
; vm_trace.s - one-shot VM opcode trace ring.  DEBUG BUILD ONLY.
;
; Built only by `make VMTRACE=1`, which passes --asm-define VMTRACE to both
; the MAIN and Bank-17 links.  Without it this file assembles to nothing and
; the dispatch hook in vm_slot_helpers.s vanishes too, so the shipping build
; pays neither bytes nor cycles.
;
; WHY THIS EXISTS
; ---------------
; CONTRIBUTING.md's regression-triage order puts "targeted instrumentation" at
; step 5 and the interactive debugger at step 6, and room 2's entry-script
; branch (memory: project_room2_dual_mode_wrong_branch) is exactly the case
; that motivates it.  Static analysis cleared every VM primitive involved and
; monitor archaeology produced a contradiction - the script provably receives
; getActorWalkBox == 6, yet the `Local[1] > 8` gate's shore-mode arm is what
; takes effect.  What settles that is not another watchpoint but a record of
; which opcodes actually ran and where the PC actually went.
;
; RECORD FORMAT (8 bytes, written AFTER each opcode executes)
; ----------------------------------------------------------
;   +0  VM_CACHED_OP        the opcode that just ran
;   +1  VM_PC_LO            PC *after* execution.  For a jump this is the
;   +2  VM_PC_HI            target, which is the entire point: it shows the
;                           branch taken with no interpretation needed.
;   +3  ACTIVE_SLOT
;   +4  STACK_PTR           eval depth
;   +5  EVAL_STACK[0] low   post-execution; for a compare, its verdict
;   +6  VM_GLOBAL_IDX       operand index LDL/STL/LDG/STG actually used -
;                           the field that catches an operand byte fetched
;                           wrong, which is how the room-2 gate fails
;   +7  EVAL_STACK[1] low
;
; Logging after the opcode rather than before is what makes one hook enough.
; A compare's operands are the two values its predecessor pushes, so they are
; already sitting in the PREVIOUS record's eval fields, while its verdict
; lands in its own +5 and the following jump's +1/+2 says where control went.
; A `LDI 8 / GT / JZ` gate therefore reads straight off three consecutive
; records without a second hook or any variable-length encoding.
;
; Eight bytes rather than a packed six because packing slot and depth into one
; byte needs a scratch location to OR through, and there is no readable RAM
; going spare (see vmtrace.inc).  128 * 8 fills the ring region exactly.
;
; The ring FILLS AND STOPS - it does not wrap.  The window of interest is the
; first few hundred opcodes after a room change, and a wrapping ring would
; overwrite exactly that with steady-state idle polling.
;
; The ring is WRITE-ONLY from 6502 and this routine NEVER touches $01.  See
; the warning in vmtrace.inc: banking the KERNAL out to read $F2xx also
; unmaps the cartridge, and this routine executes from it.
; ============================================================================

.ifdef VMTRACE

.include "vmtrace.inc"

.export _vmtrace_emit

VM_CACHED_OP    = $CFE9      ; vm_fetch.s
VM_PC_LO        = $CF4E
VM_PC_HI        = $CF4F
STACK_PTR       = $CF30
ACTIVE_SLOT     = $CF4D
EVAL_STACK_BASE = $40AC
VM_GLOBAL_IDX   = $CF5A
SCRIPT_ID_TABLE = $1688      ; 16 bytes, one script id per slot
ZP_PTR_LO       = $F7
ZP_PTR_HI       = $F8

; ----------------------------------------------------------------------------
; _vmtrace_emit - append one record for the opcode that just executed.
;
; Called from the dispatch loops in vm_slot_helpers.s immediately after
; `jsr _vm_step_impl`.  Preserves A, X, Y, flags and ZP_PTR.
;
; Runs under SEI because an interrupt landing between the index read and the
; index bump could re-enter and hand two records the same slot.  PHP/SEI/PLP,
; never a naked CLI - see memory/project_80bb_jam_root_cause.
;
; ZP_PTR ($F7/$F8) is saved and restored via the stack even though the
; dispatch loop treats it as dead after the step (it re-derives the slot base
; after _vm_eval_stack_save "may have clobbered ZP_PTR").  Relying on that
; would make this hook's correctness depend on a comment elsewhere, and a
; debug probe that perturbs the thing it measures is worse than no probe.
; ----------------------------------------------------------------------------
_vmtrace_emit:
        php
        sei
        pha
        txa
        pha
        tya
        pha

        ; --- armed / full? (fill-and-stop, see header) -----------------
        lda VMTRACE_INDEX
        cmp #$FF
        beq @done               ; disarmed
        cmp #VMTRACE_MAXREC
        bcc @armed
        lda #$FF
        sta VMTRACE_INDEX       ; ring full -> disarm, keep what we have
        bne @done               ; $FF is nonzero, so always taken

@armed:
        ; --- slot filter: room-local / entry / object scripts only -----
        ; ACTIVE_SLOT has been observed at 16 (out of range for the 16-entry
        ; SCRIPT_ID_TABLE) in non-slot contexts such as the room loader, so
        ; range-check before indexing rather than trusting it.
        ldx ACTIVE_SLOT
        cpx #16
        bcs @done
        lda SCRIPT_ID_TABLE,x
        bne @done

        lda ZP_PTR_LO
        pha
        lda ZP_PTR_HI
        pha

        ; --- ZP_PTR = $F400 + index * 8 -------------------------------
        ; index * 8 as a 16-bit value: the low byte is (index & $1F) * 8,
        ; which three ASLs produce directly by discarding the top 3 bits,
        ; and the page offset is index >> 5.
        lda VMTRACE_INDEX
        asl a
        asl a
        asl a
        sta ZP_PTR_LO
        lda VMTRACE_INDEX
        lsr a
        lsr a
        lsr a
        lsr a
        lsr a
        clc
        adc #VMTRACE_RING_HI
        sta ZP_PTR_HI

        ldy #0
        lda VM_CACHED_OP
        sta (ZP_PTR_LO),y
        iny
        lda VM_PC_LO
        sta (ZP_PTR_LO),y
        iny
        lda VM_PC_HI
        sta (ZP_PTR_LO),y
        iny
        lda ACTIVE_SLOT
        sta (ZP_PTR_LO),y
        iny
        lda STACK_PTR
        sta (ZP_PTR_LO),y
        iny
        lda EVAL_STACK_BASE     ; slot 0 low
        sta (ZP_PTR_LO),y
        iny
        lda VM_GLOBAL_IDX       ; local/global index the opcode resolved
        sta (ZP_PTR_LO),y
        iny
        lda EVAL_STACK_BASE+2   ; slot 1 low
        sta (ZP_PTR_LO),y

        pla
        sta ZP_PTR_HI
        pla
        sta ZP_PTR_LO

        inc VMTRACE_INDEX

@done:
        pla
        tay
        pla
        tax
        pla
        plp
        rts

.endif
