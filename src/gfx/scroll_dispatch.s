; Scroll ROM Dispatcher - Bank 8
; Pure assembly dispatcher for scroll and walkbox functions
; Handlers are tail-jumped (jmp works fine from ROM).
;
; IDs 0-2, 4, 7, 8 (coarse left/right, load column, init, is_walkable,
; find_path) have no external caller and were dropped from the chain;
; coarse left/right and find_path are still reached by
; internal jsr from scroll_update / walk_start.  An unknown ID is a no-op.

.export _scroll_rom_dispatch

; Import scroll implementations
.import _scroll_update_impl
.import _scroll_load_wide_col_impl
.include "game_limits.inc"
.if GAME_LIGHTS
.import _scroll_light_col_impl
.endif
.import _scroll_install_helper
.import _scroll_load_col_index_impl

; Import walkbox implementations
.import _walk_init_impl
.import _walk_find_box_impl
.import _walk_find_ego_box_impl
.import walk_stamp_ego_box
.import _walk_npc_box_impl
.import _walk_snap_impl
.import _walk_snap_aabb_impl
.import _walk_adjust_pos_impl
.import _walk_start_impl
.import _walk_update_impl
; Phase 5 of NPC walkbox plan: per-actor walkSpeed apply (actor_speed.s).
; cache_set lives in vm/vm_rom.c — see comment near
; _rom_actor_speed_apply_slot1 in rom/romcall_asm.s.
.import _actor_speed_apply_for_slot1
.import _actor_speed_apply_for_slot2
; _actor_find_npc_obj_impl removed — actor→obj mapping now in bundle
; Cursor sprite copier (data + impl relocated from MAIN RODATA — scroll_cursor.s)
.import _scroll_copy_cursor_impl

; Function IDs (must match romcall.h)
SCROLL_FUNC_UPDATE   = 3
SCROLL_FUNC_INIT     = 4
; Walkbox functions start at 5
WALK_FUNC_INIT       = 5
WALK_FUNC_FIND_BOX   = 6
WALK_FUNC_IS_WALKABLE = 7
WALK_FUNC_FIND_PATH  = 8
WALK_FUNC_SNAP       = 9
WALK_FUNC_START      = 10
WALK_FUNC_UPDATE     = 11
; Additional scroll functions
SCROLL_FUNC_LOAD_WIDE = 12
SCROLL_FUNC_INSTALL_HELPER = 13
; 14 retired: the wide-mask loader is Bank 18's ROOMLOAD_FUNC_MASK_WIDE (gfx/mask_wide_rom.s)
SCROLL_FUNC_LOAD_COL_INDEX = 15  ; Load column index from ROMH
SCROLL_FUNC_LIGHT_COL = 14       ; lights: a column's screen+colour only (slot 14 reused)
; FUNC_ACTOR_FIND_NPC_OBJ (16) removed — actor→obj mapping now in bundle
WALK_FUNC_FIND_EGO_BOX = 16   ; ego getActorWalkBox: stored box first
; Phase 5: per-actor walkSpeed apply (cache_set is in VM bank — see above)
WALK_FUNC_SPEED_APPLY1 = 17
WALK_FUNC_SPEED_APPLY2 = 18
SCROLL_FUNC_COPY_CURSOR = 19   ; copy cursor/snail sprite to SPRITE_BASE
WALK_FUNC_SNAP_AABB = 20       ; AABB-clamp snap (rom_walk_snap, ex-MAIN C)
WALK_FUNC_ADJUST_POS = 21      ; adjustXYToBeInBox + setBox (rom_walk_adjust_pos)
WALK_FUNC_NPC_BOX    = 22      ; NPC slots' stored walkbox (game/npc_box.s)

; ROM params location
ROM_PARAM_D = $CF07

.segment "JUMPTAB"

_scroll_rom_dispatch:
        ; Read function ID
        lda ROM_PARAM_D

        ; ---- SID music-IRQ window (rationale in rom_dispatch.s)
        ; A `cli` sits in front of the long, RAM-only walkbox functions
        ; (find_box 7.5 ms, ~9 calls/s in a dialogue; find_path, snap,
        ; start, adjust_pos 20-25 ms) — no $DE00/$DE02 writer in
        ; walkbox_asm.s / actor_speed.s — and in front of LOAD_WIDE_MASK
        ; (60 ms in the intro), whose mask helper is shadow-first.  One byte
        ; per site: a range test cost more bank 8 ROML.
        ; Coarse scroll, column loads, helper install, column index, cursor
        ; copy keep the trampoline's SEI: the column helper flips banks
        ; rule-3 style (8K mode) and the shifts are raster-timed.

        cmp #SCROLL_FUNC_UPDATE
        bne @n0
        jmp _scroll_update_impl
@n0:
        cmp #WALK_FUNC_INIT
        bne @n1
        jmp _walk_init_impl
@n1:
        cmp #WALK_FUNC_FIND_BOX
        bne @n2
        cli                     ; IRQ window (see top)
        jmp _walk_find_box_impl
@n2:
        cmp #WALK_FUNC_FIND_EGO_BOX
        bne @n2b
        cli                     ; IRQ window (see top)
        jmp _walk_find_ego_box_impl
@n2b:
        cmp #WALK_FUNC_SNAP
        bne @n3
        cli                     ; IRQ window (see top)
        jmp _walk_snap_impl
@n3:
        cmp #WALK_FUNC_START
        bne @n4
        cli                     ; IRQ window (see top)
        jmp _walk_start_impl
@n4:
        cmp #WALK_FUNC_UPDATE
        bne @n5
        jsr _walk_update_impl
        jmp walk_stamp_ego_box   ; slot 0: remember where the walker put the ego
@n5:
        cmp #SCROLL_FUNC_LOAD_WIDE
        bne @n6
        jmp _scroll_load_wide_col_impl
@n6:
        cmp #SCROLL_FUNC_INSTALL_HELPER
        bne @n7
        jmp _scroll_install_helper
@n7:
.if GAME_LIGHTS
        cmp #SCROLL_FUNC_LIGHT_COL
        bne @n8
        jmp _scroll_light_col_impl
.endif
@n8:
        cmp #SCROLL_FUNC_LOAD_COL_INDEX
        bne @n9
        jmp _scroll_load_col_index_impl
@n9:
        cmp #WALK_FUNC_SPEED_APPLY1
        bne @n10
        jmp _actor_speed_apply_for_slot1
@n10:
        cmp #WALK_FUNC_SPEED_APPLY2
        bne @n11
        jmp _actor_speed_apply_for_slot2
@n11:
        cmp #SCROLL_FUNC_COPY_CURSOR
        bne @n12
        jmp _scroll_copy_cursor_impl
@n12:
        cmp #WALK_FUNC_SNAP_AABB
        bne @n13
        jmp _walk_snap_aabb_impl
@n13:
        cmp #WALK_FUNC_ADJUST_POS
        bne @n14
        cli                     ; IRQ window (see top)
        jmp _walk_adjust_pos_impl
@n14:
        cmp #WALK_FUNC_NPC_BOX
        bne @n15
        cli                     ; IRQ window (see top)
        jmp _walk_npc_box_impl
@n15:
        rts
