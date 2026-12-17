; vm_cmpops.s — ONE shared body for the six comparison opcodes, 0x20-0x25.
;
; One body instead of a C arm per opcode: the eval stack is a flat 8 x 16-bit
; array at $40AC-$40BB (rom/romcall.h), wholly inside page $40, so ONE
; absolute-indexed form reaches every stack depth with no page crossing.
; Every opcode works at any entry depth (tools/checks/audit_eval_depth.py
; guards the OP_LE/OP_GE fallback invariant).
;
; SEMANTICS (preserved exactly; do not "simplify" these).
;   Operands, with SP = STACK_PTR AFTER the pop:
;       b = stack[SP-1]   (lower index)      a = stack[SP]   (upper index)
;   R = sign(b - a) as a SIGNED 16-bit compare: signed on the high bytes,
;   UNSIGNED on the low bytes.  That combination is what makes $FFFE < $0000
;   hold, matching SCUMM.  Result (0 or 1) is written to stack[SP-1] with its
;   high byte zeroed; PC advances by 1 (these are all 1-byte opcodes).
;
; The only per-opcode difference is which of the three outcomes yields 1, so
; each opcode is three bits.  Opcodes 0x20-0x25 are contiguous and exclusive,
; so CACHED_OP indexes the table directly with no subtract.

.export _vm_cmp_impl
.import _vm_inc_pc

EVAL_STACK_BASE = $40AC         ; 8 x 16-bit, $40AC-$40BB (one page)
STACK_PTR       = $CF30         ; count of live entries; items at 0..SP-1
VM_CACHED_OP    = $CFE9         ; NB: lives here, NOT $CF53 — it was moved off
                                ; $CF53 precisely because that is TEMP_RESULT_HI
OP_EQ_BASE      = $20

.segment "CODE"

_vm_cmp_impl:
        ; --- guards -------------------------------------------------------
        ; SP < 2: not enough operands.  The C arms' `if (STACK_PTR >= 2)`
        ; skipped the work but still advanced the PC — preserved here.
        lda STACK_PTR
        cmp #2
        bcc @advance
        ; SP > 8: corrupt.  The old general case fed such an SP straight into
        ; vm_binop_read's pointer math and read past the stack; vm_eval_pop
        ; learned the same lesson the hard way (its underflow guard comment
        ; describes MOD/DIV hanging on garbage).  Bail benignly instead.
        cmp #9
        bcs @advance

        ; --- pop, then X = 2*SP : a at EVAL+X, b at EVAL+X-2 --------------
        dec STACK_PTR
        lda STACK_PTR
        asl a
        tax

        ; --- R = sign(b - a) as a SIGNED 16-bit compare -------------------
        ; Uses only A/X/Y: no scratch byte.  An earlier version parked the
        ; biased high byte and the opcode mask in TEMP_RESULT_LO/HI ($CF52/53)
        ; the way the C arms did, and the build's same-address alias gate
        ; rejected it: $CF52 is also ALLOC_DIR_MASK (vm_slot_helpers.s), whose
        ; own comment licenses the sharing only because "nothing holds it
        ; across a vm_find_and_init_slot call".  True for this routine too,
        ; but page $CF is full and a second claim on a byte whose contract is
        ; a prose comment is exactly the kind of debt that bites later.  So:
        ; no temps.
        sec
        lda EVAL_STACK_BASE-2,x         ; b_lo
        sbc EVAL_STACK_BASE+0,x         ; - a_lo
        tay                             ; Y = low difference (TAY preserves C)
        lda EVAL_STACK_BASE-1,x         ; b_hi
        sbc EVAL_STACK_BASE+1,x         ; - a_hi  -> A = high diff, V/N valid
        bne @signed                     ; high diff != 0: V/N decide the sign
        cpy #$00                        ; CPY leaves V alone
        beq @r_zero                     ; both halves zero -> b == a
        ; Not equal, and the high difference is zero.  Do NOT shortcut to
        ; "b > a" here: that is only true when the subtraction did not
        ; overflow.  b=$8000 (-32768) vs a=$7FFF (32767) gives a high
        ; difference of zero with V SET, and the true answer is b < a.  An
        ; earlier version of this routine took the shortcut and got 168 of
        ; 10,752 oracle cases wrong, all in that corner.  Reload A with the
        ; high difference so the shared sign test below is reached with
        ; trustworthy N (the CPY above clobbered N) and a valid V.
        lda #$00
