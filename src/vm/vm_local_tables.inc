; vm_local_tables.inc — per-VM-slot native-local storage addresses.
;
; ONE source for the tables that map a VM slot (0-15) to where its SCUMM
; locals live in RAM.  They used to be hand-copied into vm_fetch.s,
; vm_slot_helpers.s, game/verb_dispatch.s and game/obj_class.s "in lockstep";
; a short copy in obj_class.s once read past its end and corrupted MAIN.
; Each module
; still emits its OWN copy (different banks / MAIN cannot share ROM data),
; but every copy now expands from these macros.  The one exception is the
; Bank-18 local-array body (vm/conv_local_indexed.s), which had no room for
; a copy and computes the same addresses by formula; its test
; (tools/tests/test_local_indexed.py) parses THIS file and checks every
; (slot, local) address, so a change here fails that test until the formula
; follows.
;
; Low half (Local[0..3], 8 bytes per slot):
;   slots 0-3:  $023A, $0242, $024A, $0252
;   slots 4-7:  $407C, $4084, $408C, $4094   (MAIN VMSTATE, vm_main_state.s)
;   slots 8-15: $1578 + (i-8)*8   (F2' relocation)
; High half (Local[4..6], stride 6):
;   slots 0-7:  $3F43 + i*6
;   slots 8-15: $15B8 + (i-8)*6   (F2' relocation)

.macro VM_LOCAL_LO_TABLES lo_label, hi_label
lo_label:
        .byte $3A, $42, $4A, $52, $7C, $84, $8C, $94
        .byte $78, $80, $88, $90, $98, $A0, $A8, $B0
hi_label:
        .byte $02, $02, $02, $02, $40, $40, $40, $40
        .byte $15, $15, $15, $15, $15, $15, $15, $15
.endmacro

.macro VM_LOCAL_HI_TABLES lo_label, hi_label
lo_label:
        .byte $2E, $34, $3A, $40, $46, $4C, $52, $58
        .byte $B8, $BE, $C4, $CA, $D0, $D6, $DC, $E2
hi_label:
        .byte $18, $18, $18, $18, $18, $18, $18, $18
        .byte $15, $15, $15, $15, $15, $15, $15, $15
.endmacro
