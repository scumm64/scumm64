; =============================================================================
; actor_speed.s — Per-actor walkSpeed flat table
;
; Table: 16 B at $CB46-$CB55, indexed by actor_id (0 unused).
;   entry = (sx & 0x0F) | ((sy & 0x0F) << 4). 0 = "no override".
;
; Persists per-actor walkSpeed across slot rebindings (fixes the LS_202
; pattern where actorOps[STEP_DIST] runs BEFORE putActorInRoom). Replaces
; the previous 4-entry FIFO cache, which raced put_actor_room's yield —
; other actors' STEP_DIST events could evict the entry before drain_putact
; bound the slot and applied the speed.
;
; Calling convention for _actor_speed_set (in vm/vm_rom.c): actor at $CFCE,
; sx at $CF54, sy at $CF55. (vm_rom.c stages sx/sy there for both
; OP_WALKSPEED and ACTOROPS_STEP_DIST already; it also stages actor.)
;
; Calling convention for _actor_speed_apply_for_slot1 / _slot2: no inputs.
; Reads NPC_SLOT0/1_ACTOR ($02D8/$02D9), looks up packed speed, writes
; either to working set ($CFC8/$CFC9, if slot is currently loaded) or to
; backing[N]+24/25.
; =============================================================================

.export _actor_speed_apply_for_slot1
.export _actor_speed_apply_for_slot2

.segment "CODE"

ASC_BASE         = $CB46        ; flat table base — see walkbox_asm.s comment
ASC_TABLE_SIZE   = 16           ; 16 actor slots (id 0 unused, id 1..15 valid)
ASC_ACTOR_ARG    = $CFCE
ASC_SX_ARG       = $CF54
ASC_SY_ARG       = $CF55
ASC_PACKED_TMP   = $CFCF

NPC_SLOT0_ACTOR  = $02D8
NPC_SLOT1_ACTOR  = $02D9
ACTIVE_WALK_SLOT = $CFCD
WS_WORKING_SX    = $CFC8
WS_WORKING_SY    = $CFC9

; Note: actor_speed_cache_set lives in vm/vm_rom.c (its only callers, OP_WALKSPEED
; and ACTOROPS_STEP_DIST, are in bank 17 and can't safely cross-bank-call into
; bank 8 — see comment in rom/romcall_asm.s near _rom_actor_speed_apply_slot1).
; Both banks read and write the same table RAM at $CB46-$CB55.
;
; Probe points from VICE:
;   $CB46+actor      → live table entry for that actor
;   $CA00/$CA01      → slot 1 backing speed (after apply)
;   $CFC8/$CFC9      → working set speed (= active slot's speed)


; ============================================================================
; cache_lookup_a — internal: actor in A → packed in A (0 if no override).
; Returns 0 for actor==0 or actor>=16 (out of range). Clobbers: X.
; ============================================================================
cache_lookup_a:
        cmp #ASC_TABLE_SIZE
        bcs @miss
        cmp #0
        beq @miss
        tax
        lda ASC_BASE,x
        rts
@miss:
        lda #0
        rts


; ============================================================================
; _actor_speed_apply_for_slot1 / _slot2 — neutered along with the
; MAX_WALKERS=3→2 reduction. With only two walker slots dynamically assigned
; (npc_walk.s picks slot 0 or 1 based on which actors are walking), there's no
; fixed walker slot for these "pre-apply at NPC binding" hooks to target.
; The per-actor speed cache at $CB46+actor remains the source of truth;
; npc_walk.s's apply_actor_speed_to_slot reads it and writes to the
; chosen walker slot's backing right before walk_start. drain_putact still
; tail-calls these so the call sites stay legal — just no-op now.
; ============================================================================
_actor_speed_apply_for_slot1:
_actor_speed_apply_for_slot2:
        rts
