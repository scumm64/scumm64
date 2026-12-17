; ============================================================================
; orphantrace.inc - shared equates for the orphan-slot lifecycle trace ring.
;
; DEBUG BUILD ONLY.  Every consumer is wrapped in `.ifdef ORPHANTRACE`
; (or `#ifdef ORPHANTRACE` in C), which the Makefile defines only for
; `make ORPHANTRACE=1`.  A normal build emits not one byte of it.
;
; WHY THIS EXISTS
; ---------------
; The failure it hunts: VM slots that are RUNNING but carry
; SCRIPT_ID_TABLE == 0.  An id of 0 cannot be matched by
; _vm_stop_script, so the SCUMM restart idiom (STOP_SCRIPT n; CALL_BG n)
; stops replacing and starts stacking - one permanent resident per restart,
; until the getDist channel and the sentence system deadlock.
;
; Five VICE watchpoint runs produced one ambiguous hit.  This ring answers
; the one open question - WHAT CREATES AN id=0 INSTANCE - in a single
; monitor-free play session, per docs/debugging.md step 5.
;
; The two candidate mechanisms and how the record stream tells them apart:
;
;   (A) the slot is ALLOCATED with INIT_SCRIPT_ID == 0.
;       Signature: an OT_ALLOC record with id=00.  Its ret= field is the
;       return address of the _vm_find_and_init_slot caller, which names
;       the vm_rom.c call site outright.
;
;   (B) a LIVE slot loses its id (a per-pass cleanup zeroes the id of any
;       slot whose STATE reads 0 at that instant; if the STATE is then
;       restored, the instance is back, unkillable).
;       Signature: an OT_LIVE0 record for slot N with NO OT_ALLOC record
;       for slot N immediately before it.  Usually preceded by an OT_STRIP
;       for the same slot carrying the id it used to have.
;
; A legitimate object-verb script also runs with id 0, so OT_LIVE0 alone is
; not a defect - it is the ALLOC/LIVE0 PAIRING that discriminates.  That is
; why the ring logs the whole slot lifecycle rather than just the suspect
; site.
;
; --- Ring: $F800-$F9FF, WRITE-ONLY from 6502 --------------------------------
; Same region, same one-byte state cell and the same hard constraints as the
; opcode ring - see vm/vmtrace.inc for the full rationale.  In short:
;   * writes to $E000-$FFFF always land in RAM whatever $01 says, but READS
;     there return KERNAL ROM while HIRAM is set (and it is set during play).
;     The ring is therefore written and NEVER read by 6502 code.
;   * DO NOT bank the KERNAL out to "fix" that.  On an EasyFlash in 16K mode
;     clearing HIRAM unmaps ROML *and* ROMH, and the Bank-17 emitter executes
;     from ROMH.  An earlier vm_trace.s did exactly this and JAMmed.
;   * the write pointer has to be readable, so it lives apart from the ring
;     in EasyFlash cart RAM ($DFEF), which is plain RAM from both MAIN and
;     Bank 17 and is unaffected by $01.
;
; ORPHANTRACE and VMTRACE share $F800-$F9FF and $DFEF and are therefore
; MUTUALLY EXCLUSIVE; the Makefile rejects `make VMTRACE=1 ORPHANTRACE=1`
; and each emitter .errors if both defines arrive anyway.
;
; --- FILL AND STOP, armed at every room entry -------------------------------
; The ring does not wrap.  The bug's own measurements (bug doc, "Repro")
; say the orphan count saturates at ~5 and then stays put, so every creation
; event happens in the first handful of sentences after the last entry to the
; deck - exactly the window a fill-and-stop ring armed at room entry keeps.
; A wrapping ring would overwrite precisely that with steady-state polling.
; ============================================================================

ORPHANTRACE_INDEX   = $DFEF   ; next record 0..MAXREC-1, $FF = disarmed/full

ORPHANTRACE_RING_HI = $F8     ; ring base = $F800
ORPHANTRACE_RECSIZE = 8
ORPHANTRACE_MAXREC  = 64      ; 64 * 8 = 512 B, exactly $F800-$F9FF

; --- Where the emitter lives, and why it is not in Bank 17 --------------
; All five events are written by ONE routine in MAIN's LOWCODE segment
; (game/orphan_trace_main.s).  Bank 17 reaches it through an indirect jump
; through OT_VECTOR, a two-byte pointer in cart RAM that both banks can see
; (not through the MAINCALL trampoline).  OT_VECTOR is still $DFBC, MAINCALL
; vector 7, which is svc_mc7 now: rom/romcall_asm.s stops an ORPHANTRACE
; build with an .error until OT_VECTOR gets a home of its own.  A plain `jmp (vec)`
; into LOWCODE is enough because LOWCODE lives at $4000-$7FFF, which is RAM
; in every $01 / cart state that can occur here, and unlike MAINCALL it
; preserves A, X and the flags - so the hooks can pass the event type in A.
;
; A self-contained emitter (~140 B) would not fit Bank 17; in MAIN it costs
; Bank 17 eighteen bytes of hook.
;
; --- Record: 8 bytes ----------------------------------------------------
;   +0  event type (below)
;   +1  slot index 0-15
;   +2  SCRIPT_ID_TABLE[slot], as it stands at the moment of the event
;   +3  slot PC lo
;   +4  slot PC hi
;   +5  slot bank
;   +6  VM-origin events: return address lo of the HOOKED ROUTINE's caller
;       MAIN-origin events: the slot's STATE byte
;   +7  VM-origin: that return address hi       MAIN-origin: 0
;
; Bit 7 of the type says which: set = raised from Bank 17 (so +6/+7 is a
; return address), clear = raised from MAIN's per-frame scan.
OT_EV_ALLOC    = $81   ; vm_find_and_init_slot allocated a slot
OT_EV_SLOTSTOP = $83   ; vm_slot_stop halted ACTIVE_SLOT
OT_EV_STOPSCR  = $84   ; vm_stop_script matched and halted a slot
OT_EV_STRIP    = $02   ; per-frame cleanup zeroed a DEAD slot's non-zero id
OT_EV_LIVE0    = $05   ; a slot became LIVE while carrying id 0

; The emitter's LOWCODE address, meant to be published by install_trampoline
; with MAINCALL.  $DFBC is MAINCALL vector 7 (svc_mc7) today, so an
; ORPHANTRACE build stops at romcall_asm.s's .error (see above).
OT_VECTOR      = $DFBC