@signed:
        bvc @no_ov                      ; overflow inverts the sign bit
        eor #$80                        ; (sets N from the corrected value)
@no_ov:
        bmi @r_neg
        ; fall through: b > a.  N here is from the subtraction or from the
        ; EOR, never from the CPY -- see the comment above.
@r_pos:
        lda #%00000100                  ; outcome bit 2
        jmp @apply
@r_zero:
        lda #%00000010                  ; outcome bit 1
        jmp @apply
@r_neg:
        lda #%00000001                  ; outcome bit 0

        ; --- A = outcome bit; keep it only if this opcode wants it --------
@apply:
        ldy VM_CACHED_OP                ; X is busy with the stack index, and
        and cmp_masks - OP_EQ_BASE,y    ; AND abs,Y is a real addressing mode
        cmp #1                          ; C = 1 iff A != 0 (A is 0,1,2 or 4)
        lda #0
        rol a                           ; A = C
        sta EVAL_STACK_BASE-2,x         ; result -> stack[SP-1] lo
        lda #0
        sta EVAL_STACK_BASE-1,x         ; result hi = 0 (a stale hi byte
                                        ; poisons the NEXT comparison)
@advance:
        jmp _vm_inc_pc                  ; tail call: 1-byte opcodes

; ---------------------------------------------------------------------------
; Three bits per opcode, indexed by CACHED_OP - $20.
;   bit 0 -> result when b < a      bit 1 -> b == a      bit 2 -> b > a
;
;   $20 EQ  b==a            -> %010 = $02
;   $21 NE  b!=a            -> %101 = $05
;   $22 LT  b<a             -> %001 = $01
;   $23 GT  b>a             -> %100 = $04
;   $24 LE  b<a or b==a     -> %011 = $03
;   $25 GE  b>a or b==a     -> %110 = $06
;
; Derived from the comparisons the six C arms actually emitted, NOT from the
; #define comments in vm_rom.c — those use two different conventions for the
; operand names ("push (b<=a)" vs "push 1 if slot0 > slot1") and contradict
; each other.  If this table is ever regenerated, read the handlers.
; ---------------------------------------------------------------------------
cmp_masks:
        .byte $02, $05, $01, $04, $03, $06

; =============================================================================
; _vm_addsub_impl — ONE shared body for OP_ADD (0x1B) and OP_SUB (0x2C).
;
; As for the compares above, one indexed form reaches every stack depth.
;
; Semantics preserved: with SP = STACK_PTR after the pop, b = stack[SP-1],
; a = stack[SP]; ADD writes b+a, SUB writes b-a (16-bit, wrapping) to
; stack[SP-1].  SP < 2 skips the work but still advances the PC, as the C did;
; SP > 8 (corrupt) is skipped benignly instead of read past the stack.
; =============================================================================
.export _vm_addsub_impl
OP_SUB_K = $2C

_vm_addsub_impl:
        lda STACK_PTR
        cmp #2
        bcc @as_adv
        cmp #9
        bcs @as_adv
        dec STACK_PTR
        lda STACK_PTR
        asl a
        tax
        lda VM_CACHED_OP
        cmp #OP_SUB_K
        beq @as_sub
        clc
        lda EVAL_STACK_BASE-2,x         ; b_lo
        adc EVAL_STACK_BASE+0,x         ; + a_lo
        sta EVAL_STACK_BASE-2,x
        lda EVAL_STACK_BASE-1,x         ; b_hi
        adc EVAL_STACK_BASE+1,x         ; + a_hi
        sta EVAL_STACK_BASE-1,x
        jmp _vm_inc_pc
@as_sub:
        sec                             ; (C is already set by the cmp; kept
        lda EVAL_STACK_BASE-2,x         ;  for the reader)
        sbc EVAL_STACK_BASE+0,x         ; b_lo - a_lo
        sta EVAL_STACK_BASE-2,x
        lda EVAL_STACK_BASE-1,x
        sbc EVAL_STACK_BASE+1,x         ; b_hi - a_hi
        sta EVAL_STACK_BASE-1,x
@as_adv:
        jmp _vm_inc_pc
