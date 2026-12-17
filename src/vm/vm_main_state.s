; vm_main_state.s — the VM's slot 4-7 / eval-stack block, pinned in MAIN.
;
; Segment VMSTATE (c64_4000.cfg) puts this at $4060, right after BOOT0 and
; STARTUP.  MAIN's lower half ($4000-$7FFF) is never shadowed by a cart
; bank, so Bank 17 (VM, at $8000) and MAIN both reach it with plain
; absolute addressing.  ld65 refuses the link if BOOT0+STARTUP grow past
; $4060.
;
; Every consumer still hand-codes these addresses (Bank 17 is a separate
; link and cannot import MAIN symbols): vm_fetch.s, vm_slot_helpers.s,
; vm_tick_phase1.s, vm_cmpops.s, vm_trace.s, conv_local_indexed.s,
; vm_local_tables.inc, vm_rom.c, rom/romcall.h, game/verb_dispatch.s, and
; the slot readers in tools/ (replay_play.py, perf_*.py, click_latency.py).
; The asserts below pin this file to that layout.
;
; Not zeroed by crt0 (zerobss covers BSS only); vm_clear_state clears the
; slot structures, locals, offsets and eval stack, and each slot's save area
; is cleared when the slot is initialised.

.include "game_limits.inc"      ; GAME_VAR_RAM_MAIN_*
.include "ego_bound.inc"        ; EGO_*: the actor the ego object represents

.segment "VMSTATE"

vm_slots_hi:    .res 28         ; slot 4-7 structures, 4 x 7 B
vm_locals_hi:   .res 32         ; slot 4-7 Local[0..3], 4 x 8 B
vm_rom_off_hi:  .res 8          ; slot 4-7 script ROM offsets, u16
vm_msg_off_hi:  .res 8          ; slot 4-7 message-table offsets, u16
vm_eval_stack:  .res 16         ; shared eval stack, 8 x 16-bit
vm_eval_save:   .res 128        ; eval-stack saves, slots 0-7, 16 B each
vm_gate_bits:   .res 1          ; GATE_BITS (vm_tick_phase1.s)
vm_actor_sprsrc: .res 16        ; per-actor main spr-code EGA colour | $10 (romcall.h VM_ACTOR_SPRSRC)
vm_actor_class: .res 16         ; per-actor class state (romcall.h VM_ACTOR_CLASS)
vm_npc_box:     .res 2          ; NPC slots' stored walkbox (romcall.h NPC_BOX)
vm_npc_box_key: .res 14         ; its key: actor[2] room[2] walked[2] xy[8]
vm_roomchg_serial: .res 1       ; CHORE_SERIAL when the room change was requested (romcall.h VM_ROOMCHG_SERIAL)
vm_camera_moving: .res 1        ; follow-camera latch, ScummVM camera._movingToActor (romcall.h VM_CAMERA_MOVING)
vm_camera_engage: .res 1        ; OP_FOLLOWCAM -> cam_gate.s: run setCameraFollows' trigger/snap check (VM_CAMERA_ENGAGE)
vm_camera_busy:   .res 1        ; camera not at its destination; WAIT_CAMERA waits on it (VM_CAMERA_BUSY)
.if GAME_EGO_SILHOUETTE
; Ego silhouette (game.json "ego_silhouette", romcall.h VM_EGO_SIL): mask of
; the listed costume colours a Palette op has mapped to vm_ego_sil+2 (lo,
; hi), that colour (EGA), and the result game/sprite_rom.s reads: $80 | C64
; colour while every listed colour maps to it, else 0.  Cleared at boot.
vm_ego_sil:       .res 4
.endif
.if GAME_XNPC
vm_xn_actor:      .res 2        ; painted extra NPCs' actors, 0 = none (game/npc_extra.s); cleared by _apos_init
.assert vm_xn_actor = VM_XN_ACTOR, lderror, "VMSTATE layout: VM_XN_ACTOR (gen_game_limits.py)"
vm_xn_walk:       .res 2        ; 1 = painter 2/3's actor walks on walker 2/3 (npc_extra.s); Bank 17's WaitForActor reads it
vm_xn_ws:         .res 52       ; walkers 2 and 3: scalar backing, 26 B each (gfx/walkbox_asm.s); path at VM_XN_WSPATH ($CC00)
.assert vm_xn_walk = VM_XN_WALK, lderror, "VMSTATE layout: VM_XN_WALK (gen_game_limits.py)"
.assert vm_xn_ws = VM_XN_WS, lderror, "VMSTATE layout: VM_XN_WS (gen_game_limits.py)"
.endif
; SCUMM globals that do not fit the Var[] table (global_map.json; 0 for most
; games).  Bank 17 reads them through OP_LDA_INDEXED, so they stay below $8000.
vm_var_ram:       .res GAME_VAR_RAM_MAIN_BYTES
.if GAME_STRING_STORE
; String store (vm_fetch.s, patches.json string_slots.store): 112 B, not
; saved.  Its own buffer since 2026-11-20 (it shared str29_buf with saved
; globals before).
vm_str_store:     .res 112
.endif

