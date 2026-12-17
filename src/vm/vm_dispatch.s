; VM ROM Dispatcher - Bank 17
; Pure assembly dispatcher for VM functions
; Uses JSR instead of JMP (JMP doesn't work in ROM context)

.export _vm_rom_dispatch

; Import VM implementations
.import _vm_init_impl
.import resolve_result_waits
.import _vm_tick_impl
.import _vm_start_impl
.import _vm_start_global_main_impl
.import _vm_cross_room_verb_impl
.import _vm_start_local_nested_impl
.import _vm_run_one_slot

; Function IDs (must match romcall.h)
VM_FUNC_INIT                = 0   ; Clear VM state
; 1, 4, 5 (step, stop, start global) had no external caller: dropped
VM_FUNC_TICK                = 2   ; Scheduler tick (run all active slots)
VM_FUNC_START               = 3   ; Start script in slot
VM_FUNC_START_GLOBAL_NESTED = 6   ; Same + synchronously run to first yield
VM_FUNC_CROSS_ROOM_VERB     = 7   ; Cross-room verb dispatch
VM_FUNC_START_LOCAL_NESTED  = 8   ; Start room-local LS script + nested run
VM_FUNC_RUN_EXIT_SLOT       = 9   ; Run slot 0 only (EX script isolation)

; ROM params location
ROM_PARAM_D = $CF07

.segment "JUMPTAB"

_vm_rom_dispatch:
        ; Read function ID
        lda ROM_PARAM_D

        cmp #VM_FUNC_INIT
        bne not_init
        jsr _vm_init_impl
        rts
not_init:
        cmp #VM_FUNC_TICK
        bne not_tick
        jsr _vm_tick_impl
        rts
not_tick:
        cmp #VM_FUNC_START
        bne not_start
        jsr _vm_start_impl
        rts
not_start:
        cmp #VM_FUNC_START_GLOBAL_NESTED
        bne not_start_global_nested
        jsr _vm_start_global_main_impl
        rts
not_start_global_nested:
        cmp #7
        bne not_xrv
        ; Historical: cc65 software stack used to live at $B800-$BFFF,
        ; shadowed by cart ROMH in 16K mode — so this redirect to $C100
        ; (always RAM) was required for C locals to work.  Stack has
        ; since moved to $1A00-$1AFF (post-2026-05-18; 256 B), outside
        ; any shadow window, so the redirect may now be dead weight.
        ; Leaving as-is until someone audits whether the redirect is
        ; load-bearing for another reason; remove if not.
        lda $02
        pha
        lda $03
        pha
        lda #$00
        sta $02
        lda #$C1
        sta $03
        jsr _vm_cross_room_verb_impl
        pla
        sta $03
        pla
        sta $02
        rts                     ; (was missing until 2026-10-19: A held the
                                ; restored $02 and fell into the ID-8/9 tests)
not_xrv:
        cmp #VM_FUNC_START_LOCAL_NESTED
        bne not_start_local_nested
        jsr _vm_start_local_nested_impl
        rts
not_start_local_nested:
        cmp #VM_FUNC_RUN_EXIT_SLOT
        bne not_run_exit_slot
        ; Deliver any pending sentinel-channel results (getState & co.)
        ; BEFORE force-running the slot — the settle loops' servicers fill
        ; the channels, but without this the slot resumed past its query
        ; with an empty eval stack and compared underflow garbage (the
        ; premature-mansion-hole bug; see resolve_result_waits in
        ; vm_tick_phase1.s).
        jsr resolve_result_waits
        lda $CF04               ; PARAM_A = slot index (caller-supplied)
        jsr _vm_run_one_slot
        rts
not_run_exit_slot:
        rts
