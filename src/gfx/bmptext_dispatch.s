; SCUMM64 Bitmap Text ROM Module Dispatcher
; Uses JSR (not JMP) per cc65 gotchas doc
;
; Bank 18 ROML hosts both bmptext (font/text) and the room-load module
; (load_view body + verb_table save/restore).
; A single dispatcher at $8000 fans out to both: function IDs < ROOMLOAD_FIRST
; (0x40) take the bmptext path (which redirects sp to $C100 for legacy
; reasons), function IDs >= ROOMLOAD_FIRST take a direct path with no
; redirect. The redirect must NOT apply to room-load functions because
; the verb_table backup buffer lives at $C100-$C1D8.

.export _bmptext_rom_dispatch

.import _bmptext_string_impl
.import _bmptext_segment_impl
.import _bmptext_subst_impl

.import _zx0_decompress_raw
.import _roomload_load_view_impl
.import _roomload_load_bundle_impl
.import _mask_wide_load_impl        ; gfx/mask_wide_rom.s (wide-room z-mask window)

.import cl24_inject
.import _conv_draw_arrow_impl
.import _conv_fetch_global_impl
.import _conv_draw_object_impl
.import _conv_set_untouch_impl
.import _conv_set_state_impl
.import _conv_pickup_state_impl
.import _conv_vm_followcam_impl
.import _conv_vm_ldroom_impl
.import _conv_vm_verbops_impl
.import _conv_vm_sound_cmd_impl
.import _conv_vm_sound_query_impl
.include "game_limits.inc"      ; GS_SOUND_RESULT_ADDR
.if GS_SOUND_RESULT_ADDR
.import _conv_vm_sound_kludge_impl
.endif
.import _conv_recolor_option_impl
.import _conv_persist_get_impl
.import _objbits_exit_impl, _objbits_seed_impl   ; rom/objbits_rom.s (object-state bitset)
.import _conv_persist_inject_impl
.import _conv_vm_local_indexed_impl
.import _conv_actor_class_impl
.import _conv_actor_scale_impl

; Function IDs (must match romcall.h)
BMPTEXT_FUNC_CHAR     = 0
BMPTEXT_FUNC_STRING   = 1
BMPTEXT_FUNC_CENTERED = 2   ; retired: the dispatcher has no case for it
BMPTEXT_FUNC_SEGMENT  = 3
BMPTEXT_FUNC_SUBST    = 4

ROOMLOAD_FIRST        = $40
ROOMLOAD_FUNC_PING      = $40
ROOMLOAD_FUNC_LOAD_VIEW = $41
ROOMLOAD_FUNC_LOAD_BUNDLE = $42
ROOMLOAD_FUNC_ZX0_RAW   = $43   ; zx0_decompress_raw (zx0_src/dst preset in ZP)
ROOMLOAD_FUNC_MASK_WIDE = $44   ; wide-room z-mask window (gfx/mask_wide_rom.s)

CONV_FIRST            = $50
CONV_FUNC_PING        = $50
CONV_FUNC_DRAW_ARROW  = $51
CONV_FUNC_FETCH_GLOBAL = $52
CONV_FUNC_DRAW_OBJECT  = $53
CONV_FUNC_SET_UNTOUCH  = $54
CONV_FUNC_VM_FOLLOWCAM = $55
CONV_FUNC_VM_LDROOM    = $56
CONV_FUNC_VM_VERBOPS   = $57
CONV_FUNC_RECOLOR_OPTION = $58
CONV_FUNC_SET_STATE   = $59
CONV_FUNC_VM_SOUND_CMD   = $5A
CONV_FUNC_VM_SOUND_QUERY = $5B
CONV_FUNC_VM_SOUND_KLUDGE = $62
CONV_FUNC_PERSIST_GET    = $5C
CONV_FUNC_PERSIST_INJECT = $5D
CONV_FUNC_PICKUP_STATE   = $5E
CONV_FUNC_VM_LOCAL_IDX   = $5F   ; OP_LDL/STL_INDEXED (vm/conv_local_indexed.s, ROMH)
CONV_FUNC_ACTOR_CLASS    = $60   ; OP_ACTOR_CLASS (vm/conv_actor_class.s); Y + C pass through
CONV_FUNC_ACTOR_SCALE    = $61   ; actorOps Scale -> per-actor size tier (vm/conv_actor_scale.s)
CONV_FUNC_OBJBITS_EXIT   = $62   ; object-state bitset: EXT2 -> bits (rom/objbits_rom.s)
CONV_FUNC_OBJBITS_SEED   = $63   ; object-state bitset: bits -> EXT2 for room PARAM_A