.if GAME_EGO_DYNAMIC
; The actor the ego object represents (game/ego_bound.inc).  Boot and load
; seed it; the hand-over (game/ego_bind.s) is the only other writer.
vm_ego_bound:     .res 1
.assert vm_ego_bound = VM_EGO_BOUND, lderror, "VMSTATE layout: VM_EGO_BOUND (gen_game_limits.py)"
; The per-actor state a parked kid lives in, indexed by actor id.  The whole
; block from vm_ego_bound to EGO_SAVE_END is one save region (saveload.s).
                  .res 16       ; EGO_POS_XLO   (game/actor_pos.s)
                  .res 16       ; EGO_POS_Y     $FF = never placed
                  .res 2        ; EGO_POS_XHI   x bit 8, one bit per actor
                  .res 16       ; EGO_FACE      SCUMM64 facing
                  .res 16       ; EGO_ST_COST   save stage of ACTOR_COSTUME
                  .res 32       ; EGO_ST_ELEV   save stage of ACTOR_ELEV_LO/HI
                  .res 1        ; EGO_BIND_REQ  (not saved)
.assert * = EGO_BIND_REQ + 1, lderror, "VMSTATE layout: ego block (ego_bound.inc)"
.endif

.if GAME_SENTENCE_STACK
; doSentence's stack under the mailbox (vm_slot_helpers.s, verb_dispatch.s).
vm_sent_stack:    .res 1 + SENT_STACK_MAX * 5
.assert vm_sent_stack = SENT_STACK_N, lderror, "VMSTATE layout: SENT_STACK_N (gen_game_limits.py)"
.endif

.assert vm_slots_hi   = $4060, lderror, "VMSTATE moved: update every hand-coded copy (see header)"
.assert vm_locals_hi  = $407C, lderror, "VMSTATE layout: LOCAL_HI_BASE"
.assert vm_rom_off_hi = $409C, lderror, "VMSTATE layout: slot 4-7 rom_off"
.assert vm_msg_off_hi = $40A4, lderror, "VMSTATE layout: slot 4-7 msg_off"
.assert vm_eval_stack = $40AC, lderror, "VMSTATE layout: EVAL_STACK_BASE"
.assert >vm_eval_stack = >(vm_eval_stack + 15), lderror, "eval stack must not cross a page (vm_cmpops.s)"
.assert vm_eval_save  = $40BC, lderror, "VMSTATE layout: EVAL_SAVE_BASE"
.assert vm_gate_bits  = $413C, lderror, "VMSTATE layout: GATE_BITS"
.assert vm_actor_sprsrc = $413D, lderror, "VMSTATE layout: VM_ACTOR_SPRSRC"
.assert vm_actor_class = $414D, lderror, "VMSTATE layout: VM_ACTOR_CLASS (saveload.s region)"
.assert vm_npc_box    = $415D, lderror, "VMSTATE layout: NPC_BOX (gfx/walkbox_asm.s)"
.assert vm_npc_box_key = $415F, lderror, "VMSTATE layout: NPC_BOX key (gfx/walkbox_asm.s)"
.assert vm_roomchg_serial = $416D, lderror, "VMSTATE layout: VM_ROOMCHG_SERIAL (game_change_room.s)"
.assert vm_camera_moving = $416E, lderror, "VMSTATE layout: VM_CAMERA_MOVING (cam_gate.s, conv_vmops.c, game_change_room.s)"
.assert vm_camera_engage = $416F, lderror, "VMSTATE layout: VM_CAMERA_ENGAGE (cam_gate.s, conv_vmops.c)"
.assert vm_camera_busy = $4170, lderror, "VMSTATE layout: VM_CAMERA_BUSY (vm_tick_phase1.s WAIT_CAMERA, cam_gate.s)"
.if GAME_EGO_SILHOUETTE
.assert vm_ego_sil = $4171, lderror, "VMSTATE layout: VM_EGO_SIL (vm_fetch.s, sprite_rom.s)"
.endif
.if GAME_STRING_STORE
.assert vm_str_store = GAME_STR_STORE_ADDR, lderror, "VMSTATE layout: GAME_STR_STORE_ADDR (gen_game_limits.py)"
.endif
.if GAME_VAR_RAM_MAIN_BYTES
.assert vm_var_ram = GAME_VAR_RAM_MAIN_ADDR, lderror, "VMSTATE grew: move patches.json global_map ram_regions, rerun gen_global_map"
.endif
