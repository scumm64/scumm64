; Bank 4 ROM dispatcher (mask + room-bundle functions) - pure assembly
; Live handlers are tail-jumped (jmp works fine from ROM; bmptext_dispatch
; does the same).

.export _rom_actor_dispatch

; The BmpActor subsystem (ACTOR_FUNC_0..10), MASK_FUNC_LOAD (12) and the
; fine-scroll stubs (17-19) were removed — none had a caller
; (their MAIN wrappers were dead-stripped).  IDs are unchanged
; so romcall_asm.s's wrappers stay valid; an unknown ID is a no-op rts.

.import _mask_init_impl
.import _mask_sprite_impl
.import _mask_load_data_impl
.import _bundle_load_impl
.include "game_limits.inc"      ; GAME_UI_FONT
.if GAME_UI_FONT
.import _proptext_impl          ; gfx/proptext.s
.import _proptalk_impl
.endif

; Function IDs (must match romcall.h)
PROPTEXT_FUNC        = 1        ; proportional panel text (reuses a freed id)
PROPTALK_FUNC        = 2        ; one talk-text line in the same font
MASK_FUNC_INIT       = 11
MASK_FUNC_SPRITE     = 13
MASK_FUNC_LOAD_DATA  = 14
BUNDLE_FUNC_LOAD     = 16

; ROM params location (must match romcall.h)
ROM_PARAM_D = $CF07

.segment "JUMPTAB"

_rom_actor_dispatch:
        ; Read function ID
        lda ROM_PARAM_D

        ; ---- SID music-IRQ window ----------------------------
        ; The $0200 trampoline enters every ROM call with I=1.  A call longer
        ; than a frame therefore stalls the music, and this bank has the worst
        ; ones in ordinary play: mask_sprite (11 ms, x3 per pass) and
        ; mask_load_data (42 ms, after every dialogue line) — measured in the
        ; lookout dialogue as 6 dropped music frames per line and >50% of
        ; frames delivered >5 ms late.
        ; The actor + mask functions (IDs 0-14) are safe to interrupt:
        ;   * the trampoline stamped EF_BANK_SHADOW/EF_MODE_SHADOW = (4,$07),
        ;     so the IRQ epilogue restores this mapping (efshadow.inc rule 2);
        ;   * this module's only $DE00/$DE02 writer is the mask loader stub,
        ;     which is shadow-first (rule 1);
        ;   * the LOWCODE sprite helpers they call bracket their own flips
        ;     with php/sei..plp (naked-CLI audit);
        ;   * the IRQ owns ZP $1C-$1F and touches nothing else of ours.
;   PROPTEXT_FUNC (1) / PROPTALK_FUNC (2) qualify too: pure RAM writers,
;   ZP $A5-$A8 only.
        ; BUNDLE_FUNC_LOAD and the SCROLL_FUNC_* (15+) keep the trampoline's
        ; SEI: the bundle copier flips banks rule-3 style and scroll init /
        ; apply are VIC-timed.  ef_romcall_exit CLIs on the way out anyway,
        ; so nothing re-asserts SEI here.
        cmp #BUNDLE_FUNC_LOAD
        bcs @no_window
        cli
@no_window:

.if GAME_UI_FONT
        cmp #PROPTEXT_FUNC
        bne @not_prop
        jmp _proptext_impl
@not_prop:
        cmp #PROPTALK_FUNC
        bne @not_talk
        jmp _proptalk_impl
@not_talk:
.endif
        cmp #MASK_FUNC_SPRITE           ; hottest first (x3 per pass)
        bne @not_sprite
        jmp _mask_sprite_impl
@not_sprite:
        cmp #MASK_FUNC_LOAD_DATA
        bne @not_load_data
        jmp _mask_load_data_impl
@not_load_data:
        cmp #BUNDLE_FUNC_LOAD
        bne @not_bundle
        jmp _bundle_load_impl
@not_bundle:
        cmp #MASK_FUNC_INIT
        bne @done
        jmp _mask_init_impl
@done:
        rts
