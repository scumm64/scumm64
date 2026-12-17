; ============================================================================
; vmtrace.inc - shared equates for the one-shot VM opcode trace ring.
;
; DEBUG BUILD ONLY.  Every consumer of this file is wrapped in `.ifdef
; VMTRACE`, which the Makefile defines only for `make VMTRACE=1`.  A normal
; build emits not one byte of it.
;
; Included by BOTH banks, so it must stay pure equates:
;   vm/vm_trace.s           (Bank 17) - the emit routine + dispatch hook
;   game/game_change_room.s (MAIN)    - arms the ring at room entry
;
; --- Ring: $F800-$F9FF, WRITE-ONLY from 6502 --------------------------------
; The high-RAM layout is in c64_4000.cfg; the trace build links HITAIL
; smaller to make room for this ring.
;
; The ring is written and NEVER read by 6502 code: writes to $E000-$FFFF land
; in RAM whatever $01 says, but reads return KERNAL ROM while HIRAM is set,
; and it is set during play.
;
; *** DO NOT "FIX" THAT BY BANKING THE KERNAL OUT. ***  On an EasyFlash in 16K
; mode the cartridge is mapped at $8000-$BFFF only while HIRAM=1, so clearing
; HIRAM unmaps the ROMH this routine runs from (it JAMmed at $0321).  Any
; Bank-17 code that touches $01 has the same problem.
;
; --- State: ONE byte in EasyFlash cart RAM ----------------------------------
; The write pointer has to be read back, so it lives in the EF cart RAM page
; (readable from MAIN and Bank 17, unaffected by $01), at VMTRACE_INDEX.
;
; VMTRACE_INDEX is the next record number, or $FF for disarmed/full - so it
; carries the armed flag as well, and the record address is derived from it
; rather than stored.  The slot filter is compile-time (SCRIPT_ID_TABLE == 0,
; i.e. entry and object scripts), so it needs no state byte.
; ============================================================================

; SHARED WITH ORPHANTRACE.  vm/orphantrace.inc's ring uses this same region
; and this same pointer byte, so `make VMTRACE=1 ORPHANTRACE=1` is rejected by
; the Makefile and by an .error in each emitter.  If either ring ever has to
; move, move both.
VMTRACE_INDEX      = $DFEF   ; next record 0..MAXREC-1, $FF = disarmed/full

VMTRACE_RING_HI    = $F8     ; ring base = $F800
VMTRACE_RECSIZE    = 8
VMTRACE_MAXREC     = 64      ; 64 * 8 = 512 B, exactly $F800-$F9FF
