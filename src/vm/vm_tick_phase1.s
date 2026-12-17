; VM Tick Phase 1 - Assembly scheduler for delay/wait checking
; Replaces ~500 lines of unrolled C code with looped assembly (~400 bytes)
; Iterates over 8 slots using address lookup tables
;
; Called from vm_tick_impl() via: vm_tick_phase1()

.export _vm_tick_phase1

; Import shared lookup tables from vm_slot_helpers.s (avoid RODATA duplication)
.import slot_base_lo, slot_base_hi, bit_masks
.import local_base_lo, local_base_hi
.import save_base_lo, save_base_hi
.import _vm_find_and_init_slot
.import _vm_lookup_global_index

; Slot state constants
SLOT_INACTIVE  = 0
SLOT_RUNNING   = 1
SLOT_WAITING   = 2
SLOT_DELAYED   = 3

; Wait type constants
WAIT_GETOWN      = 1   ; RETIRED (synchronous: vm_getown_sync)
WAIT_FINDOBJ     = 2   ; RETIRED (synchronous)
WAIT_WALK        = 3
WAIT_NPC0_WALK   = 4
WAIT_NPC1_WALK   = 5
WAIT_DIALOGUE    = 6
WAIT_GETSTATE    = 7   ; RETIRED (synchronous)
WAIT_GETACTOR    = 8   ; RETIRED (synchronous)
WAIT_CAMERA      = 9
WAIT_GETINVCOUNT = 10   ; RETIRED (synchronous)
WAIT_FINDINV     = 11   ; RETIRED (synchronous)
WAIT_SETOBJNAME  = 12
WAIT_GETACTROOM  = 13   ; RETIRED (synchronous)
WAIT_GETDIST     = 14
WAIT_GETVERBENTRY = 15
WAIT_GETACTWALKBOX = 16   ; RETIRED (synchronous)
WAIT_CLASSOFIS     = 17   ; RETIRED (synchronous)
WAIT_NESTCHILD     = 18   ; caller of a nested callee that parked on getDist
                          ; (or on its own child); DELAY_LO = child slot.
                          ; vm_slot_helpers.s vm_run_slot_until_idle 8c.
; Slot field offsets within 7-byte structure
SLOT_OFF_STATE     = 2
SLOT_OFF_WAIT_TYPE = 3
SLOT_OFF_DELAY_LO  = 4
SLOT_OFF_DELAY_HI  = 5

; External addresses
; Script-delay step (game/frame_clock.s, rom/romcall.h SCRIPT_DELAY_STEP_ADDR):
; min(measured frames elapsed, clamp(Var[19] VAR_TIMER_NEXT, 1, 15)) — the
; original engine's `decreaseScriptDelay(delta)` amount, NOT measured time.
SCRIPT_DELAY_STEP     = $CF90
VM_WALK_ACTIVE        = $CFA1
VM_NPC0_WALK_ACTIVE   = $02D6
VM_NPC1_WALK_ACTIVE   = $02D7
VM_CAMERA_PANNING     = $025C
VM_CAMERA_BUSY        = $4170   ; VMSTATE: panning OR follow-latch glide in flight (cam_gate.s)
VM_PENDING_SETOBJNAME = $19BF
; getOwn resolves in its opcode (vm_getown_sync below); $CF99 is GETOWN_RESOLVE_TMP.
VM_FINDOBJ_RESULT     = $CF9E
VM_GETSTATE_RESULT    = $02F6
VM_GETACTOR_QUERY     = $02F7
VM_GETACTOR_ID        = $02F8
VM_GETACTOR_RESULT_LO = $02F9
VM_GETACTOR_RESULT_HI = $02FA
VM_GETINVCOUNT_RESULT = $02FC
VM_FINDINV_RESULT     = $02FF
VM_GETDIST_RESULT     = $19C0  ; Relocated 2026-07-25 from $030F (loader-blob stomp zone); earlier from $0C16/$CFDA
VM_GETDIST_OWNER      = $CFF7  ; Slot that queued current getDist, $FF if none (set by _vm_handle_getdist)
VM_GETVERB_RESULT     = $CFBE
VM_CLASSOFIS_RESULT   = $1866   ; relocated 2026-06-02 from $CFBA (FONT_TMP alias) — see romcall.h
VM_GLOBAL_VAL_LO      = $CF5B
VM_GLOBAL_VAL_HI      = $CF5C
EVAL_STACK_BASE       = $40AC
STACK_PTR             = $CF30
ACTIVE_SLOT           = $CF4D