; ROM parameter addresses
ROM_PARAM_D = $CF07    ; Function ID

.segment "JUMPTAB"

; Entry point at $8000 - dispatcher reads function ID and calls appropriate
; impl. cc65 software stack (sp at ZP $02/$03) is at $1Axx (post-2026-05-18
; shrink to 256 B; was at $19xx 512 B from 2026-05-06 until str29_buf
; claimed the lower half).  Either way it's RAM in all cart modes.  The
; $C100 redirect below is therefore vestigial for bmptext, but the bmptext
; segment impl was written against the redirect (gotcha #15 era) so we
; keep it for that path.  Room-load impls have no such redirect — they're
; free to use the real cc65 stack at $1Axx.
_bmptext_rom_dispatch:
        lda ROM_PARAM_D
        cmp #ROOMLOAD_FIRST
        bcs @roomload_dispatch  ; ID >= $40 → no SP redirect

        ; ----- bmptext path with sp→$C100 redirect -----
        ; Spill sp_lo/sp_hi onto the 6502 stack (ROM has no .bss).
        lda $02
        pha
        lda $03
        pha
        lda #$00
        sta $02
        lda #$C1
        sta $03

        ; SID music-IRQ window (rationale in rom/rom_dispatch.s):
        ; the text functions draw straight into the bitmap / screen / colour
        ; RAM from the font in this bank — no $DE00/$DE02 writer, no VIC
        ; timing — and a segment draw is 13-25 ms.  The trampoline stamped
        ; the shadows = (18,$07), so the IRQ epilogue restores them.
        cli

        lda ROM_PARAM_D
        cmp #BMPTEXT_FUNC_STRING
        bne @not_string
        jsr _bmptext_string_impl
        jmp @restore_sp
@not_string:

        cmp #BMPTEXT_FUNC_SEGMENT
        bne @not_segment
        jsr _bmptext_segment_impl
        jmp @restore_sp
@not_segment:

        cmp #BMPTEXT_FUNC_SUBST
        bne @not_subst
        jsr _bmptext_subst_impl
        jmp @restore_sp
@not_subst:
        ; Note: CENTERED is now handled entirely in RAM wrapper
@restore_sp:
        pla
        sta $03
        pla
        sta $02
        rts

        ; ----- room-load / conv path: no sp redirect -----
@roomload_dispatch:
        cmp #CONV_FIRST
        bcs @conv_dispatch      ; ID >= $50 → conversation module
        cmp #ROOMLOAD_FUNC_LOAD_VIEW
        bne @rl_not_loadview
        jsr _roomload_load_view_impl
        rts
@rl_not_loadview:
        cmp #ROOMLOAD_FUNC_LOAD_BUNDLE
        bne @rl_not_loadbundle
        jsr _roomload_load_bundle_impl
        rts
@rl_not_loadbundle:
        cmp #ROOMLOAD_FUNC_ZX0_RAW
        bne @rl_not_zx0
        ; zx0_src ($51/52) and zx0_dst ($53/54) preset by the MAIN trampoline.
        ; IRQ window: a pure RAM->RAM decode in this bank (ZP $50-$57), 102 ms
        ; for an in-place mask decode — the single longest stall in a
        ; dialogue (see rom/rom_dispatch.s).
        cli
        jsr _zx0_decompress_raw
        rts
@rl_not_zx0:
        cmp #ROOMLOAD_FUNC_MASK_WIDE
        bne @rl_unknown
        ; IRQ window: the wide-mask loader maps the mask bank from a RAM
        ; helper that writes the EF shadows first (efshadow.inc rule 1);
        ; a full window rebuild is ~30k cycles, a scroll step ~4k.
        cli
        jmp _mask_wide_load_impl
@rl_unknown:
        rts

        ; ----- conversation module: no sp redirect -----
@conv_dispatch:
        cmp #CONV_FUNC_DRAW_ARROW
        bne @cv_not_arrow
        jsr _conv_draw_arrow_impl
        rts
@cv_not_arrow:
        cmp #CONV_FUNC_FETCH_GLOBAL
        bne @cv_not_fetch
        jsr _conv_fetch_global_impl
        rts
@cv_not_fetch:
        cmp #CONV_FUNC_DRAW_OBJECT
        bne @cv_not_drawobj
        jsr _conv_draw_object_impl
        rts
@cv_not_drawobj:
        cmp #CONV_FUNC_SET_UNTOUCH
        bne @cv_not_untouch
        jsr _conv_set_untouch_impl
        rts
@cv_not_untouch:
        cmp #CONV_FUNC_VM_FOLLOWCAM
        bne @cv_not_followcam
        jsr _conv_vm_followcam_impl
        rts
@cv_not_followcam:
        cmp #CONV_FUNC_VM_LDROOM
        bne @cv_not_ldroom
        jsr _conv_vm_ldroom_impl
        rts
@cv_not_ldroom:
        cmp #CONV_FUNC_VM_VERBOPS
        bne @cv_not_verbops
        jsr _conv_vm_verbops_impl
        rts
@cv_not_verbops:
        cmp #CONV_FUNC_RECOLOR_OPTION
        bne @cv_not_recolor
        jsr _conv_recolor_option_impl
        rts
@cv_not_recolor:
        cmp #CONV_FUNC_SET_STATE
        bne @cv_not_setstate
        jsr _conv_set_state_impl
        rts
@cv_not_setstate:
        cmp #CONV_FUNC_PICKUP_STATE
        bne @cv_not_pickupstate
        jsr _conv_pickup_state_impl
        rts
@cv_not_pickupstate:
        cmp #CONV_FUNC_VM_SOUND_CMD
        bne @cv_not_sndcmd
        jsr _conv_vm_sound_cmd_impl
        rts
@cv_not_sndcmd:
        cmp #CONV_FUNC_VM_SOUND_QUERY
        bne @cv_not_sndquery
        jsr _conv_vm_sound_query_impl
        rts
@cv_not_sndquery:
.if GS_SOUND_RESULT_ADDR
        cmp #CONV_FUNC_VM_SOUND_KLUDGE
        bne @cv_not_sndkludge
        jmp _conv_vm_sound_kludge_impl
@cv_not_sndkludge:
.endif
        cmp #CONV_FUNC_PERSIST_GET
        bne @cv_not_pget
        jsr _conv_persist_get_impl
        rts
@cv_not_pget:
        cmp #CONV_FUNC_PERSIST_INJECT
        bne @cv_not_pinject
        jsr _conv_persist_inject_impl
        jmp cl24_inject         ; then the global class-24 store (conv_class24.s)
@cv_not_pinject:
        cmp #CONV_FUNC_OBJBITS_EXIT     ; SEI held (conv path): objbits_io flips $01
        bne @cv_not_obx
        jmp _objbits_exit_impl
@cv_not_obx:
        cmp #CONV_FUNC_OBJBITS_SEED
        bne @cv_not_obs
        jmp _objbits_seed_impl
@cv_not_obs:
        cmp #CONV_FUNC_VM_LOCAL_IDX
        bne @cv_not_lidx
        jmp _conv_vm_local_indexed_impl
@cv_not_lidx:
        cmp #CONV_FUNC_ACTOR_CLASS
        bne @cv_not_aclass
        jmp _conv_actor_class_impl      ; its C is the stub's return value
@cv_not_aclass:
        cmp #CONV_FUNC_ACTOR_SCALE
        bne @cv_unknown
        jmp _conv_actor_scale_impl
@cv_unknown:
        rts
