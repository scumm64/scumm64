; ============================================================================
; slotprof.inc - per-slot service counters.  DEBUG BUILD ONLY.
;
; Built only by `make SLOTPROF=1`, which passes --asm-define SLOTPROF to the
; Bank-17 link.  Without it the hook in vm/vm_slot_helpers.s assembles to
; nothing, so the shipping build pays neither bytes nor cycles.
;
; WHY THIS EXISTS
; ---------------
; A scheduler bug that silently
; drops a slot looks exactly like a performance win.  The round-robin scan
; off-by-one starved slot 15 forever, and the first three things
; it did were all "gains": room 33 got 1.25x faster, the budget sweep showed
; inflated numbers, and nothing looked wrong until a playtest of the intro
; found it hung.
;
; The reason that class of bug hides is that NOTHING OBSERVABLE FROM THE
; MONITOR distinguishes a starved slot from a healthy poller:
;
;   * STATE stays SLOT_RUNNING either way - OP_YIELD ends the timeslice but
;     leaves the slot RUNNING, so "seen RUNNING" is not evidence of progress.
;   * the slot's saved PC is written only at the yield point (there is no
;     opcode cap any more; see _vm_run_one_slot), and a poll loop yields at
;     the SAME instruction every pass - so a healthy poller's PC is just as
;     constant as a starved one's.
;   * SCRIPT_ID_TABLE, the delay fields and the eval-stack save area are all
;     unchanged by an ordinary service too.
;
; So the engine has to say it.  One counter per slot, bumped once per service,
; is the whole mechanism: `services == 0 while STATE == RUNNING and the main
; loop turned over` is starvation, with no interpretation needed.
;
; What a player feels is the PER-SLOT service rate, not total throughput or
; fps; this table measures it rather than inferring it from fps.
;
; --- Table: $1CF0-$1CFF, 16 x u8, READ-WRITE from Bank 17 -------------------
; $1CF0 is the top of the VM_SCRIPT_WINDOW reserved remainder: if chunked
; script residency ever claims it, SLOTPROF needs a new home.  Unlike the
; VMTRACE / ORPHANTRACE rings it must be READABLE by the code that writes it -
; `inc` is a read-modify-write - and $E000+ reads return KERNAL ROM at the
; $01 = $37 that Bank-17 code runs under (see vm/vmtrace.inc).  Anything below
; $D000 is plain RAM from both banks, which is why the table lives here and
; not with the other debug instruments.
;
; Counters are u8 and WRAP.  tools/perf/perf_fps_sampler.py `verify` zeroes the
; table at the start of every round and keeps rounds short enough that a
; ~10 services/s slot cannot reach 255 (>25 s); it flags 255 as saturated
; rather than trusting it.  Nothing zeroes the table at boot - the harness
; always writes before it reads, and a stale byte in the table is harmless.
;
; Not mutually exclusive with VMTRACE or ORPHANTRACE: different region,
; different pointer, no shared state.
; ============================================================================

SLOTPROF_TAB    = $1CF0      ; 16 x u8: services since the harness last zeroed
SLOTPROF_OPS    = $1BE0      ; u16: opcodes executed, whole VM, free-running
;
; SLOTPROF_OPS answers what an OPCODE costs: with a real opcode count per
; pass, cycles/opcode falls out of the fps the sampler already reads.  Both
; addresses must stay registered with check_mem_collisions.py.
;
; It free-runs and wraps at 65536 (~a minute at 1000 opcodes/pass); the harness
; reads deltas, so the wrap is harmless as long as samples are closer than that.