; Per-slot getObjectOwner resolution (replaces the shared $CF99/$CF9A channel).
; getown_resolve_obj reads the owner byte straight out of obj_state — which
; lives below $8000, so it is plain RAM even in the Bank-17 cart-on context
; (no bank switch).  Object-model migration: unified table,
; ObjectState = 2 bytes {state, owner}, stride 2; owner of obj N is at
; $1DF5 + N*2 (OBJ_STATE_OWNER = $1DF4 + 1, pinned OBJ_CORE).
;   (Was floating BSS; a BSS shift desynced this equate →
;   off-by-one-object getOwner reads → the USE-meat reach bug.  Now
;   linker-pinned via c64_4000.cfg OBJ_CORE_MEM — keep in sync.)
; N*2 can reach 470 (> 255), so the owner read splits on bit 8: ids < 128 use
; $1DF5,Y directly; ids >= 128 use $1EF5,Y ($1DF5 + 256).  Keep in sync with
; objects.h (MAX_OBJECTS) and src/game.lbl (_obj_state).
OBJ_STATE_OWNER       = $1DF5   ; $1DF4 (_obj_state, pinned OBJ_CORE) + 1
OBJ_STATE_OWNER_HI    = $1EF5   ; OBJ_STATE_OWNER + 256 (for id*2 >= 256)
.include "game_limits.inc"
; MAX_OBJECTS from game_limits.inc (generated)
OWNER_ROOM            = $0F
GETOWN_RESOLVE_TMP    = $CF99   ; freed by retiring the shared channel (was VM_GETOWN_OBJ)

; ZP pointers
ZP_PTR_LO = $F7
ZP_PTR_HI = $F8
ZP_PTR2_LO = $F5    ; Secondary ZP pointer for slot base in helpers
ZP_PTR2_HI = $F6

; Scratch temps at $CF54-$CF57 (safe during phase 1, before slot execution)
SCRATCH_0 = $CF54   ; loop counter
SCRATCH_1 = $CF55   ; temp

