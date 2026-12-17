; conv_local_indexed.s — OP_LDL_INDEXED / OP_STL_INDEXED (Bank 18 ROMH).
;
; SCUMM's local-array access `Local[base + Var[i]]` (reader base 0x4000|n;
; Loom: 49 reads like `Local[2] = Local[4 + Local[0]]`, the arrays filled by
; setVarRange(Local[n], k, [...]) — plan_loom_ega_v3.md M2.9b).
;
; A script's locals live in two places: Local[0..6] natively in its VM slot
; (vm_local_tables.inc), Local[7..] in storage the CONVERTER assigns per
; script (today a contiguous run of high_local_pool globals).  The element
; index is only known at runtime, so the opcode carries both halves:
;
;   OP_LDL_INDEXED $A4 base ext_lo ext_hi ext_cnt   (5 bytes)
;       pop index; push Local[base + index]
;   OP_STL_INDEXED $A5 base ext_lo ext_hi ext_cnt   (5 bytes)
;       stack [.., VALUE, INDEX]: pop index, pop value; Local[base+index] = value
;
;   idx = (base + index) & $FF
;   idx 0..3   -> local_base[slot]      + idx*2
;   idx 4..6   -> high_local_base[slot] + (idx-4)*2
;   idx 7..    -> ext + (idx-7)*2, only while idx-7 < ext_cnt; outside that
;                 the read yields 0 and the write is dropped (never another
;                 script's or the game's storage).  ext_cnt 0 = no storage.
;                 ext_hi = 0 (no RAM table lives in page 0): ext is the
;                 slot's Local[7+] frame (vm_local_frames.inc LF_MAP); no
;                 frame = no storage.  The converter then sets ext_cnt to the
;                 frame's local count, MAX_LOCAL - 6.
;
; Constant tables (plan M2.9b option (a)) share this body:
;
;   OP_LDTAB $A6 n word*n                          (2 + 2n bytes, n <= 14)
;       pop index; push table[index], or 0 when index >= n
;
; The converter emits it for a local array filled by ONE literal setVarRange
; and never written again, so the array needs no storage at all.  It is the
; @ext path below with ext = the inline table and ext_cnt = n.  Bank 17
; refills a streaming script's 32-byte window at PC before calling here
; (the ACTOROPS Name precedent), so the whole table is resident.
;
; Placement: Bank 18 ROMH $A2BB-$A3FF, the gap between CONVDRAW and the
; DRAWFAM table (bmptextcode.cfg LOCIDX; verified $FF in the linker image and
; the shipped cart, untouched by build_crt.py's page patches).  Reached from
; Bank 17 through the $1D00 trampoline with FUNC_ID CONV_FUNC_VM_LOCAL_IDX;
; Bank 17 only pays the dispatch arm.  Everything here touches RAM only:
; bytecode (room bundle / $1C00 global-script window), the eval stack, the
; slot locals and Var[].  Advances VM_PC itself.

.export _conv_vm_local_indexed_impl

.include "vm_local_frames.inc"  ; LF_MAP / LF_BASE

OP_STL_INDEXED   = $A5          ; keep in lockstep with opcodes.py / vm_rom.c
OP_LDTAB         = $A6

VM_CACHED_OP     = $CFE9
ACTIVE_SLOT      = $CF4D
STACK_PTR        = $CF30
EVAL_STACK_BASE  = $40AC
VM_PC_LO         = $CF4E
VM_PC_HI         = $CF4F
SCRIPT_BASE_LO   = $CF72
SCRIPT_BASE_HI   = $CF73
VM_GLOBAL_VAL_LO = $CF5B
VM_GLOBAL_VAL_HI = $CF5C
ZP_PTR           = $F7          ; VM's ZP_PTR_LO/HI — opcode-local scratch
; Opcode-local scratch: the same four bytes, under the same names, that
; OP_LDA/STA_INDEXED use (vm_fetch.s), so check_mem_collisions sees no new
; alias.  Here: TEMP_SCRATCH = idx, TEMP_BITNUM/STA_VAL_LO = ext address,
; STA_VAL_HI = ext_cnt.
TEMP_SCRATCH     = $CF54        ; idx
TEMP_BITNUM      = $CF55        ; ext lo
STA_VAL_LO       = $CF56        ; ext hi
STA_VAL_HI       = $CF57        ; ext_cnt

.segment "LOCIDX"

_conv_vm_local_indexed_impl:
        clc                             ; ZP_PTR = SCRIPT_BASE + PC (the op)
        lda SCRIPT_BASE_LO
        adc VM_PC_LO
        sta ZP_PTR
        lda SCRIPT_BASE_HI
        adc VM_PC_HI
        sta ZP_PTR+1
        ldx VM_CACHED_OP                ; X = opcode until lidx_addr
        cpx #OP_LDTAB
        beq @table

        ldy #4                          ; operands +1..+4 -> $CF54..$CF57
@fetch: lda (ZP_PTR),y
        sta TEMP_SCRATCH-1,y
        dey
        bne @fetch
        lda #5                          ; PC advance, popped at @advance
        pha
        jsr lidx_pop                    ; index
        lda TEMP_SCRATCH
        clc
        adc VM_GLOBAL_VAL_LO
        sta TEMP_SCRATCH                ; idx = base + index
        cpx #OP_STL_INDEXED
        bne @load
        jsr lidx_pop                    ; value
        jsr lidx_addr
        bcs @advance                    ; no storage: drop the write
        jsr lidx_write
        bcc @advance                    ; C still 0 from lidx_addr

@table: ldy #1
        lda (ZP_PTR),y                  ; n
        sta STA_VAL_HI                  ; ext_cnt = n
        asl a                           ; n <= 14: C=0
        adc #2
        pha                             ; PC advance = 2 + 2n
        lda ZP_PTR                      ; ext = the table, op + 2
        adc #2
        sta TEMP_BITNUM
        lda ZP_PTR+1
        adc #0
        sta STA_VAL_LO
        jsr lidx_pop                    ; index
        lda VM_GLOBAL_VAL_LO
        cmp STA_VAL_HI
        bcc :+                          ; in range: C=0, idx = index + 7
        lda #$F7                        ; out of range: C=1, idx = $FF -> none
:       adc #7
        sta TEMP_SCRATCH

@load:  jsr lidx_addr
        lda #0
        sta VM_GLOBAL_VAL_LO
        sta VM_GLOBAL_VAL_HI
        bcs @push                       ; no storage / out of range: 0
        jsr lidx_read
@push:  jsr lidx_sp_ptr                 ; stack[STACK_PTR] = VAL; STACK_PTR++
        jsr lidx_write
        inc STACK_PTR

@advance:
        pla
        clc
        adc VM_PC_LO
        sta VM_PC_LO
        bcc :+
        inc VM_PC_HI
:       rts

; eval pop -> VAL (as _vm_eval_pop, including its underflow guard: an empty
; stack pops 0 instead of reading below EVAL_STACK_BASE).  Falls into lidx_read.
lidx_pop:
        lda STACK_PTR
        bne @ok
        sta VM_GLOBAL_VAL_LO
        sta VM_GLOBAL_VAL_HI
        rts
@ok:    dec STACK_PTR
        jsr lidx_sp_ptr
; VAL = (ZP_PTR)
lidx_read:
        ldy #0
        lda (ZP_PTR),y
        sta VM_GLOBAL_VAL_LO
        iny
        lda (ZP_PTR),y
        sta VM_GLOBAL_VAL_HI
        rts

; (ZP_PTR) = VAL.  Leaves C untouched.
lidx_write:
        ldy #0
        lda VM_GLOBAL_VAL_LO
        sta (ZP_PTR),y
        iny
        lda VM_GLOBAL_VAL_HI
        sta (ZP_PTR),y
        rts

; ZP_PTR = EVAL_STACK_BASE + STACK_PTR*2
lidx_sp_ptr:
        lda STACK_PTR
        asl a
        clc
        adc #<EVAL_STACK_BASE
        sta ZP_PTR
        lda #>EVAL_STACK_BASE
        adc #0
        sta ZP_PTR+1
        rts

; ZP_PTR = address of Local[TEMP_SCRATCH] for the active slot; C=1 = no
; storage.  Native locals by formula instead of a fifth copy of the per-slot
; tables (64 B that did not fit): vm_local_tables.inc's layout is
;   Local[0..3]: slots 0-3 $023A+8s, 4-7 $407C+8(s-4), 8-15 $1578+8(s-8)
;   Local[4..6]: slots 0-7 $3F43+6s, 8-15 $15B8+6(s-8)
; i.e. group_base + k*slot + 2*idx with the group offsets folded into
; lidx_base (high-half bases pre-subtract 2*4 for idx 4..6).
; tools/tests/test_local_indexed.py checks every (slot, idx) against the
; tables PARSED from vm_local_tables.inc, so the include stays the source.
lidx_addr:
        ldx ACTIVE_SLOT
        ldy TEMP_SCRATCH
        cpy #7
        bcs @ext
        txa                             ; A = slot
        cpy #4
        bcs @high
        lsr a                           ; low half: group = min(slot>>2, 2)
        lsr a
        cmp #3
        bcc :+
        lda #2
:       tax
        lda ACTIVE_SLOT
        asl a
        asl a
        asl a                           ; 8*slot (<= 120): C=0
        bcc @base                       ; always
@high:  cpx #8                          ; high half: group 3 / 4
        ldx #3
        bcc :+
        inx
:       asl a                           ; 2*slot: C=0
        sta ZP_PTR
        asl a
        adc ZP_PTR                      ; 6*slot (<= 90): C=0
@base:  adc lidx_base_lo,x
        sta ZP_PTR
        lda lidx_base_hi,x
        adc #0                          ; no overflow: C=0
        sta ZP_PTR+1
        tya                             ; A = idx
        bcc @tail                       ; always
@ext:
        tya
        sbc #7                          ; C=1: A = idx - 7
        cmp STA_VAL_HI
        bcs @none                       ; beyond the storage: C=1
        ldy TEMP_BITNUM
        sty ZP_PTR
        ldy STA_VAL_LO
        bne @sethi
        ldy LF_MAP,x                    ; ext_hi 0: the slot's Local[7+] frame
        beq @noframe
        sty ZP_PTR
        ldy #>LF_BASE
@sethi: sty ZP_PTR+1
@tail:  ; ZP_PTR += A*2.  A <= 127 everywhere, so ASL leaves C=0.
        asl a
        adc ZP_PTR
        sta ZP_PTR
        bcc :+
        inc ZP_PTR+1
        clc
:
@none:  rts
@noframe:
        sec                             ; no frame yet: no storage
        rts

;                  slots 0-3  4-7   8-15  hi 0-7  hi 8-15
lidx_base_lo: .byte    $3A,  $5C,  $38,   $26,    $80
lidx_base_hi: .byte    $02,  $40,  $15,   $18,    $15