; GATE_BITS ($413C): bitfield of "a WAITING slot of this type exists",
; recomputed from scratch at every _vm_tick_phase1 entry (inside the delay
; loop, which already reads each slot's state) and consumed entirely within
; the same phase1 call — check_flag_wait skips its 16-slot scan when the
; type's gate bit is clear.  Bits: see wait_gate_tbl below.
;
; Lives in the MAIN VMSTATE block (src/vm/vm_main_state.s).  Until
; 2026-10-19 it sat at $C8E4, the retired STACKPTR_SAVE byte, inside the
; z-mask buffer: the mask clobbering it was harmless (write-before-read
; within one call), but every tick's write corrupted one MASK byte in rooms
; whose mask reaches row 113.
GATE_BITS      = $413C

; Wait results are pushed directly to the per-slot save areas ($40BC+) by
; the wait handlers below.

.segment "CODE"

; =============================================================================
; void vm_tick_phase1(void)
; Phase 1 of vm_tick: handle delays, wait conditions, and result pushing
; for all 8 slots. Does NOT handle cutscene skip (kept in C, slot 0 only).
;
; Wait-for-result opcodes (GETOWN, FINDOBJ, etc.) push their results
; directly to the waiting slot's eval stack save area at $40BC+.
; vm_eval_stack_restore in the Phase 2 dispatch loop loads the result
; into the shared eval stack before the slot resumes execution.
; =============================================================================
; Sentence-start infrastructure addresses.
GLOBALS_BASE          = $CC20
INIT_BANK             = $CFE0
INIT_FREEZE_PROOF        = $0333
INIT_SCRIPT_ID        = $0339
LAST_INIT_SLOT        = $CFDC
VM_SLOT_FREEZE_PROOF_MASK    = $1DAD     ; LO: slots 0-7
VM_SLOT_FREEZE_PROOF_MASK_HI = $1698     ; HI: slots 8-15 (F2′ split)
GSCRIPT_BUF_ORIGIN_HI = $026E
GSCRIPT_BUF           = $1C00   ; relocated from $0334 2026-09-20; must match
                                ; refill_data in rom/romcall_asm.s
BANK_GSCRIPT_IDX      = 34

; Per-slot eval stack save areas (must match vm_slot_helpers.s)
EVAL_SAVE_BASE = $40BC          ; 128 bytes: 8 slots x 16 bytes (slots 0-7).
                                ; Slots 8-15 use save_base_lo/_hi → $1608+.
STACKPTR_SAVE  = $1699          ; 16 bytes: 1 per slot, indexed by ACTIVE_SLOT.
                                ; F2′ relocation 2026-05-14 (was $C8E4 — see
                                ; vm_slot_helpers.s for history).

_vm_tick_phase1:
        ; NOTE (perf): the per-tick INACTIVE save-area clear loop
        ; that used to live here was removed — it re-zeroed ~10-12 idle slots'
        ; 16-byte save areas every tick (~2.5k cycles) for nothing.  The
        ; invariant it enforced ("a slot's save area + STACKPTR_SAVE are zero
        ; when it starts running") is already guaranteed at ALLOCATION time by
        ; _vm_find_and_init_slot's @clear_save block (vm_slot_helpers.s), which
        ; every activation path funnels through.  RUNNING/WAITING/DELAYED
        ; slots keep their saved eval stack across ticks (OP_GETDIST @busy
        ; needs its [thing_a, thing_b] args preserved — see LS_202 history).
        ; An INACTIVE slot's save area may now hold stale garbage between
        ; release and reuse; nothing reads it in that window (wake/push paths
        ; only touch WAITING slots, the runner only RUNNING ones).

        ; === Deferred sentence script start (global scripts only) ===
        ; check_pending_sentence writes the global script# here.
        ; Room scripts are started directly by check_pending_sentence.
        ; RELOCATED 2026-07-25 from $0308 (loader-blob stomp zone +
        ; game_change_room PARAM_SY_HI alias — see romcall.h).
SENTENCE_START_CMD = $19C1
; The game's OWN live sentence globals (game.json "sentence_vars" ->
; game_limits.inc GS_SENT_*; MI1 Var[107..109]; 0 = the game has none and
; every write below is assembled out).
SENTENCE_VERB      = GS_SENT_VERB_ADDR
SENTENCE_OBJ1_LO   = GS_SENT_OBJ1_ADDR
SENTENCE_OBJ1_HI   = GS_SENT_OBJ1_ADDR+1
SENTENCE_OBJ2_LO   = GS_SENT_OBJ2_ADDR
SENTENCE_OBJ2_HI   = GS_SENT_OBJ2_ADDR+1
; doSentence args mailbox — clobber-proof snapshot taken at
; OP_DO_SENTENCE(_ARGS) time (SENT_MBX_* in romcall.h).  The dispatched slot's
; locals are populated from HERE, not the live Var[107..109] globals, because
; SC_023 rewrites Var[108] every tick and the dispatch happens up to ~8 frames
; after the click.
SENT_MBX_VERB      = $19C3
SENT_MBX_OBJ1_LO   = $19C4
SENT_MBX_OBJ1_HI   = $19C5
SENT_MBX_OBJ2_LO   = $19C6
SENT_MBX_OBJ2_HI   = $19C7

        lda SENTENCE_START_CMD
        bne :+
        jmp @no_sentence_start
:
        ; Save script_num, clear command
        pha
        lda #0
        sta SENTENCE_START_CMD

        ; Index lookup: $8000 + script_num * 5 in BANK_GSCRIPT_IDX, refilled
        ; into GSCRIPT_BUF, entry[1..4] staged to $0335-$0338.  This used to
        ; be ~30 bytes of inline multiply plus a bare `jsr $031C`, which
        ; worked only while GSCRIPT_BUF sat ON the staging area and the
        ; refill filled it as a side effect (see _vm_lookup_global_index's
        ; header).  Calling the helper is smaller AND keeps the two index
        ; paths honest about staging.
        pla
        sta LAST_INIT_SLOT              ; script_num (read back below for
                                        ; INIT_SCRIPT_ID; the helper also
                                        ; stamps $CFDC with it)
        jsr _vm_lookup_global_index

        lda #$FF
        sta GSCRIPT_BUF_ORIGIN_HI      ; invalidate buffer

        lda GSCRIPT_BUF                 ; bank
        bne :+                          ; bank=0 → script not present
        jmp @no_sentence_start          ; (long branch — too far for beq)
:
        sta INIT_BANK

        ; Sentence scripts: PC = 0 (no prologue skip, script starts at beginning)
        lda #0
        sta $CF54                       ; PC_LO = 0
        sta $CF55                       ; PC_HI = 0

        lda LAST_INIT_SLOT              ; script_num
        sta INIT_SCRIPT_ID
        lda #1
        sta INIT_FREEZE_PROOF

        jsr _vm_find_and_init_slot
        bne @no_sentence_start          ; all slots busy

        ; Write 3 locals: verb, objectA (16-bit), objectB (16-bit).
        ; Source from the mailbox snapshot (SENT_MBX_*), NOT the live
        ; Var[107..109] globals — SC_023 zeroes Var[108] in the multi-frame
        ; window between the click and this deferred start, which is exactly
        ; the inventory-examine "I can't reach it." bug.
        ldx LAST_INIT_SLOT
        lda local_base_lo,x
        sta ZP_PTR_LO
        lda local_base_hi,x
        sta ZP_PTR_HI
        ; Local[0] = verb (u8)
        lda SENT_MBX_VERB
        ldy #0
        sta (ZP_PTR_LO),y
        iny
        lda #0
        sta (ZP_PTR_LO),y
        ; Local[1] = objectA (u16)
        lda SENT_MBX_OBJ1_LO
        ldy #2
        sta (ZP_PTR_LO),y
        lda SENT_MBX_OBJ1_HI
        iny
        sta (ZP_PTR_LO),y
        ; Local[2] = objectB (u16)
        lda SENT_MBX_OBJ2_LO
        ldy #4
        sta (ZP_PTR_LO),y
        lda SENT_MBX_OBJ2_HI
        iny
        sta (ZP_PTR_LO),y

        ; Reset Var[107..110] now that they've been captured into the
        ; dispatched slot's locals.  Mirrors ScummVM SC_011's STG G[107]=G[111]
        ; + clear of G[108..110].  SCUMM64's SC_002 doesn't always route through
        ; SC_011 (the common $0384 STARTOBJ_V exit jumps to SC_012 only), so
        ; without this engine-side reset Var[107] stays pinned to the just-
        ; dispatched verb and the next scene click re-fires it instead of the
        ; post-action default.  Without this: "open door, then walk-to door"
        ; silently re-runs the OPEN handler instead of WALKTO's LDROOM.
        ; (Companion reset in verb_dispatch.s @write_sentence_locals covers
        ; the rare room-sentence path; this is the global-sentence path that
        ; SC_002 actually hits via VAR_SENTENCE_SCRIPT pinned to script #2.)
        ; Which globals these are is game data (game.json "sentence_vars";
        ; MI1 verb 107, obj1/obj2 108/109, awaiting 110, default_verb 111,
        ; remembered_verb 181).  A null slot assembles its write out.
.if GS_SENT_DEFAULT_VERB_ADDR
        lda GS_SENT_DEFAULT_VERB_ADDR   ; default verb lo
        sta SENTENCE_VERB
        lda GS_SENT_DEFAULT_VERB_ADDR+1 ; default verb hi
        sta SENTENCE_VERB+1
.endif
        lda #0
.if GS_SENT_OBJ1_ADDR
        sta SENTENCE_OBJ1_LO
        sta SENTENCE_OBJ1_HI
        sta SENTENCE_OBJ2_LO
        sta SENTENCE_OBJ2_HI
.endif
.if GS_SENT_AWAITING_ADDR
        sta GS_SENT_AWAITING_ADDR       ; awaiting-second-object flag lo
        sta GS_SENT_AWAITING_ADDR+1     ; hi
.endif
.if GS_SENT_REMEMBERED_VERB_ADDR
        ; The remembered verb also clears: MI1's SC_004 prologue does
        ; `if (Var[181]) Var[107] = Var[181]` on every input, so leaving it
        ; pinned to the just-dispatched verb makes the next scene click
        ; re-pin Var[107] back to that verb regardless of what the C-side
        ; current_verb display says. ui_reset_verb already updates the
        ; C-side display; the engine reset closes the loop on the SCUMM side.
        sta GS_SENT_REMEMBERED_VERB_ADDR     ; lo
        sta GS_SENT_REMEMBERED_VERB_ADDR+1   ; hi
.endif

        ; Mark slot as global.  F2′ split: dispatch LO/HI on slot index.
        ; bit_masks is now populated in both halves ($01..$80 mirrored),
        ; so a plain table lookup gives the bit pattern for any slot 0-15.
        ldx LAST_INIT_SLOT
        cpx #8
        bcs @ss_gm_hi
        lda VM_SLOT_FREEZE_PROOF_MASK
        ora bit_masks,x
        sta VM_SLOT_FREEZE_PROOF_MASK
        jmp @ss_done
@ss_gm_hi:
        lda VM_SLOT_FREEZE_PROOF_MASK_HI
        ora bit_masks,x
        sta VM_SLOT_FREEZE_PROOF_MASK_HI
@ss_done:

@no_sentence_start:

        ; NOTE: Sanity recovery removed — with CUTSCENE freeze, states can
        ; legitimately have bit 7 set (0x81=frozen RUNNING, 0x82=frozen WAITING,
        ; 0x83=frozen DELAYED). All Phase 1 comparisons (cmp #1/2/3) naturally
        ; fail for frozen states, so frozen slots are properly skipped.

        ; ===== Combined slot pass: delay decrement + waiter-gate census =====
        ; One walk over all 16 slots does two jobs:
        ;   DELAYED  → decrement the 16-bit counter (unchanged behavior)
        ;   WAITING  → OR the type's gate bit into GATE_BITS so the
        ;              flag-wait checks and getOwn backstop below can skip
        ;              their own 16-slot scans when no waiter of that type
        ;              exists (the common idle state — this was ~3.4k
        ;              cycles/tick of scanning for waiters that don't exist).
        ; Frozen states (bit 7: $82 = frozen WAITING) fail both exact
        ; compares and set no gate — equivalent to before, since the wakers'
        ; own `cmp #SLOT_WAITING` would skip frozen slots anyway.
        lda #0
        sta GATE_BITS
        sta SCRATCH_0
@delay_loop:
        ldx SCRATCH_0
        lda slot_base_lo,x
        sta ZP_PTR_LO
        lda slot_base_hi,x
        sta ZP_PTR_HI
        ldy #SLOT_OFF_STATE
        lda (ZP_PTR_LO),y
        cmp #SLOT_DELAYED
        beq @do_delay
        cmp #SLOT_WAITING
        beq :+
        jmp @delay_next         ; out of branch range since WAIT_NESTCHILD
:
        ; WAITING: accumulate this slot's gate bit (X is reloaded from
        ; SCRATCH_0 at the top of each iteration, so clobbering it is safe)
        ldy #SLOT_OFF_WAIT_TYPE
        lda (ZP_PTR_LO),y
        cmp #WAIT_NESTCHILD
        beq @nestchild
        cmp #18
        bcs @delay_next         ; corrupted type → no gate (scan stays off;
                                ; wakers would not match it either)
        tax
        lda wait_gate_tbl,x
        ora GATE_BITS
        sta GATE_BITS
        jmp @delay_next
@nestchild:
        ; WAIT_NESTCHILD: release once the child is no longer parked on a
        ; query (it got its answer, stopped, or moved on).  Released as
        ; DELAYED 1, not RUNNING: the child, woken later in this same phase
        ; or already runnable, takes its turn this tick and the caller
        ; resumes on the next one -- after it, as runScriptNested would.
        ; A FROZEN child ($82) releases the caller: phase 1 never delivers a
        ; getDist to a frozen waiter, and the freeze is lifted only by a
        ; script that keeps running -- often this very caller (MI1 room 35:
        ; an object script parked on LS_214, frozen by the cutscene, waited
        ; forever).  That is the pre-WAIT_NESTCHILD behaviour for this case.
        ldy #SLOT_OFF_DELAY_LO
        lda (ZP_PTR_LO),y
        tax                     ; X = child slot
        lda slot_base_lo,x
        sta ZP_PTR2_LO
        lda slot_base_hi,x
        sta ZP_PTR2_HI
        ldy #SLOT_OFF_STATE
        lda (ZP_PTR2_LO),y
        cmp #SLOT_WAITING       ; exact: frozen $82 releases (see above)
        bne @nc_release
        ldy #SLOT_OFF_WAIT_TYPE
        lda (ZP_PTR2_LO),y
        cmp #WAIT_GETDIST
        beq @delay_next
        cmp #WAIT_NESTCHILD
        beq @delay_next
@nc_release:
        ldy #SLOT_OFF_DELAY_LO
        lda #1
        sta (ZP_PTR_LO),y
        iny                     ; SLOT_OFF_DELAY_HI
        lda #0
        sta (ZP_PTR_LO),y
        ldy #SLOT_OFF_STATE
        lda #SLOT_DELAYED
        sta (ZP_PTR_LO),y
        jmp @delay_next
@do_delay:
        ; Slot is delayed - advance the 16-bit counter by one nominal engine
        ; tick, mirroring ScummVM's `decreaseScriptDelay(delta)` where
        ; delta = clamp(VAR(VAR_TIMER_NEXT), 1, 15) (scumm.cpp main loop,
        ; script.cpp:1628).  It used to step by 1 per VM tick, i.e. per loop
        ; pass, so every scripted `delay` stretched with the frame rate: the
        ; same cutscene beat ran ~4x longer in the SCUMM bar (4.5 passes/s)
        ; than in a quiet room (11.5).  Stepping by MEASURED time instead is
        ; what the first cut did and it backfired — see the "why scripts are
        ; NOT wall-clock" note in game/frame_clock.s.  SCRIPT_DELAY_STEP lives
        ; in page $CF = plain low RAM, so it reads identically from this bank
        ; and from the MAIN image.  A borrow means the delay is over-consumed
        ; -> clamp to 0; the existing "both bytes zero -> RUNNING" check below
        ; then wakes it.
        ldy #SLOT_OFF_DELAY_LO
        lda (ZP_PTR_LO),y
        sec
        sbc SCRIPT_DELAY_STEP
        sta (ZP_PTR_LO),y
        ldy #SLOT_OFF_DELAY_HI
        lda (ZP_PTR_LO),y
        sbc #0
        sta (ZP_PTR_LO),y
        bcs @check_done         ; no borrow - counter still valid
        lda #0                  ; borrow - clamp both bytes (Y = DELAY_HI)
        sta (ZP_PTR_LO),y
        ldy #SLOT_OFF_DELAY_LO
        sta (ZP_PTR_LO),y
@check_done:
        ; Check if delay finished (both bytes zero)
        ldy #SLOT_OFF_DELAY_LO
        lda (ZP_PTR_LO),y
        bne @delay_next
        ldy #SLOT_OFF_DELAY_HI
        lda (ZP_PTR_LO),y
        bne @delay_next
        ; Both zero - set RUNNING
        ldy #SLOT_OFF_STATE
        lda #SLOT_RUNNING
        sta (ZP_PTR_LO),y
@delay_next:
        inc SCRATCH_0
        lda SCRATCH_0
        cmp #16
        beq :+
        jmp @delay_loop
:

        ; ===== Simple flag-based wait checks =====
        ; WAIT_WALK: check VM_WALK_ACTIVE == 0
        lda #WAIT_WALK
        ldx #<VM_WALK_ACTIVE
        ldy #>VM_WALK_ACTIVE
        jsr check_flag_wait

        ; WAIT_NPC0_WALK: check VM_NPC0_WALK_ACTIVE == 0
        lda #WAIT_NPC0_WALK
        ldx #<VM_NPC0_WALK_ACTIVE
        ldy #>VM_NPC0_WALK_ACTIVE
        jsr check_flag_wait

        ; WAIT_NPC1_WALK: check VM_NPC1_WALK_ACTIVE == 0
        lda #WAIT_NPC1_WALK
        ldx #<VM_NPC1_WALK_ACTIVE
        ldy #>VM_NPC1_WALK_ACTIVE
        jsr check_flag_wait

        ; WAIT_CAMERA: check VM_CAMERA_BUSY == 0.  ScummVM's waitForCamera is
        ; `camera._cur.x/8 != camera._dest.x/8`, and in follow mode the
        ; destination is the followed actor, so followCamera+waitForCamera
        ; (SC_125, room 19 LS_204) waits for the catch-up glide, not only
        ; for a panCameraTo.  cam_gate.s keeps BUSY = panning || (latched &&
        ; scroll_x != clamped target) and clears it with PANNING.
        lda #WAIT_CAMERA
        ldx #<VM_CAMERA_BUSY
        ldy #>VM_CAMERA_BUSY
        jsr check_flag_wait

        ; WAIT_SETOBJNAME: check VM_PENDING_SETOBJNAME == 0
        lda #WAIT_SETOBJNAME
        ldx #<VM_PENDING_SETOBJNAME
        ldy #>VM_PENDING_SETOBJNAME
        jsr check_flag_wait

        ; (The WAIT_DIALOGUE scan that lived here went with OP_DIALOGUE_WAIT,
        ; retired: dialogue scripts poll a global instead.)

        ; ===== Result wait checks (GETOWN, FINDOBJ, GETSTATE, GETACTOR, GETINVCOUNT, FINDINV) =====
        ; Each pushes result directly to the slot's eval stack save area.
        ; vm_eval_stack_restore in the dispatch loop loads it before execution.
        ;
        ; ALSO a standalone entry point (resolve_result_waits): the
        ; game_change_room SECTION B.5/C settle loops run a single slot via
        ; VM_FUNC_RUN_EXIT_SLOT — a path where _vm_tick_phase1 never
        ; executes.  Their servicers fill the sentinel channels (e.g.
        ; VM_GETSTATE_RESULT), but nothing DELIVERED the result into the
        ; waiting slot's eval-stack save area — vm_run_one_slot then
        ; force-resumed the slot past its query with an EMPTY restored
        ; stack, and the next comparison popped stale save-area garbage
        ; (eval-stack underflow).  Found live: the foyer entry's
        ; `getState(885) == 1` gate read a leftover 1 from the door-open
        ; click chain and opened the mansion hole before the cutscene ever
        ; ran.  The dispatcher's
        ; RUN_EXIT_SLOT arm now calls this block before each single-slot
        ; run, mirroring the main loop's phase1 ordering.  Idempotent: only
        ; WAITING slots with a matching wait type consume anything.
        ; Falls through from _vm_tick_phase1 above (label is transparent);
        ; the rts at the end of the WAIT_CLASSOFIS check ends both.
.export resolve_result_waits
resolve_result_waits:

        ; WAIT_GETOWN / WAIT_FINDOBJ / WAIT_GETSTATE delivery arms DELETED:
        ; both opcodes resolve synchronously in the handler now (MAINCALL),
        ; so no slot ever parks on them and these arms could never fire.

        ; WAIT_GETACTOR / WAIT_GETACTROOM / WAIT_GETACTWALKBOX delivery arm
        ; DELETED: vm_getactor.s resolves the channel synchronously
        ; inside the opcode now, so no slot parks on any of the
        ; three types.  This also retires the QUERY/ID readiness dance and the
        ; first-match routing that caused the room-52 camera crosstalk.

        ; WAIT_GETINVCOUNT / WAIT_FINDINV delivery arms DELETED
        ; (synchronous in the handler now — see above).

        ; WAIT_GETDIST: specialised push — goes only to VM_GETDIST_OWNER
        ; (set in _vm_handle_getdist @free).  Prevents push_result_u8's
        ; generic "first matching waiter wins" scan from handing slot A's
        ; result to slot B when a serialization race slips through.
        lda VM_GETDIST_RESULT
        cmp #$FF
        beq @skip_getdist
        lda VM_GETDIST_OWNER
        cmp #$FF
        beq @skip_getdist        ; no owner recorded → nothing to deliver
        tax                       ; X = owner slot
        lda slot_base_lo,x
        sta ZP_PTR2_LO
        lda slot_base_hi,x
        sta ZP_PTR2_HI
        ldy #SLOT_OFF_STATE
        lda (ZP_PTR2_LO),y
        cmp #SLOT_WAITING
        bne @skip_getdist         ; owner no longer waiting — drop result
        ldy #SLOT_OFF_WAIT_TYPE
        lda (ZP_PTR2_LO),y
        cmp #WAIT_GETDIST
        bne @skip_getdist         ; owner moved on to a different wait
        ; Wake owner: state → RUNNING, push result into its save area
        ldy #SLOT_OFF_STATE
        lda #SLOT_RUNNING
        sta (ZP_PTR2_LO),y
        ldx VM_GETDIST_OWNER
        lda save_base_lo,x
        sta ZP_PTR2_LO
        lda save_base_hi,x
        sta ZP_PTR2_HI
        lda VM_GETDIST_RESULT
        ldy #0
        sta (ZP_PTR2_LO),y       ; save_area[0] = result_lo
        iny
        lda #0
        sta (ZP_PTR2_LO),y       ; save_area[1] = 0
        lda #1
        sta STACKPTR_SAVE,x      ; one entry pushed
        lda #$FF
        sta VM_GETDIST_OWNER     ; consumed — reset so next query can claim
@skip_getdist:

        ; WAIT_GETVERBENTRY: check VM_GETVERB_RESULT != 0xFF
        lda VM_GETVERB_RESULT
        cmp #$FF
        beq @skip_getverb
        lda #WAIT_GETVERBENTRY
        ldx #<VM_GETVERB_RESULT
        ldy #>VM_GETVERB_RESULT
        jsr push_result_u8
@skip_getverb:

        ; WAIT_CLASSOFIS delivery arm DELETED (synchronous now).
        rts

; =============================================================================
; check_flag_wait: For all 8 slots, if STATE==WAITING && WAIT_TYPE==A,
; and the flag at (Y:X) == 0, set RUNNING
; Input: A = wait type to match, X/Y = flag address lo/hi
; =============================================================================
check_flag_wait:
        sta SCRATCH_1           ; save wait_type
        stx ZP_PTR_LO          ; flag address lo (temp reuse)
        sty ZP_PTR_HI          ; flag address hi (temp reuse)
        ; Waiter-gate: skip the flag read AND the 16-slot scan when the
        ; combined pass saw no WAITING slot of this type (GATE_BITS).
        tax                     ; X = wait_type (args already stashed above)
        lda wait_gate_tbl,x
        and GATE_BITS
        beq @cfw_done           ; no waiter of this type this tick
        ; Check flag value first - if non-zero, condition not met, skip all
        ldy #0
        lda (ZP_PTR_LO),y
        bne @cfw_done           ; Flag != 0, condition not ready

        ; Flag is 0 — scan all 8 slots
        lda #0
        sta SCRATCH_0           ; slot index
@cfw_loop:
        ldx SCRATCH_0
        lda slot_base_lo,x
        sta ZP_PTR2_LO
        lda slot_base_hi,x
        sta ZP_PTR2_HI
        ; Read state
        ldy #SLOT_OFF_STATE
        lda (ZP_PTR2_LO),y
        cmp #SLOT_WAITING
        bne @cfw_next
        ; Read wait_type
        ldy #SLOT_OFF_WAIT_TYPE
        lda (ZP_PTR2_LO),y
        cmp SCRATCH_1
        bne @cfw_next
        ; Match! Set RUNNING
        ldy #SLOT_OFF_STATE
        lda #SLOT_RUNNING
        sta (ZP_PTR2_LO),y
@cfw_next:
        inc SCRATCH_0
        lda SCRATCH_0
        cmp #16
        bne @cfw_loop
@cfw_done:
        rts

; =============================================================================
; push_result_u8: Find first slot waiting for given type, push u8 result
; directly to the slot's eval stack save area.
; Input: A = wait type, X/Y = result address lo/hi
;
; Exported so vm_run_slot_until_idle (in vm_slot_helpers.s) can resolve a
; nested callee's wait yield inline — required for SC_004's
; `startScript(8); Var[110] = Var[105];` flow against SC_008.
; push_result_u8_direct DELETED: its only caller was the nested
; runner's bespoke WAIT_CLASSOFIS resolver, which is gone now that
; OP_CLASSOFIS resolves synchronously.

push_result_u8:
        sta SCRATCH_1           ; save wait_type
        stx ZP_PTR_LO          ; result address
        sty ZP_PTR_HI

        lda #0
        sta SCRATCH_0           ; slot index
pru_loop:
        ldx SCRATCH_0
        lda slot_base_lo,x
        sta ZP_PTR2_LO
        lda slot_base_hi,x
        sta ZP_PTR2_HI
        ldy #SLOT_OFF_STATE
        lda (ZP_PTR2_LO),y
        cmp #SLOT_WAITING
        bne pru_next
        ldy #SLOT_OFF_WAIT_TYPE
        lda (ZP_PTR2_LO),y
        cmp SCRATCH_1
        bne pru_next
pru_deliver:
        ; Match! Set RUNNING first (ZP_PTR2 still has slot base)
        ldy #SLOT_OFF_STATE
        lda #SLOT_RUNNING
        sta (ZP_PTR2_LO),y
        ; Read result byte (ZP_PTR has result address)
        ldy #0
        lda (ZP_PTR_LO),y      ; result byte
        pha                     ; save on hardware stack
        ; Load save area base into ZP_PTR2 (slot base no longer needed)
        ldx SCRATCH_0
        lda save_base_lo,x
        sta ZP_PTR2_LO
        lda save_base_hi,x
        sta ZP_PTR2_HI
        ; Write result to save area entry 0: [result_lo, 0]
        pla
        ldy #0
        sta (ZP_PTR2_LO),y     ; save_area[0] = result_lo
        iny
        lda #0
        sta (ZP_PTR2_LO),y     ; save_area[1] = 0 (hi byte)
        ; Set saved stack pointer to 1 (one entry pushed)
        lda #1
        sta STACKPTR_SAVE,x
        rts                     ; Only first match consumes result
pru_next:
        inc SCRATCH_0
        lda SCRATCH_0
        cmp #16
        bne pru_loop
        rts

; =============================================================================
; getown_resolve_obj: resolve getObjectOwner for one object, synchronously,
; by reading obj_state owner directly from low RAM (no shared channel, no bank
; switch — obj_state is below $8000).  Mirrors obj_state_val.s's owner read.
; Input:  A = obj id (low byte; ids >255 collapse to low byte, matching the
;             pre-existing u8 channel behaviour — >=MAX_OBJECTS → OWNER_ROOM).
; Output: A = owner (0 if obj==0, OWNER_ROOM if out-of-table).
; Clobbers: A, X, Y, GETOWN_RESOLVE_TMP ($CF99).  Preserves SCRATCH_0/1.
; =============================================================================
.export getown_resolve_obj
getown_resolve_obj:
        cmp #0
        bne @nz
        rts                     ; obj 0 → owner 0 (SCUMM convention)
@nz:
        cmp #MAX_OBJECTS
        bcc @in_table
        lda #OWNER_ROOM         ; >= MAX_OBJECTS → room-owned
        rts
@in_table:
        ; owner = OBJ_STATE_OWNER + obj*2 ; split on bit 8 of obj*2
        asl a                   ; A = (obj*2) lo, C = (obj*2) bit 8
        bcc @lo
        tay
        lda OBJ_STATE_OWNER_HI,y   ; obj*2 >= 256
        rts
@lo:    tay
        lda OBJ_STATE_OWNER,y       ; obj*2 < 256
        rts

; =============================================================================
; void vm_getown_sync(void)
; getObjectOwner, resolved SYNCHRONOUSLY for the opcode handlers: the object
; id is in VM_GLOBAL_VAL_LO/HI on entry, the owner replaces it (hi = 0).
; id >= 256 is a room object (OWNER_ROOM), else the obj_state owner
; byte -- without a yield.  ScummVM's o5_getObjectOwner is a plain read,
; and MI1's scripts are written for that: SC_002 counts in Var[100] across two
; getObjectOwner calls while SC_156 writes Var[100] = getRandomNr(232)
; every pass, so the yield handed SC_002 a random counter and it chained
; to SC_003 ("That doesn't seem to work.") whenever the draw was 1.
; tools/checks/scan_sync_query_loops.py --set control lists the
; three getOwn loops in the corpus; all are bounded iterations over object
; ids, none waits on another script, so nothing can spin.
; Clobbers: A, X, Y, GETOWN_RESOLVE_TMP.
; =============================================================================
.export _vm_getown_sync
_vm_getown_sync:
        lda VM_GLOBAL_VAL_HI
        beq @gs_lo
        lda #OWNER_ROOM
        bne @gs_sto                     ; always
@gs_lo: lda VM_GLOBAL_VAL_LO
        jsr getown_resolve_obj
@gs_sto:
        sta VM_GLOBAL_VAL_LO
        lda #0
        sta VM_GLOBAL_VAL_HI
        rts

; push_result_u16 DELETED: its only caller was the WAIT_FINDOBJ
; delivery arm, and findObject now resolves synchronously in the opcode.
; push_result_getactor DELETED — its only callers were the three
; getActor delivery arms above, and that channel is synchronous now.

; Lookup tables (slot_base_lo, slot_base_hi, bit_masks) imported from
; vm_slot_helpers.s to avoid RODATA duplication.

.segment "RODATA"

; wait_type → GATE_BITS bit for the phase1 waiter-gate census (see GATE_BITS
; above).
;
; The rows marked RETIRED belong to query channels that resolve synchronously
; inside their opcode now, so no
; slot can ever park on them.  Their NUMBERS are deliberately left reserved
; rather than renumbered: this table is indexed by wait type, renumbering
; would touch every WAIT_* user for no gain, and a recycled number would make
; a stale slot record alias a live type.  If you add a new wait type, take the
; next unused number — do not reuse a retired one.
;
; Only the types whose phase1 servicing does an UNCONDITIONAL 16-slot scan get
; a bit: the five check_flag_wait types.  All other types are serviced behind
; cheap result-channel sentinel tests ($FF-pending) and need no gate.  Indexed 0..17 by the
; WAIT_* constants at the top of this file — keep in lockstep.
wait_gate_tbl:
        .byte $00               ;  0 (unused)
        .byte $00               ;  1 WAIT_GETOWN RETIRED
        .byte $00               ;  2 WAIT_FINDOBJ RETIRED
        .byte $01               ;  3 WAIT_WALK
        .byte $02               ;  4 WAIT_NPC0_WALK
        .byte $04               ;  5 WAIT_NPC1_WALK
        .byte $00               ;  6 WAIT_DIALOGUE    (sentinel-gated)
        .byte $00               ;  7 WAIT_GETSTATE RETIRED
        .byte $00               ;  8 WAIT_GETACTOR RETIRED
        .byte $08               ;  9 WAIT_CAMERA
        .byte $00               ; 10 WAIT_GETINVCOUNT RETIRED
        .byte $00               ; 11 WAIT_FINDINV RETIRED
        .byte $10               ; 12 WAIT_SETOBJNAME
        .byte $00               ; 13 WAIT_GETACTROOM RETIRED
        .byte $00               ; 14 WAIT_GETDIST     (sentinel-gated)
        .byte $00               ; 15 WAIT_GETVERBENTRY (sentinel-gated)
        .byte $00               ; 16 WAIT_GETACTWALKBOX RETIRED
        .byte $00               ; 17 WAIT_CLASSOFIS RETIRED
