; =============================================================================
; romcall_asm.s — Assembly ROM call wrappers
;
; Replaces the C functions in romcall.c that suffered from cc65 -O regbank
; clobber (gotcha #4).  Every function here is pure 6502 — no regbank, no
; cc65 runtime calls, no corruption.
;
; Layers:
;   1  Core infrastructure   (do_rom_call, install_trampoline, install_refill)
;   2  Simple wrappers       (rom_actor_*, rom_mask_*, rom_scroll_*, etc.)
;   3  Medium-complexity      (bmptext_*, rom_walk_start/update, rom_vm_tick)
;   4  Name-copy infra        (install_name_helper, name_copy)
; =============================================================================

; CLASS_ROWS_COMPACT / CLASS_POOL_BASE / CLASS_POOL_ROWS — class_table.bin
; geometry, generated from tools/build/build_class_table.py so no id-space constant
; is hardcoded here (see eval_classofis).
.include "game_limits.inc"

; ---------------------------------------------------------------------------
; Exports (C-callable, _ prefix)
; ---------------------------------------------------------------------------

; Layer 1
.export _rom_reinstall_refill

; Layer 2 — simple wrappers
; (Dead-stripped: rom_actor_* wrappers, rom_scroll_init/
; set_fine/apply_fine/load_column/set_wide_base_bank, rom_walk_is_walkable/
; find_path, rom_vm_step/stop_script/start_global_script, rom_bmptext_char/
; centered — no callers anywhere; the blob-side implementations remain.)
.export _rom_mask_init, _rom_mask_sprite, _rom_mask_load_data
.export _rom_bundle_load
.export _rom_scroll_update
.export _rom_scroll_load_wide_col
.export _rom_scroll_install_helper, _rom_scroll_load_col_index
.export _rom_mask_load_wide
.export _rom_scroll_copy_cursor
.export _rom_walk_init, _rom_walk_find_box, _rom_walk_find_ego_box
.export _rom_vm_init, _rom_vm_start_script
.export _rom_vm_start_global_script_nested
.export _rom_vm_start_local_script_nested

; Layer 3
.export _rom_vm_tick
.export _rom_bmptext_string
.export _rom_bmptext_segment
.export _rom_walk_start, _rom_walk_update, _rom_walk_snap, _rom_walk_adjust_pos

; Room-load module (Bank 18 ROML, shared with bmptext)
.export _rom_zx0_decode_raw
.export _rom_load_view
.export _rom_load_room_bundle

; Conversation/dialogue module (Bank 18 ROML)
.export _rom_conv_draw_arrow
.export _rom_conv_fetch_global
.export _rom_conv_recolor_option

; Layer 4
.export _rom_ensure_name_helper, _name_copy
.export _rom_get_room_message
.export _eval_classofis

; ---------------------------------------------------------------------------
; Imports
; ---------------------------------------------------------------------------
.import popax, popa
.import _mask_bank_param            ; from game.c
.import _current_room              ; game.c (HIRAM DATA; MAIN reads it for rom_objbits_seed)

; ---------------------------------------------------------------------------
; Constants
; ---------------------------------------------------------------------------

; ROM param block at $CF00
PARAM_X_LO  = $CF00
PARAM_X_HI  = $CF01
PARAM_Y_LO  = $CF02
PARAM_Y_HI  = $CF03
PARAM_A     = $CF04
PARAM_B     = $CF05
PARAM_C     = $CF06
PARAM_SLOT  = $CF06                 ; alias of PARAM_C: slot byte for rom_walk_*
FUNC_ID     = $CF07                 ; overwritten by do_rom_call
RESULT      = $CF08
RESULT2     = $CF09
PARAM_E     = $CF0A

; Bitmap/screen offset outputs from bmptext_compute_offsets
BMP_LO      = $CF02
BMP_HI      = $CF03
SCR_LO      = $CF0B
SCR_HI      = $CF0E

; EasyFlash
EASYFLASH_BANK    = $DE00
EASYFLASH_CONTROL = $DE02
.include "efshadow.inc"     ; EF_BANK_SHADOW/EF_MODE_SHADOW ($DF00/$DF01)

; Trampoline
TRAMPOLINE_ADDR = $0200
TRAMPOLINE_BANK = $FB               ; ZP location for bank number

; Refill.  REFILL_ROUTINE sits at $031C (inside the KERNAL indirect-vector page);
; rom_copier clobbers it on room load and install_refill re-stamps it every tick.
; NOTE: the SOURCE template (refill_data) — and every other copied-and-executed
; template in this file — lives in LOWCODE, NOT RODATA.  See the comment above
; the templates section for the BASIC-ROM banking trap that was the real foyer
; "Open door" crash.
REFILL_ROUTINE  = $031C
REFILL_FROM_RAM = $0380

; Bank-17→18 cart-on trampoline ($1D00-$1D0D, 14 B).  Installed at boot by
; install_trampoline.
; Lets vm_rom (Bank 17) call the Bank-18 dispatcher mid-tick WITHOUT
; killing the cart — the $0200 trampoline kills the cart on exit, which would
; leave a Bank-17 caller executing RAM garbage at its ROM PC (see the comment
; by _rom_actor_speed_apply_slot1).  Caller sets FUNC_ID ($CF07) then `jsr $1D00`.
; Inherits the $0200 environment (IRQs off, $01=$37, cart-on 16K), so the stub
; only flips $DE00 and never touches SEI/CLI/$01.
;
; $1D00-$1D0F must stay outside the cc65 stack span ($19C8-$1AFF, sp grows
; down from $1B00) and above the rom_copier view sweep (ends $1C3F): a deep C
; chain that overwrote the stub sent Bank-17 callers into operand soup (the
; $80BB CPU-JAM family).  roomload_rom.c re-installs it after its snapshot
; replay.
VM_BANK18_CALL_ADDR = $1D00
; Canary ($1D0E/$1D0F = $5A): fixed padding, part of roomload_rom.c's
; 16-byte stub template.
STACK_CANARY_ADDR = $1D0E

; Bank assignments
BANK_ACTOR   = 4
BANK_SCROLL  = 8
BANK_VM      = 17
BANK_BMPTEXT = 18

; Actor function IDs (Bank 4)
ACTOR_FUNC_INIT     = 0
ACTOR_FUNC_CREATE   = 1
ACTOR_FUNC_MOVE     = 3
ACTOR_FUNC_ANIMATE  = 5
ACTOR_FUNC_UPDATE   = 6
ACTOR_FUNC_FRAME    = 9

; Mask function IDs (Bank 4)
MASK_FUNC_INIT      = 11
MASK_FUNC_SPRITE    = 13
MASK_FUNC_LOAD_DATA = 14

; Bundle function IDs (Bank 4)
BUNDLE_FUNC_LOAD    = 16

; Scroll function IDs — basic (Bank 4)
SCROLL_FUNC_INIT      = 17
SCROLL_FUNC_SET_FINE   = 18
SCROLL_FUNC_APPLY      = 19

; Scroll function IDs — coarse (Bank 8)
SCROLL8_FUNC_LOAD_COL       = 2
SCROLL8_FUNC_UPDATE         = 3
SCROLL8_FUNC_LOAD_WIDE      = 12
SCROLL8_FUNC_INSTALL_HELPER = 13
SCROLL8_FUNC_LIGHT_COL      = 14   ; lights only (game.json "lights")
SCROLL8_FUNC_LOAD_COL_INDEX = 15
SCROLL8_FUNC_COPY_CURSOR    = 19

; Walk function IDs (Bank 8)
WALK_FUNC_INIT       = 5
WALK_FUNC_FIND_BOX   = 6
WALK_FUNC_FIND_EGO_BOX = 16      ; romcall.h
WALK_FUNC_IS_WALKABLE = 7
WALK_FUNC_FIND_PATH  = 8
WALK_FUNC_START      = 10
WALK_FUNC_UPDATE     = 11
WALK_FUNC_SNAP_AABB  = 20      ; AABB-clamp snap (ex-MAIN C rom_walk_snap)
WALK_FUNC_ADJUST_POS = 21      ; adjustXYToBeInBox + setBox

; VM function IDs (Bank 17)
VM_FUNC_INIT          = 0
VM_FUNC_STEP          = 1
VM_FUNC_TICK          = 2
VM_FUNC_START         = 3
VM_FUNC_STOP          = 4
VM_FUNC_START_GLOBAL  = 5
VM_FUNC_START_GLOBAL_NESTED = 6
VM_FUNC_CROSS_ROOM_VERB = 7
VM_FUNC_START_LOCAL_NESTED = 8

; Phase 5 of NPC walkbox plan: per-actor walkSpeed cache apply functions
; (in walk ROM bank 8). Function IDs must match scroll_dispatch.s
; WALK_FUNC_SPEED_APPLY{1,2}. (cache_set lives in VM bank 17 — see comment
; near _rom_actor_speed_apply_slot1 below.)
WALK_FUNC_SPEED_APPLY1 = 17
WALK_FUNC_SPEED_APPLY2 = 18

; Bmptext function IDs (Bank 18)
BMPTEXT_FUNC_CHAR    = 0
BMPTEXT_FUNC_STRING  = 1
PROPTEXT_FUNC        = 1        ; Bank 4 (rom/rom_dispatch.s), GAME_UI_FONT
PROPTALK_FUNC        = 2        ; Bank 4: a talk line in the UI font
BMPTEXT_FUNC_SEGMENT = 3
BMPTEXT_FUNC_SUBST   = 4

; Room-load function IDs (Bank 18, shared dispatcher — IDs >= $40)
ROOMLOAD_FUNC_PING      = $40
ROOMLOAD_FUNC_LOAD_VIEW = $41
ROOMLOAD_FUNC_ZX0_RAW   = $43
ROOMLOAD_FUNC_LOAD_BUNDLE = $42
ROOMLOAD_FUNC_MASK_WIDE = $44   ; wide-room z-mask window (gfx/mask_wide_rom.s)

; Conversation/dialogue function IDs (Bank 18, shared dispatcher — IDs >= $50)
CONV_FUNC_PING          = $50
CONV_FUNC_DRAW_ARROW    = $51
CONV_FUNC_FETCH_GLOBAL  = $52
CONV_FUNC_RECOLOR_OPTION = $58
CONV_FUNC_PERSIST_INJECT = $5D

; Bmptext string buffer (low RAM, after bundle copier)
BMPTEXT_STR_BUF = $037C
BMPTEXT_STR_MAX = 48

; Message state addresses
MSG_PTR_LO      = $09CD
MSG_PTR_HI      = $09CE
MSG_OFFSET      = $09CF
MSG_LINE_CY     = $09D0
MSG_SEG_RESULT  = $09D3
MSG_PAGE_START  = $09D5             ; first row of each page (romcall.h)
MSG_WRAP_COL    = $09D8             ; this message's wrap column (romcall.h)
MSG_GUARD_CL    = $09EA             ; text bounding box, first column (romcall.h)
MSG_GUARD_CR    = $09EB             ; text bounding box, last column + 1
BT_LEN          = $09C7             ; renderer's line length  (gfx/bmptext_rom.c)
BT_CX           = $09C8             ; renderer's centered start column
MSG_SAVED_I     = $09D9             ; reuse SEG_LINE_BUF[0] for saved loop index
MSG_SAVED_C     = $3F8C             ; stopping char storage
MSG_MAX_ROWS    = 5                 ; keep = MAX_MSG_ROWS (bmptext.h): the
                                    ; save/restore window is this many rows
MSG_VIEW_ROWS   = 25                ; keep = VIEW_ROWS (bmptext.c)

; Bank-aware install_rom_blob trampoline (~25 B → $0292-$02AA).
; Installed at boot by install_trampoline. Bank 18 room-load code calls
; this via `jsr $0292` because the equivalent code can't live inside
; Bank 18 ROML (the cart bank-switch to Bank 3 would unmap our own
; instruction stream).  $028F-$0290 just below is the KERNAL keyboard-decode
; vector.
ROM_BLOB_KEEP_CART_ADDR = $0292

; Loader-blob caller with cart-on restore (~18 B → $02AB-$02BC).
; The rom_copier and fullscreen_loader blobs (Bank 3 ROMH, installed at
; $0300 by install_*_loader) end with `STA $DE02 = $04` (cart off) before
; their RTS.  That's correct for the original MAIN callers but fatal for
; Bank 18 callers — the moment the blob RTSes with cart off, Bank 18's
; ROML at $8000-$9FFF is no longer mapped and the return address is
; unreachable.  This trampoline wraps `jsr $0300` with save-bank / call /
; restore-cart-on-Bank-18 so Bank 18 callers stay mapped end-to-end.
; Installed at boot by install_trampoline.
ROM_BLOB_CALL_RESTORE_ADDR = $02AB

; Name helper at $1420-$145F, just above the bundle copier's 8-page cap
; ($141F) and far below the cc65 stack; tools/checks/check_mem_collisions.py
; checks both.  Not at $028F-$0290: that is the KERNAL keyboard-decode
; vector, which a reinstall there once pasted over.
NAME_HELPER_ADDR     = $1420
NAME_HELPER_INSTALLED = $0275       ; fixed-address flag (not BSS)
NAME_PARAM_ADDR      = $0270       ; params: src_lo, src_hi, dst_lo, dst_hi, count

; Saved actor position (walk_start)
SAVED_ACTOR_X_LO = $03DE
SAVED_ACTOR_X_HI = $03DF
SAVED_ACTOR_Y_LO = $03E0
SAVED_ACTOR_Y_HI = $03E1

; ZP temporaries (BASIC workspace — safe, BASIC not running)
ZP_TMP_LO = $22
ZP_TMP_HI = $23
ZP_TMP2_LO = $24
ZP_TMP2_HI = $25

; =============================================================================
;                          DATA / BSS
; =============================================================================

.segment "DATA"
wide_view_base_bank: .byte 9        ; default for Stan's dock

.segment "BSS"
trampoline_installed: .res 1

; =============================================================================
;                   LOWCODE — machine code blobs (templates)
;
; These templates are COPIED to low RAM and executed (trampoline at $0200,
; rom_blob trampolines at $0292/$02AB, refill at $031C, refill_from_ram at
; $0380, name_helper at $1420). They MUST live in LOWCODE ($4000-$7FFF, always
; RAM) and NOT in RODATA: RODATA links into $A000-$BFFF, and the install
; routines copy with $01=$35, which (see the LOWCODE comment above
; install_trampoline) banks BASIC ROM in at $A000-$BFFF. A template in RODATA is
; then read as BASIC ROM garbage and copied onto its install target; executing
; that BRK'd. That was the governor's-foyer "Open door" crash — first via
; refill_data ($BEC5 → the refill stub), then via name_helper_data ($BEE5 →
; $1420, on the 2nd open when the gag does a name lookup). In LOWCODE the copy
; reads valid bytes in every $01/cart state.
; =============================================================================

.segment "LOWCODE"

; Trampoline (31 bytes → $0200-$021E)
; SEI, save $01, set $01=$37, select bank, 16K mode, JSR $8000, then JMP
; ef_romcall_exit (LOWCODE): cart off, restore $01, CLI, RTS.
; Bank-shadow discipline (efshadow.inc): the bank/mode stores update
; EF_BANK_SHADOW/EF_MODE_SHADOW *before* the hardware register, so any
; CLI window opened inside the ROM call (roomload's zx0 stretch) finds
; the shadows already describing the live (bank,$07) mapping.  The exit
; helper stamps EF_MODE_SHADOW=$04 because such an inner window may have
; left the shadows dirty.  Walkbox temps start at $021F — this template
; must NOT grow past 31 bytes.
trampoline_data:
    .byte $78                       ; SEI
    .byte $A5, $01                  ; LDA $01
    .byte $48                       ; PHA
    .byte $A9, $37                  ; LDA #$37
    .byte $85, $01                  ; STA $01
    .byte $A5, $FB                  ; LDA $FB (bank)
    .byte $8D, $00, $DF             ; STA EF_BANK_SHADOW (shadow first)
    .byte $8D, $00, $DE             ; STA $DE00
    .byte $A9, $07                  ; LDA #$07 (16K)
    .byte $8D, $01, $DF             ; STA EF_MODE_SHADOW (shadow first)
    .byte $8D, $02, $DE             ; STA $DE02
    .byte $20, $00, $80             ; JSR $8000
    .byte $4C                       ; JMP ef_romcall_exit
    .word ef_romcall_exit
TRAMPOLINE_SIZE = * - trampoline_data   ; 30 (max 31 — see note above)

; Shared ROM-call exit path, jumped to by the $0200 trampoline.  Lives in
; LOWCODE (always-visible RAM in every $01/cart state the trampoline can
; be in).  Stack on entry: [saved $01] on top, caller return address below
; — the JMP (not JSR) keeps the PLA/RTS pairing identical to the old
; inline tail.
ef_romcall_exit:
    lda #$04
    sta EF_MODE_SHADOW              ; shadow BEFORE hardware (efshadow.inc)
    sta EASYFLASH_CONTROL           ; kill cart
    pla
    sta $01
    cli
    rts

; install_rom_blob_keep_cart blob (25 bytes → $0292-$02AA)
; Bank-aware variant of install_rom_blob: copies A bytes from ($22)
; (Bank 3 ROMH source) to $0300, then restores the caller's bank from $FB
; and leaves the cart on. Used by Bank 18 room-load code (which can't host
; the equivalent helper itself, since switching to Bank 3 would unmap
; Bank 18 mid-execution). Caller must already be running with cart on,
; $01=$37, and $FB = caller's bank — exactly what the $0200 trampoline
; guarantees.
;
; Addresses (for the BNE back-branch math): the blob is COPIED to $0292,
; so the labels below are the runtime addresses, not the .byte offsets
; in this RODATA template. @loop runs at $029B, the BNE is at $02A2.
; Required branch offset = $029B - ($02A2 + 2) = -9 = $F7.
rom_blob_keep_cart_data:
    .byte $AA                       ; $0292  TAX (X = byte count from A)
    .byte $78                       ; $0293  SEI
    .byte $A9, $03                  ; $0294  LDA #3
    .byte $8D, $00, $DE             ; $0296  STA $DE00 (switch to Bank 3)
    .byte $A0, $00                  ; $0299  LDY #0
                                    ; $029B  @loop:
    .byte $B1, $22                  ; $029B  LDA ($22),Y
    .byte $99, $00, $03             ; $029D  STA $0300,Y
    .byte $C8                       ; $02A0  INY
    .byte $CA                       ; $02A1  DEX
    .byte $D0, $F7                  ; $02A2  BNE @loop  (offset -9 → $029B)
    .byte $A5, $FB                  ; $02A4  LDA $FB (caller's bank)
    .byte $8D, $00, $DE             ; $02A6  STA $DE00 (restore)
    ; Was CLI (SID-audio M1): the install just wrote blob bytes
    ; over $0314-$0333, so enabling IRQs here would vector a pending raster
    ; IRQ into garbage.  The whole install runs under the $0200 trampoline's
    ; SEI; stay disabled.  NOP keeps the template size/offsets identical.
    .byte $EA                       ; $02A9  NOP (was CLI)
    .byte $60                       ; $02AA  RTS
ROM_BLOB_KEEP_CART_SIZE = * - rom_blob_keep_cart_data    ; 25

; Loader-blob caller with cart-on restore (20 bytes → $02AB-$02BE).
; The rom_copier / fullscreen_loader blobs end with cart-off, which kills
; the Bank 18 caller's mapping.  This wrapper:
;   - saves caller's bank (from $FB) onto the 6502 stack
;   - JSRs $0300 (whatever loader blob the install_*_loader put there)
;   - restores BOTH $FB on ZP AND cart-on (16K mode) at the caller's bank,
;     then RTSes.
; Restoring $FB is critical: rom_copier_blob clobbers $FB to $00 as part of
; its src_lo setup, and a SUBSEQUENT call to install_rom_blob_keep_cart
; ($0292) reads $FB at the end to restore the caller's bank — if $FB is
; left at $00, that next call would silently switch cart to bank 0 and the
; Bank 18 caller's code would no longer be mapped.  Two extra bytes
; (STA $FB) prevent the entire cascade.
; Caller invariants on entry: cart on, $01=$37, $FB = caller's bank
; (all guaranteed by the $0200 trampoline).
rom_blob_call_restore_data:
    .byte $A5, $FB                  ; $02AB  LDA $FB (save caller's bank)
    .byte $48                       ; $02AD  PHA
    .byte $20, $00, $03             ; $02AE  JSR $0300 (run installed blob)
    .byte $78                       ; $02B1  SEI
    .byte $68                       ; $02B2  PLA (recover saved bank)
    .byte $85, $FB                  ; $02B3  STA $FB (restore on ZP)
    .byte $8D, $00, $DE             ; $02B5  STA $DE00 (restore bank)
    .byte $A9, $07                  ; $02B8  LDA #$07
    .byte $8D, $02, $DE             ; $02BA  STA $DE02 (cart on, 16K)
    ; Was CLI (SID-audio M1): at this point the $0300 blob bytes
    ; still cover the KERNAL IRQ vector ($0314) — the C caller restores the
    ; vectors right after this returns, and only THEN may IRQs be enabled
    ; (roomload_rom.c opens the window for the zx0 stretch with the bank
    ; shadows set).  NOP keeps the template size/offsets identical.
    .byte $EA                       ; $02BD  NOP (was CLI)
    .byte $60                       ; $02BE  RTS
ROM_BLOB_CALL_RESTORE_SIZE = * - rom_blob_call_restore_data    ; 20

; ---------------------------------------------------------------------------
; Refill routine (21 bytes → $031C-$0330)
; Switch to global-script bank, copy 32 bytes → $1C00, switch back to VM bank
;
; The window ($1C00-$1CFF, VM_SCRIPT_WINDOW) must not share bytes with
; anything else: at $0334 it overlapped walkbox scratch, script-start staging
; and bmptext's buffer, and shipped bugs.
refill_data:
    .byte $A5, $F9                  ; LDA $F9 (bank)
    .byte $8D, $00, $DE             ; STA $DE00
    .byte $A0, $1F                  ; LDY #31
    .byte $B1, $F7                  ; LDA ($F7),Y
    .byte $99, $00, $1C             ; STA $1C00,Y   (GSCRIPT_BUF, romcall.h)
    .byte $88                       ; DEY
    .byte $10, $F8                  ; BPL loop
    .byte $A9, $11                  ; LDA #17 (VM bank)
    .byte $8D, $00, $DE             ; STA $DE00
    .byte $60                       ; RTS
REFILL_SIZE = * - refill_data       ; 21

; RAM-side refill trampoline (9 bytes → $0380-$0388).
; CALLED FROM BANK 18 (cart-on) by conv_fetch_global_impl, not from cart-off
; MAIN.
; The $0200 dispatcher already holds interrupts disabled (SEI) and $01=$37 for the whole ROM call, so this
; wrapper must NOT touch $01 and must NOT CLI (a CLI here would let an IRQ
; vector into shadowed MAIN $8000-$BFFF mid-call).  The inner refill ($031C)
; switches $DE00 to the source bank ($F9), copies 32 bytes → $1C00, then
; restores $DE00 to bank 17; this wrapper saves the Bank-18 caller's bank
; (in $FB, set by do_rom_call) and re-selects it afterward so the impl's ROM
; code stays mapped on return.  Cart is left on (never killed).  Mirrors the
; $02AB rom_blob_call_restore precedent.
refill_from_ram_data:
    .byte $A5, $FB                  ; LDA $FB (Bank-18 caller's bank)
    .byte $48                       ; PHA
    .byte $20, $1C, $03             ; JSR $031C (refill: ->src bank, copy, ->17)
    .byte $68                       ; PLA
    .byte $8D, $00, $DE             ; STA $DE00 (re-select caller's bank)
    .byte $60                       ; RTS
REFILL_FROM_RAM_SIZE = * - refill_from_ram_data ; 9

; Name helper (64 bytes → $1420-$145F)
; Stays in LOWCODE (section above): install_name_helper copies it to $1420 at
; runtime, and in RODATA ($BEE5) it was read as BASIC-ROM garbage → JSR $1420
; BRK'd (the 2nd-open foyer crash).
; Copies bytes from ROM bank to RAM using ZP $22-$25 pointers
; Params at $0270: src_lo, src_hi, dst_lo, dst_hi, count
; Bank byte at offset 31 ($143F) is patched by name_copy
name_helper_data:
    .byte $AD, $70, $02             ; LDA $0270 (src_lo)
    .byte $85, $22                  ; STA $22
    .byte $AD, $71, $02             ; LDA $0271 (src_hi)
    .byte $85, $23                  ; STA $23
    .byte $AD, $72, $02             ; LDA $0272 (dst_lo)
    .byte $85, $24                  ; STA $24
    .byte $AD, $73, $02             ; LDA $0273 (dst_hi)
    .byte $85, $25                  ; STA $25
    .byte $AC, $74, $02             ; LDY $0274 (count)
    .byte $A5, $01                  ; LDA $01
    .byte $48                       ; PHA
    .byte $A9, $37                  ; LDA #$37
    .byte $85, $01                  ; STA $01
    .byte $A9, $19                  ; LDA #$19 (bank 25 — patched)
    .byte $8D, $00, $DE             ; STA $DE00
    .byte $A9, $07                  ; LDA #$07 (16K)
    .byte $8D, $02, $DE             ; STA $DE02
    .byte $A5, $23                  ; LDA $23 (src_hi)
    .byte $09, $80                  ; ORA #$80 (add $8000 base)
    .byte $85, $23                  ; STA $23
    .byte $88                       ; DEY
    .byte $B1, $22                  ; LDA ($22),Y
    .byte $91, $24                  ; STA ($24),Y
    .byte $98                       ; TYA
    .byte $D0, $F8                  ; BNE loop
    .byte $A9, $04                  ; LDA #$04 (kill cart)
    .byte $8D, $02, $DE             ; STA $DE02
    .byte $68                       ; PLA
    .byte $85, $01                  ; STA $01
    .byte $60                       ; RTS
NAME_HELPER_SIZE = * - name_helper_data ; 64

; Offset of the bank byte within name_helper_data (the $19 immediate value)
; name_helper_data + 30 corresponds to address $1420 + 30 = $143E (opcode)
; The immediate is at $143E + 1 = $143F
NAME_HELPER_BANK_PATCH = $143F

; Bank-17→18 cart-on call stub (14 bytes → $1D00-$1D0D).  Copied here by
; install_trampoline.  See VM_BANK18_CALL_ADDR above for rationale.  No
; SEI/CLI/$01 — it runs inside the $0200 trampoline's IRQs-off/$01=$37/cart-on
; environment, so it only flips the EasyFlash bank and JSRs the Bank-18
; dispatcher.  Restore is hardcoded to Bank 17 because vm_rom is permanently
; Bank 17 (and $DE00 is write-only — the live bank can't be read back).
; roomload_rom.c re-installs it after its snapshot replay: keep its duplicate
; template in sync with this one.
.export _vm_bank18_call_data
_vm_bank18_call_data:
vm_bank18_call_data:
    .byte $A9, $12                  ; LDA #18  (BANK_BMPTEXT)
    .byte $8D, $00, $DE             ; STA $DE00 (select Bank 18, cart still on)
    .byte $20, $00, $80             ; JSR $8000 (Bank-18 dispatcher; reads FUNC_ID)
    .byte $A9, $11                  ; LDA #17  (BANK_VM)
    .byte $8D, $00, $DE             ; STA $DE00 (re-select Bank 17)
    .byte $60                       ; RTS
VM_BANK18_CALL_SIZE = * - vm_bank18_call_data ; 14

; ---------------------------------------------------------------------------
; MAINCALL — "vm_rom bank 17 calls a MAIN routine synchronously" trampoline.
;
; Copied to $DFAE by install_trampoline as ONE blob: a vector table followed
; by the code.
;
;   $DFAE-$DFBD   MAINCALL_VEC[8]  — MAIN entry addresses (2 B each)
;   $DFBE-$DFEE   MAINCALL         — the trampoline (49 B)
;   $DFEF         VMTRACE / ORPHANTRACE ring index, DEBUG_RNG xorshift8
;                 state (debug builds; mutually exclusive)
;
; WHY EASYFLASH CART RAM: the trampoline must stay mapped while it turns the
; cart OFF.  Cart RAM is visible in every $01 / $DE00 / $DE02 state that can occur here, and both
; $01=$35 and $01=$37 keep $D000-$DFFF as I/O so the trampoline survives its
; own $01 flip.
;
; WHY THE CART MUST GO OFF: the servicers live in the CODE segment above
; $8000 (_vm_service_queries $9B4B, _obj_get_state_val $ABD2) — shadowed by
; bank 17 in 16K mode.
;
; CONTRACT
;   Entry:  X = vector index * 2.  Caller is bank 17 code running under the
;           $0200 trampoline's SEI, with $01=$37 and bank 17 mapped 16K.
;   Exit:   bank 17 / 16K / $01=$37 restored, I=1 guaranteed.
;   Clobbers: A, X, Y, and whatever the callee clobbers.
;
; The explicit SEI after the JSR is load-bearing: servicers can reach
; do_rom_call -> $0200, whose ef_romcall_exit ends with a naked CLI.  Leaving
; I=0 for the rest of the VM tick is the $80BB JAM (a shadow-blind Bank-18
; flip taking a raster IRQ mid-flight).  The window INSIDE the call is safe
; because the EF shadows are written before the hardware registers
; (rom/efshadow.inc), so an IRQ landing anywhere in there finds the shadows
; describing the live mapping.
;
; The JSR operand is self-modified from the vector table.  Safe: the caller
; is SEI'd, and this is RAM.
; ---------------------------------------------------------------------------
.import svc_getstate, svc_findobj, svc_invcount, svc_findinv
.import svc_getactor            ; game/vm_queries.s
.import svc_actorfrompos        ; game/vm_queries.s
.ifdef ORPHANTRACE
.import ot_emit                 ; game/orphan_trace_main.s (DEBUG)
.endif
.import svc_mc7                 ; game/obj_class.s: Y=1 startObject, Y=4 walk flush,
                                ; Y=0/2/3 verb image / glyph / box (image-verb games)

MAINCALL_BLOB_ADDR = $DFAE          ; where the whole blob lands
MAINCALL_ADDR      = $DFBE          ; trampoline entry (JSR target)

; Vector indices — keep in lockstep with the .addr table below AND with
; vm/vm_slot_helpers.s.  Phases 1-4 of the plan fill in the rest.
MAINCALL_IDX_CLASSOFIS = 0
MAINCALL_IDX_GETSTATE  = 1
MAINCALL_IDX_FINDOBJ   = 2
MAINCALL_IDX_INVCOUNT  = 3
MAINCALL_IDX_FINDINV   = 4
MAINCALL_IDX_GETACTOR  = 5
MAINCALL_IDX_ACTORFROMPOS = 6
MAINCALL_IDX_STARTOBJ  = 7     ; shared by Y: startObject, walk flush, VERBIMG/glyph/box

maincall_blob_data:
    ; --- $DFAE: MAINCALL_VEC[8] ---
    .addr _eval_classofis           ; 0  MAINCALL_IDX_CLASSOFIS
    .addr svc_getstate              ; 1  MAINCALL_IDX_GETSTATE
    .addr svc_findobj               ; 2  MAINCALL_IDX_FINDOBJ
    .addr svc_invcount              ; 3  MAINCALL_IDX_INVCOUNT
    .addr svc_findinv               ; 4  MAINCALL_IDX_FINDINV
    .addr svc_getactor              ; 5  MAINCALL_IDX_GETACTOR
    .addr svc_actorfrompos          ; 6  MAINCALL_IDX_ACTORFROMPOS
.ifdef ORPHANTRACE
    ; The orphan-ring probe's OT_VECTOR points at vector 7, now svc_startobj.
    .error "MAINCALL vector 7 is startObject now: ORPHANTRACE needs a new OT_VECTOR"
.endif
    .addr svc_mc7                   ; 7  MAINCALL_IDX_STARTOBJ, multiplexed by Y
    ; --- $DFBE: the trampoline ---
    .byte $BD, $AE, $DF             ; $DFBE  LDA MAINCALL_VEC,X
    .byte $8D, $D7, $DF             ; $DFC1  STA $DFD7   (JSR operand lo)
    .byte $BD, $AF, $DF             ; $DFC4  LDA MAINCALL_VEC+1,X
    .byte $8D, $D8, $DF             ; $DFC7  STA $DFD8   (JSR operand hi)
    .byte $A9, $35                  ; $DFCA  LDA #$35    (MAIN steady state:
    .byte $85, $01                  ; $DFCC  STA $01      RAM at $A000-$BFFF)
    .byte $A9, $04                  ; $DFCE  LDA #$04
    .byte $8D, $01, $DF             ; $DFD0  STA EF_MODE_SHADOW (shadow first)
    .byte $8D, $02, $DE             ; $DFD3  STA $DE02   (cart off)
    .byte $20, $FF, $FF             ; $DFD6  JSR <patched at $DFD7/$DFD8>
    .byte $78                       ; $DFD9  SEI         (callee may have CLI'd)
    .byte $A9, $11                  ; $DFDA  LDA #17     (BANK_VM)
    .byte $8D, $00, $DF             ; $DFDC  STA EF_BANK_SHADOW (shadow first)
    .byte $8D, $00, $DE             ; $DFDF  STA $DE00
    .byte $A9, $07                  ; $DFE2  LDA #$07    (16K mode)
    .byte $8D, $01, $DF             ; $DFE4  STA EF_MODE_SHADOW (shadow first)
    .byte $8D, $02, $DE             ; $DFE7  STA $DE02
    .byte $A9, $37                  ; $DFEA  LDA #$37    (restore cart-on $01)
    .byte $85, $01                  ; $DFEC  STA $01
    .byte $60                       ; $DFEE  RTS
MAINCALL_BLOB_SIZE = * - maincall_blob_data ; 65


; =============================================================================
;                          CODE
; =============================================================================

; CRITICAL: install_trampoline and install_refill MUST live in LOWCODE
; ($4000-$9FFF). Both write $35 to $01 (LORAM=1, KERNAL hidden) which maps
; BASIC ROM at $A000-$BFFF. If these functions are placed in $A000-$BFFF,
; the moment STA $01 retires the next instruction fetch reads BASIC ROM
; bytes instead of the function's own code, executing garbage. Symptom:
; verbs in the SCUMM bar (room 28) silently fail to dispatch because
; install_refill is called every frame and silently corrupts state.
; See cc65-gotchas.md Gotcha 17.
.segment "LOWCODE"

; =============================================================================
; Layer 1 — Core infrastructure
; =============================================================================

; -----------------------------------------------------------------------------
; install_trampoline — copy machine code blobs to low RAM (first-time only)
; Clobbers: A, X, Y
; Preserves: $22-$25 (not used)
; -----------------------------------------------------------------------------
install_trampoline:
        ; Clear name_helper flag (not in BSS, not auto-zeroed)
        lda #0
        sta NAME_HELPER_INSTALLED

        ; Save $01 to stack, set $01=$35 for full RAM visibility
        ; SEI because $35 unmaps KERNAL — IRQ vector would come from garbage RAM
        php                     ; preserve caller's I flag (naked-CLI audit)
        sei
        lda $01
        pha
        lda #$35
        sta $01

        ; Copy trampoline_data → $0200
        ldy #0
@ct:    lda trampoline_data,y
        sta TRAMPOLINE_ADDR,y
        iny
        cpy #TRAMPOLINE_SIZE
        bne @ct

        ; refill_data → $031C and refill_from_ram_data → $0380 (nests its
        ; own php/sei/$01 save, harmless here)
        jsr install_refill

        ; Copy rom_blob_keep_cart_data → $0292
        ldy #0
@ckc:   lda rom_blob_keep_cart_data,y
        sta ROM_BLOB_KEEP_CART_ADDR,y
        iny
        cpy #ROM_BLOB_KEEP_CART_SIZE
        bne @ckc

        ; Copy rom_blob_call_restore_data → $02AB
        ldy #0
@ccr:   lda rom_blob_call_restore_data,y
        sta ROM_BLOB_CALL_RESTORE_ADDR,y
        iny
        cpy #ROM_BLOB_CALL_RESTORE_SIZE
        bne @ccr

        ; Copy vm_bank18_call_data → $1D00 (Bank-17→18 cart-on stub).
        ; Outside the cc65 stack span (see VM_BANK18_CALL_ADDR above).
        ldy #0
@cb18:  lda vm_bank18_call_data,y
        sta VM_BANK18_CALL_ADDR,y
        iny
        cpy #VM_BANK18_CALL_SIZE
        bne @cb18

        ; Seed the stub canary ($1D0E-$1D0F = $5A,$5A; template padding).
        lda #$5A
        sta STACK_CANARY_ADDR
        sta STACK_CANARY_ADDR+1

        ; Copy maincall_blob_data → $DFAE (EF cart RAM): MAINCALL_VEC[8]
        ; followed by the MAINCALL trampoline itself.  One blob, one loop —
        ; see the MAINCALL block above.
        ldy #0
@cmc:   lda maincall_blob_data,y
        sta MAINCALL_BLOB_ADDR,y
        iny
        cpy #MAINCALL_BLOB_SIZE
        bne @cmc

        ; Restore $01
        pla
        sta $01
        plp                     ; restore caller's I flag (was cli)

        lda #1
        sta trampoline_installed
        rts

; -----------------------------------------------------------------------------
; install_refill — reinstall refill + refill_from_ram blobs
; Called every frame before VM tick (rom_copier at $0300 overwrites $031C, and
; sprite masking overwrites refill_from_ram at $0380).  The SOURCE templates live
; in LOWCODE ($40xx, always RAM) so this copy reads valid bytes regardless of
; $01/cart banking — see the comment above the templates section.
; Clobbers: A, Y
; Preserves: X, $22-$25
; -----------------------------------------------------------------------------
install_refill:
        php                     ; preserve caller's I flag (naked-CLI audit)
        sei
        lda $01
        pha
        lda #$35
        sta $01

        ; Copy refill_data → $031C
        ldy #0
@cr:    lda refill_data,y
        sta REFILL_ROUTINE,y
        iny
        cpy #REFILL_SIZE
        bne @cr

        ; Copy refill_from_ram_data → $0380
        ldy #0
@cf:    lda refill_from_ram_data,y
        sta REFILL_FROM_RAM,y
        iny
        cpy #REFILL_FROM_RAM_SIZE
        bne @cf

        pla
        sta $01
        plp                     ; restore caller's I flag (was cli)
        rts

; -----------------------------------------------------------------------------
; rom_reinstall_refill — public wrapper for install_refill
; C: void rom_reinstall_refill(void)
; -----------------------------------------------------------------------------
_rom_reinstall_refill = install_refill

; ---- end of LOWCODE block (functions below don't write $01 themselves) ----
.segment "CODE"

; -----------------------------------------------------------------------------
; do_rom_call — internal: store func_id + bank, call trampoline
; Input:  A = func_id, X = bank
; Clobbers: everything (trampoline calls ROM)
; Exported for game/vm_queries.s (walk find-box/snap without the pointer ABI).
; -----------------------------------------------------------------------------
.export do_rom_call
do_rom_call:
        sta FUNC_ID             ; $CF07
        stx TRAMPOLINE_BANK     ; ZP $FB
        ldy trampoline_installed
        bne @call
        ; First time — install trampoline (preserves $CF07 and $FB)
        jsr install_trampoline
@call:  jmp TRAMPOLINE_ADDR     ; tail-call $0200, its RTS returns to our caller


; =============================================================================
; Layer 2 — Simple wrappers
; =============================================================================

; --- Actor module (Bank 4) ---
; (RAM-side rom_actor_* wrappers dead-stripped — the BmpActor
; subsystem was never wired to a caller. ACTOR_FUNC_* implementations
; still exist in bmpactor_rom.bin should they ever be revived.)

; --- Mask module (Bank 4) ---

; void rom_mask_init(void)
_rom_mask_init:
        lda #MASK_FUNC_INIT
        ldx #BANK_ACTOR
        jmp do_rom_call

; void rom_mask_sprite(int sprite_x, int sprite_y, u8* sprite_addr)
; sprite_addr in A/X | sprite_y on stack (popax) | sprite_x on stack (popax)
_rom_mask_sprite:
        sta PARAM_A             ; sprite_addr lo
        stx PARAM_B             ; sprite_addr hi
        jsr popax               ; sprite_y
        sta PARAM_Y_LO
        stx PARAM_Y_HI
        jsr popax               ; sprite_x
        sta PARAM_X_LO
        stx PARAM_X_HI
        lda #MASK_FUNC_SPRITE
        ldx #BANK_ACTOR
        jmp do_rom_call

; void rom_mask_load_data(u8 view_bank, u8 enable)
; enable in A | view_bank on stack (popa, unused — uses mask_bank_param global)
_rom_mask_load_data:
        tax                     ; X = enable (save)
        jsr popa                ; pop unused view_bank (keep stack balanced)
        txa                     ; A = enable
        beq @disable
        ; Enable: param_a = mask_bank_param, param_b = enable
        stx PARAM_B             ; enable (still in X)
        lda _mask_bank_param
        sta PARAM_A
        jmp @call
@disable:
        ; Disable: param_a = 0, param_b = 0
        sta PARAM_A             ; A = 0
        sta PARAM_B
@call:  lda #MASK_FUNC_LOAD_DATA
        ldx #BANK_ACTOR
        jmp do_rom_call

; --- Object-state bitset (Bank 18, rom/objbits_rom.s; docs/object_state_bits.md) ---
.if OBJBITS_BYTES
.export _rom_objbits_exit, _rom_objbits_seed
OBJBITS_FUNC_EXIT   = $62       ; CONV_FUNC_OBJBITS_EXIT (gfx/bmptext_dispatch.s)
OBJBITS_FUNC_SEED   = $63       ; CONV_FUNC_OBJBITS_SEED
; void rom_objbits_exit(void) — EXT2 states -> bits, then EXT2 emptied.
_rom_objbits_exit:
        lda #OBJBITS_FUNC_EXIT
        bne objbits_call        ; always
; void rom_objbits_seed(void) — re-seed EXT2 for _current_room from the bits.
_rom_objbits_seed:
        lda _current_room       ; HIRAM DATA: read here, Bank 4 cannot
        sta PARAM_A
        lda #OBJBITS_FUNC_SEED
objbits_call:
        ldx #BANK_BMPTEXT
        jmp do_rom_call
.endif

; --- Bundle module (Bank 4) ---

; u8 rom_bundle_load(const u8* bundle_data, void* info)
; info in A/X | bundle_data on stack (popax)
_rom_bundle_load:
        sta PARAM_Y_LO          ; info lo → param_y
        stx PARAM_Y_HI
        jsr popax               ; bundle_data
        sta PARAM_X_LO          ; → param_x
        stx PARAM_X_HI
        lda #BUNDLE_FUNC_LOAD
        ldx #BANK_ACTOR
        jsr do_rom_call
        lda RESULT
        ldx #0
        rts

; --- Scroll module — coarse (Bank 8) ---
; (Basic-scroll Bank-4 wrappers rom_scroll_init/set_fine/apply_fine
; dead-stripped — fine scroll is driven directly, not via
; these ROM calls.)

; void rom_scroll_update(int actor_x, int room_width, u8 enabled)
; enabled in A | room_width on stack (popax) | actor_x on stack (popax)
_rom_scroll_update:
        sta PARAM_A             ; enabled
        jsr popax               ; room_width
        sta PARAM_Y_LO
        stx PARAM_Y_HI
        jsr popax               ; actor_x
        sta PARAM_X_LO
        stx PARAM_X_HI
        lda #SCROLL8_FUNC_UPDATE
        ldx #BANK_SCROLL
        jmp do_rom_call

; void rom_scroll_load_wide_col(u8 wide_col, u8 screen_col)
; screen_col in A | wide_col on stack (popa)
_rom_scroll_load_wide_col:
        sta PARAM_B             ; screen_col
        jsr popa                ; wide_col
        sta PARAM_A
        lda wide_view_base_bank
        sta PARAM_C
        lda #SCROLL8_FUNC_LOAD_WIDE
        ldx #BANK_SCROLL
        jmp do_rom_call

.if GAME_LIGHTS
; void rom_scroll_light_col(u8 wide_col, u8 screen_col) — lights: the column's
; screen + colour RAM only (game/lights.s), under the lit rectangle.
; screen_col in A | wide_col on stack (popa)
.export _rom_scroll_light_col
_rom_scroll_light_col:
        sta PARAM_B             ; screen_col
        jsr popa                ; wide_col
        sta PARAM_A
        lda wide_view_base_bank
        sta PARAM_C
        lda #SCROLL8_FUNC_LIGHT_COL
        ldx #BANK_SCROLL
        jmp do_rom_call
.endif

; void rom_scroll_install_helper(void)
_rom_scroll_install_helper:
        lda #SCROLL8_FUNC_INSTALL_HELPER
        ldx #BANK_SCROLL
        jmp do_rom_call

; void rom_scroll_load_col_index(u8 scumm_id)
; scumm_id in A
_rom_scroll_load_col_index:
        sta PARAM_A
        lda #SCROLL8_FUNC_LOAD_COL_INDEX
        ldx #BANK_SCROLL
        jmp do_rom_call

; void rom_mask_load_wide(u8 byte_offset, u8 enable, u8 mask_bank, u8 old_offset)
; old_offset in A | mask_bank, enable, byte_offset on stack (popa x3)
; Bank 18 (gfx/mask_wide_rom.s): old_offset is the window the $C000 buffer holds ($FF = none), so the
; loader rolls one column instead of rebuilding the window.
_rom_mask_load_wide:
        sta PARAM_X_LO          ; old_offset
        jsr popa                ; mask_bank
        sta PARAM_C
        jsr popa                ; enable
        sta PARAM_B
        jsr popa                ; byte_offset
        sta PARAM_A
        lda #ROOMLOAD_FUNC_MASK_WIDE
        ldx #BANK_BMPTEXT
        jmp do_rom_call

; -----------------------------------------------------------------------------
; void rom_scroll_copy_cursor(u8 which)
; Copies a cursor sprite (Bank 8 RODATA) to SPRITE_BASE ($0800).
; which (in A): 0 = crosshair cursor, nonzero = snail loading cursor.
; -----------------------------------------------------------------------------
_rom_scroll_copy_cursor:
        sta PARAM_A             ; which
        lda #SCROLL8_FUNC_COPY_CURSOR
        ldx #BANK_SCROLL
        jmp do_rom_call

; --- Walk module (Bank 8) ---

; void rom_walk_init(void)
_rom_walk_init:
        lda #WALK_FUNC_INIT
        ldx #BANK_SCROLL
        jmp do_rom_call

; u8 rom_walk_find_box(int x, int y)
; u8 rom_walk_find_ego_box(int x, int y) — the ego's box: the walker's stored
;   box while he stands where it put him (ScummVM's _walkbox), else as find_box
; y in A/X | x on stack (popax)
_rom_walk_find_ego_box:
        ldy #WALK_FUNC_FIND_EGO_BOX
        .byte $2C               ; BIT abs: skip the next ldy
_rom_walk_find_box:
        ldy #WALK_FUNC_FIND_BOX
        sta PARAM_Y_LO
        stx PARAM_Y_HI
        tya
        pha
        jsr popax               ; x
        sta PARAM_X_LO
        stx PARAM_X_HI
        pla
        ldx #BANK_SCROLL
        jsr do_rom_call
        lda RESULT
        ldx #0
        rts

; --- VM module (Bank 17) ---

; void rom_vm_init(void)
_rom_vm_init:
        lda #VM_FUNC_INIT
        ldx #BANK_VM
        jmp do_rom_call

; void rom_vm_start_script(u8 script_id, u16 script_addr)
; script_addr in A/X | script_id on stack (popa)
;
; The first argument was a SLOT HINT that vm_start_impl ignored.  It is now
; the new slot's INIT_SCRIPT_ID: 0 for id-less scripts (room entry/exit and
; object verb handlers, which is what every caller but one passes), or a real
; SCUMM script number for the room-local sentence script so that
; stopScript(VAR_SENTENCE_SCRIPT) and waitForSentence can match it.  An
; id-less sentence script is never reaped by stopScript: each sentence then
; leaves one more permanent resident until the slots run out.
_rom_vm_start_script:
        sta PARAM_X_LO          ; script_addr → param_x
        stx PARAM_X_HI
        jsr popa                ; slot
        sta PARAM_A
        ; The refill blobs at $031C/$0380 are only re-stamped by rom_vm_tick,
        ; and this wrapper runs from the main loop AFTER the tick (the
        ; startObject drain, the room-local sentence script), i.e. after the
        ; sprite masking that overwrites $0380.  A slot init that streams its
        ; first bytes through a stale blob reads garbage.  Re-stamp here too.
        jsr install_refill
        lda #VM_FUNC_START
        ldx #BANK_VM
        jmp do_rom_call

; void rom_vm_start_global_script_nested(u8 script_num)
; Same as rom_vm_start_global_script, but synchronously runs the new
; slot to its first yield/stop boundary before returning. Used by
; ui_send_scumm_input so the
; SCUMM input handler (SC_004) finishes before the next render tick.
; PARAM_A on return: 0xFF if start failed (slots busy / script absent),
; unchanged from input otherwise.
_rom_vm_start_global_script_nested:
        sta PARAM_A             ; script_num
        ; Click path: handle_input runs BEFORE this pass's rom_vm_tick, so the
        ; refill blobs are whatever the PREVIOUS pass's tail left (sprite
        ; masking overwrites $0380 every frame it runs).  The nested run
        ; streams the verb script and resolves CHAIN_GLOBAL through them; a
        ; stale blob made vm_lookup_global_index return bank 0 and the click
        ; was silently dropped -- about one scene click in eight on room 48's
        ; cable, and the jail lock's first click.
        jsr install_refill
        lda #VM_FUNC_START_GLOBAL_NESTED
        ldx #BANK_VM
        jmp do_rom_call

; void rom_vm_start_local_script_nested(u8 script_num)
; Resolves SCUMM script_num (200+) to a room-local LS via the bundle's LS
; table, allocates a slot, and synchronously runs it to its first
; yield/stop. PARAM_A on return: 0xFF if start failed (LS not in current
; bundle, or all slots busy); unchanged on success. Caller can read
; $CF04 (PARAM_A) to detect failure and fall back to SC_004.
;
; Used by ui_send_scumm_input to honor SCUMM Var[32] (VAR_VERB_SCRIPT)
; redirects to room scripts — e.g. r51's helmet-give detector LS_200,
; r28's cook-proximity dispatcher LS_202.
_rom_vm_start_local_script_nested:
        sta PARAM_A             ; script_num
        jsr install_refill      ; see _rom_vm_start_global_script_nested
        lda #VM_FUNC_START_LOCAL_NESTED
        ldx #BANK_VM
        jmp do_rom_call

; -----------------------------------------------------------------------------
; Phase 5 of NPC walkbox-aware pathfinding plan: per-actor walkSpeed cache
; apply functions live in walk ROM bank 8 (gfx/actor_speed.s). drain_putact.s
; tail-calls these after PUTACT slot assignment.
;
; Note: cache_set lives in vm_rom.c (VM bank 17) instead of bank 8 because
; cross-bank ROM calls from within an active ROM call (vm_rom.c is itself
; running inside vm_tick) would crash — the trampoline at $0200 doesn't
; preserve the caller's bank, so on return the cart is killed and we'd be
; executing into RAM at the bank-17 PC. cache_set just writes shared cache
; RAM at $CA88-$CA8F; both banks read/write the same bytes.
; -----------------------------------------------------------------------------
.export _rom_actor_speed_apply_slot1, _rom_actor_speed_apply_slot2
_rom_actor_speed_apply_slot1:
        lda #WALK_FUNC_SPEED_APPLY1
        ldx #BANK_SCROLL
        jmp do_rom_call

_rom_actor_speed_apply_slot2:
        lda #WALK_FUNC_SPEED_APPLY2
        ldx #BANK_SCROLL
        jmp do_rom_call


; =============================================================================
; Layer 3 — Medium-complexity wrappers
; =============================================================================

; -----------------------------------------------------------------------------
; void rom_vm_tick(void)
; Reinstalls refill routine ($031C, clobbered by rom_copier), then calls VM tick
; -----------------------------------------------------------------------------
_rom_vm_tick:
        jsr install_refill
        lda #VM_FUNC_TICK
        ldx #BANK_VM
        jmp do_rom_call

; -----------------------------------------------------------------------------
; void __fastcall__ rom_vm_run_exit_slot(u8 slot)
; Runs a single slot to its next yield/stop, with no phase-1 wait/delay logic
; and no all-slot dispatch.  Used by game_change_room.s SECTION B.5 so the
; outgoing-room EX script runs in isolation; otherwise surviving global
; scripts (e.g. SC_111 yielded inside LDROOM) get redispatched through the
; outgoing room's still-stale ROOM_SCRIPT_BANK / $1CD0 / RAM bundle window
; and chain into garbage (SC_111 → SC_70 → LS_200 reads room-85 bytes after
; we've committed to room 49).
;
; The slot index is whatever LAST_INIT_SLOT ($CFDC) reported after
; rom_vm_start_script returned, NOT necessarily 0: rom_vm_start_script's first
; argument is the new slot's script id, never a slot hint — vm_start_impl
; picks the slot with vm_find_and_init_slot,
; which picks the first inactive slot.  Slot 0 is often busy with the
; user-triggered verb/sentence script that issued the LDROOM.
;
; A = slot index.
; -----------------------------------------------------------------------------
.export _rom_vm_run_exit_slot
_rom_vm_run_exit_slot:
        sta PARAM_A
        jsr install_refill
        lda #9                  ; VM_FUNC_RUN_EXIT_SLOT
        ldx #BANK_VM
        jmp do_rom_call

; -----------------------------------------------------------------------------
; bmptext_compute_offsets — internal helper
; Compute bitmap and screen offsets for cell (cx, cy)
;   attr_offset = cy * 40 + cx   →  SCR_LO ($CF0B), SCR_HI ($CF0E)
;   bmp_offset  = attr * 8       →  BMP_LO ($CF02), BMP_HI ($CF03)
;
; Input:  A = cy (0-24), X = cx (0-39)
; Clobbers: A, X, Y, ZP $22/$23, ZP $26
; Preserves: $24/$25
; -----------------------------------------------------------------------------
bmptext_compute_offsets:
        stx ZP_TMP2_LO         ; save cx in $24

        ; --- cy * 8 (max 192, fits in one byte since cy <= 24) ---
        asl a
        asl a
        asl a                   ; A = cy * 8
        tax                     ; X = cy * 8 (saved)

        ; --- cy * 32 = (cy*8) << 2 (16-bit) ---
        lda #0
        sta ZP_TMP_HI           ; high byte = 0
        txa                     ; A = cy * 8
        asl a
        rol ZP_TMP_HI           ; cy * 16
        asl a
        rol ZP_TMP_HI           ; cy * 32
        ; A = cy*32 lo, ZP_TMP_HI = cy*32 hi

        ; --- cy*40 = cy*32 + cy*8 ---
        ; X still holds cy*8 (fits in byte, hi = 0)
        stx $26                 ; $26 = cy*8
        clc
        adc $26                 ; A = cy*32_lo + cy*8
        sta ZP_TMP_LO
        lda ZP_TMP_HI
        adc #0                  ; carry only (cy*8 hi is 0)
        sta ZP_TMP_HI

        ; --- + cx ---
        lda ZP_TMP_LO
        clc
        adc ZP_TMP2_LO          ; + cx
        sta ZP_TMP_LO
        lda ZP_TMP_HI
        adc #0
        sta ZP_TMP_HI
        ; $22/$23 = attr_offset = cy*40 + cx

        ; --- Store SCR offset ---
        lda ZP_TMP_LO
        sta SCR_LO              ; $CF0B
        lda ZP_TMP_HI
        sta SCR_HI              ; $CF0E

        ; --- bmp_offset = attr_offset * 8 ---
        asl ZP_TMP_LO
        rol ZP_TMP_HI           ; * 2
        asl ZP_TMP_LO
        rol ZP_TMP_HI           ; * 4
        asl ZP_TMP_LO
        rol ZP_TMP_HI           ; * 8

        lda ZP_TMP_LO
        sta BMP_LO              ; $CF02
        lda ZP_TMP_HI
        sta BMP_HI              ; $CF03
        rts

; -----------------------------------------------------------------------------
; u8 rom_bmptext_string(u8 cx, u8 cy, const char* str, u8 color)
; color in A | str on stack (popax) | cy on stack (popa) | cx on stack (popa)
; -----------------------------------------------------------------------------
_rom_bmptext_string:
        sta $CF06               ; color

        ; Pop str pointer
        jsr popax               ; A=lo, X=hi
        sta ZP_TMP_LO           ; $22 = str lo
        stx ZP_TMP_HI           ; $23 = str hi

        ; Pop cy, cx
        jsr popa                ; cy
        sta ZP_TMP2_HI          ; save cy in $25 temporarily
        jsr popa                ; cx
        ; A = cx, $25 = cy

        ; Bounds check cy
        ldy ZP_TMP2_HI          ; Y = cy
        cpy #25
        bcs @fail               ; cy >= 25

        ; Clamp cx
        cmp #40
        bcc @cx_ok
        lda #0                  ; cx >= 40 → cx = 0
@cx_ok:
        sta PARAM_A             ; $CF04 = cx
        sty PARAM_B             ; $CF05 = cy
        tax                     ; X = cx (for compute_offsets)

        ; --- Copy string to BMPTEXT_STR_BUF ($037C) ---
        ; Source at ($22/$23), max 47 chars + null
.if GAME_UI_FONT
        ; The proportional renderer (Bank 4) takes the length in PARAM_E and
        ; has no number escape: a $01 sends the string to Bank 18's fixed
        ; one, which expands it.  ZP_TMP2_LO ($24) = escape seen.
.if GAME_UI_FONT_FIXED_VERBS
        ; Colour bit 6: the caller (the verb panel, game.json
        ; "ui_font_verbs": false) wants the fixed font.  Seen as an escape;
        ; the bit is cleared from the colour.
        lda $CF06
        and #$40
        sta ZP_TMP2_LO
        eor $CF06
        sta $CF06
.else
        lda #0
        sta ZP_TMP2_LO
.endif
.endif
        ldy #0
@cpy:   cpy #(BMPTEXT_STR_MAX - 1)
        beq @cterm
        lda (ZP_TMP_LO),y
        beq @cterm              ; null terminator
.if GAME_UI_FONT
        cmp #$01
        bne :+
        sta ZP_TMP2_LO
:
.endif
        sta BMPTEXT_STR_BUF,y
        iny
        bne @cpy                ; always taken
@cterm: lda #0
        sta BMPTEXT_STR_BUF,y
.if GAME_UI_FONT
        sty PARAM_E             ; length (proptext's cell contract)
        lda ZP_TMP2_LO
        pha                     ; compute_offsets clobbers $24
.endif

        ; --- Pre-compute offsets for (cx, cy) ---
        lda PARAM_B             ; cy
        ldx PARAM_A             ; cx
        jsr bmptext_compute_offsets

        ; --- Set buffer address ---
        lda #<BMPTEXT_STR_BUF
        sta PARAM_X_LO          ; $CF00 = STR_LO
        lda #>BMPTEXT_STR_BUF
        sta PARAM_X_HI          ; $CF01 = STR_HI

        lda #BMPTEXT_FUNC_STRING
        ldx #BANK_BMPTEXT
.if GAME_UI_FONT
        ; Proportional panel font: Bank 4 PROPTEXT_FUNC (gfx/proptext.s),
        ; unless the string carries a number escape (see above).
        tay
        pla
        bne :+
        lda #PROPTEXT_FUNC
        ldx #BANK_ACTOR
        bne @call               ; always
:       tya
@call:
.endif
        jsr do_rom_call

        lda RESULT              ; $CF08
        ldx #0
        rts

@fail:  lda #0
        ldx #0
        rts

; -----------------------------------------------------------------------------
; void rom_bmptext_segment(void)
; No arguments — reads all state from fixed addresses.
; Copies message text → buffer, calls SUBST + SEGMENT, handles stopping char.
; -----------------------------------------------------------------------------
_rom_bmptext_segment:
        ; --- Build source pointer: $22/$23 = MSG_PTR + MSG_OFFSET ---
        lda MSG_PTR_LO          ; $09CD
        clc
        adc MSG_OFFSET          ; $09CF
        sta ZP_TMP_LO
        lda MSG_PTR_HI          ; $09CE
        adc #0
        sta ZP_TMP_HI

        ; --- Copy loop: src[offset+i] → BMPTEXT_STR_BUF[i] ---
        ldy #0                  ; i = 0
@scopy: cpy #(BMPTEXT_STR_MAX - 1)
        beq @sdone              ; i == 47
        lda (ZP_TMP_LO),y      ; c = src[offset + i]
        beq @sdone              ; c == 0 → end
        cmp #$FF
        beq @sdone              ; c == 0xFF → wait marker
        cmp #$FE
        beq @sdone              ; c == 0xFE → newline
        ; Word-wrap check: space at i >= MSG_WRAP_COL with more text
        ; following.  MSG_WRAP_COL is GAME_TEXT_WRAP_COL (MI1: 25.  A game
        ; without auto wrap sets 40: its long lines are pre-broken by the
        ; converter, plan_loom_ega_v3.md M5.9), or $FF (never) for a message
        ; the converter laid out wide itself (romcall.h WIDE_TEXT_MARKER).
        cmp #$20
        bne @sstore             ; not space → store
        cpy MSG_WRAP_COL
        bcc @sstore             ; i < wrap column → store (too early to wrap)
        ; Peek at next char
        iny
        lda (ZP_TMP_LO),y
        dey                     ; restore Y = i
        beq @sdone              ; next == 0 → break at space
        cmp #$20
        beq @sstore             ; next == space → don't break yet
        ; next is non-space, non-null and i >= 25 → break at this space
        beq @sdone              ; (can't reach — fall through instead)
        bne @sdone              ; always taken
@sstore:
        sta BMPTEXT_STR_BUF,y
        iny
        bne @scopy              ; always taken (Y won't hit 256)

@sdone:
        ; Null-terminate buffer
        lda #0
        sta BMPTEXT_STR_BUF,y

        ; Save i and stopping char BEFORE rom_calls
        sty MSG_SAVED_I         ; $09D9
        lda (ZP_TMP_LO),y      ; re-read stopping char at current position
        sta MSG_SAVED_C         ; $3F8C

        ; --- rom_call SUBST: substitute 0x01 var escapes in buffer ---
        lda #BMPTEXT_FUNC_SUBST
        ldx #BANK_BMPTEXT
        jsr do_rom_call

        ; --- Set buffer address for SEGMENT ---
        lda #<BMPTEXT_STR_BUF
        sta PARAM_X_LO          ; $CF00
        lda #>BMPTEXT_STR_BUF
        sta PARAM_X_HI          ; $CF01

        ; --- Compute offsets for line: cx=0, cy=MSG_LINE_CY ---
        lda MSG_LINE_CY         ; $09D0
        ldx #0                  ; cx = 0 (centered)
        jsr bmptext_compute_offsets

        ; --- rom_call SEGMENT: render text to bitmap ---
.if GAME_UI_FONT
        ; Talk text in the proportional UI font (gfx/proptext.s
        ; _proptalk_impl: measures, places from MSG_ANCHOR, draws, and
        ; leaves BT_CX/BT_LEN as the fixed renderer does).
        lda #PROPTALK_FUNC
        ldx #BANK_ACTOR
.else
        lda #BMPTEXT_FUNC_SEGMENT
        ldx #BANK_BMPTEXT
.endif
        jsr do_rom_call

        ; --- Widen the page's text bounding box by the line just drawn ---
        ; The renderer centres each line independently and leaves its own
        ; BT_CX/BT_LEN in low RAM, so this is the exact glyph span — var
        ; escapes included, since BT_LEN counts their rendered digits.
        ; NOTE BT_CX is the draw CURSOR, bumped once per cell: it starts at
        ; (40 - BT_LEN) >> 1 and ends one past the last glyph.  So the line
        ; spans [BT_CX - BT_LEN, BT_CX) by the time we read it here.
        ; Accumulated across the page's lines (bmptext.c resets CL/CR to the
        ; empty box before the first call); gfx/objimg_draw.s then drops any
        ; object-image cell that lands inside it.  Per LINE, not per cell.
        lda BT_CX               ; right edge (exclusive)
        cmp MSG_GUARD_CR
        bcc :+                  ; end <= CR → right edge unchanged
        sta MSG_GUARD_CR
:       lda BT_CX               ; left edge
        sec
        sbc BT_LEN
        bcs :+                  ; centred start is never negative; clamp anyway
        lda #0
:       cmp MSG_GUARD_CL
        bcs :+                  ; start >= CL → left edge unchanged
        sta MSG_GUARD_CL
:
        ; --- Update MSG_OFFSET = original_offset + i ---
        lda MSG_OFFSET          ; (unchanged by ROM calls)
        clc
        adc MSG_SAVED_I         ; + i
        sta MSG_OFFSET

        ; --- Handle stopping character ---
        lda MSG_SAVED_C         ; $3F8C
        beq @end_msg            ; c == 0 → end of message
        cmp #$FF
        beq @wait_marker        ; c == 0xFF → wait marker

        ; c == 0xFE (newline) or 0x20 (space word-wrap) → advance to the next
        ; line if the current PAGE has room, else synthesize a page break.
        ;
        ; Page budget: MAX_MSG_ROWS (5) rows from MSG_PAGE_START — exactly the
        ; window bmptext_save() snapshots — plus a bottom-of-screen guard.
        ; When the budget is spent and text remains, report a wait marker
        ; WITHOUT consuming the stopping char: bmptext_tick's wait path then
        ; clears the shown lines, does its usual marker-skip (MSG_OFFSET+1 —
        ; which here consumes the space/$FE, landing on the next word),
        ; resets MSG_LINE_CY to the page start, and re-enters for the next
        ; page.  The OLD code compared the ABSOLUTE row against 3 and jumped
        ; to @end_msg — any message needing more than rows cy..3 silently
        ; lost its tail (part-2's longer narrator text).
        lda MSG_LINE_CY
        sec
        sbc MSG_PAGE_START      ; lines already used on this page - 1... i.e.
        cmp #(MSG_MAX_ROWS - 1) ; on the window's last row already?
        bcs @wait_marker        ; → synthetic page break (keep stopping char)
        lda MSG_LINE_CY
        cmp #(MSG_VIEW_ROWS - 1); never advance below the last screen row
        bcs @wait_marker

        ; Skip the stopping char
        inc MSG_OFFSET

        ; Advance to next line
        inc MSG_LINE_CY

        ; Recurse (tail call — saves hw stack depth)
        jmp _rom_bmptext_segment

@wait_marker:
        lda #1
        sta MSG_SEG_RESULT      ; $09D3 = 1 (hit wait marker)
        rts

@end_msg:
        lda #0
        sta MSG_SEG_RESULT      ; $09D3 = 0 (end of message)
        rts

; -----------------------------------------------------------------------------
; void rom_walk_start(u8 slot, int target_x, int target_y, int* actor_x, int* actor_y)
; actor_y in A/X | actor_x (popax) | target_y (popax) | target_x (popax) | slot (popa)
; Phase 1 of NPC walkbox-aware pathfinding: slot=0 is ego (only client today).
; -----------------------------------------------------------------------------
_rom_walk_start:
        ; actor_y pointer → dereference to $03E0/$03E1
        sta ZP_TMP_LO
        stx ZP_TMP_HI
        ldy #0
        lda (ZP_TMP_LO),y
        sta SAVED_ACTOR_Y_LO
        iny
        lda (ZP_TMP_LO),y
        sta SAVED_ACTOR_Y_HI

        ; actor_x pointer → dereference to $03DE/$03DF
        jsr popax
        sta ZP_TMP_LO
        stx ZP_TMP_HI
        ldy #0
        lda (ZP_TMP_LO),y
        sta SAVED_ACTOR_X_LO
        iny
        lda (ZP_TMP_LO),y
        sta SAVED_ACTOR_X_HI

        ; target_y → param_y
        jsr popax
        sta PARAM_Y_LO
        stx PARAM_Y_HI

        ; target_x → param_x
        jsr popax
        sta PARAM_X_LO
        stx PARAM_X_HI

        ; slot → PARAM_SLOT
        jsr popa
        sta PARAM_SLOT

        lda #WALK_FUNC_START
        ldx #BANK_SCROLL
        jmp do_rom_call

; -----------------------------------------------------------------------------
; u8 rom_walk_update(u8 slot, int* actor_x, int* actor_y)
; actor_y in A/X | actor_x (popax) | slot (popa)
; Reads *actor_x/*actor_y → params, calls ROM, writes back modified values.
; -----------------------------------------------------------------------------
_rom_walk_update:
        ; Save actor_y pointer
        sta ZP_TMP2_LO          ; $24
        stx ZP_TMP2_HI          ; $25

        ; Pop + save actor_x pointer
        jsr popax
        sta ZP_TMP_LO           ; $22
        stx ZP_TMP_HI           ; $23

        ; Pop slot → PARAM_SLOT
        jsr popa
        sta PARAM_SLOT

        ; Dereference *actor_x → $CF00/$CF01
        ldy #0
        lda (ZP_TMP_LO),y
        sta PARAM_X_LO
        iny
        lda (ZP_TMP_LO),y
        sta PARAM_X_HI

        ; Dereference *actor_y → $CF02/$CF03
        ldy #0
        lda (ZP_TMP2_LO),y
        sta PARAM_Y_LO
        iny
        lda (ZP_TMP2_LO),y
        sta PARAM_Y_HI

        lda #WALK_FUNC_UPDATE
        ldx #BANK_SCROLL
        jsr do_rom_call

        ; Write back *actor_x from $CF00/$CF01
        ; (ZP $22/$23 preserved across do_rom_call — ROM doesn't touch BASIC ZP)
        ldy #0
        lda PARAM_X_LO
        sta (ZP_TMP_LO),y
        iny
        lda PARAM_X_HI
        sta (ZP_TMP_LO),y

        ; Write back *actor_y from $CF02/$CF03
        ldy #0
        lda PARAM_Y_LO
        sta (ZP_TMP2_LO),y
        iny
        lda PARAM_Y_HI
        sta (ZP_TMP2_LO),y

        lda RESULT
        ldx #0
        rts

; -----------------------------------------------------------------------------
; void rom_walk_snap(int* x, int* y)          — AABB-clamp snap (WALK_FUNC_SNAP_AABB)
; u8   rom_walk_adjust_pos(int* x, int* y)    — ScummVM Actor::adjustActorPos
;
; y in A/X | x (popax).  Both read *x/*y into the ROM params, run one bank-8
; walk function, and write the results back — identical bodies that differ
; only in which function id they dispatch, so they share one (MAIN is measured
; in bytes; see docs/archive/plan_highram_reclaim.md).
;
; rom_walk_snap clamps to the nearest UNLOCKED box's bounding box; it is the
; NPC spawn snap and does not promise the result is inside the box's actual
; quad.  rom_walk_adjust_pos is the placement-time one: quad-faithful, and it
; returns the resulting box in A (NO_BOX only when the room has no walkdata),
; so a caller may rely on rom_walk_find_box hitting afterwards.
;
; ZP $22-$25 survive do_rom_call (ROM doesn't touch BASIC ZP), same as
; rom_walk_update.
; -----------------------------------------------------------------------------
_rom_walk_adjust_pos:
        ldy #WALK_FUNC_ADJUST_POS
        .byte $2C               ; BIT abs — swallows the next 2-byte LDY below
_rom_walk_snap:
        ldy #WALK_FUNC_SNAP_AABB
        sty walk_ptr_fnid
        ; Save y pointer
        sta ZP_TMP2_LO          ; $24
        stx ZP_TMP2_HI          ; $25
        ; Pop + save x pointer
        jsr popax
        sta ZP_TMP_LO           ; $22
        stx ZP_TMP_HI           ; $23

        ; Dereference *x → $CF00/$CF01
        ldy #0
        lda (ZP_TMP_LO),y
        sta PARAM_X_LO
        iny
        lda (ZP_TMP_LO),y
        sta PARAM_X_HI

        ; Dereference *y → $CF02/$CF03
        ldy #0
        lda (ZP_TMP2_LO),y
        sta PARAM_Y_LO
        iny
        lda (ZP_TMP2_LO),y
        sta PARAM_Y_HI

        lda walk_ptr_fnid
        ldx #BANK_SCROLL
        jsr do_rom_call

        ; Write back *x ← $CF00/$CF01
        ldy #0
        lda PARAM_X_LO
        sta (ZP_TMP_LO),y
        iny
        lda PARAM_X_HI
        sta (ZP_TMP_LO),y

        ; Write back *y ← $CF02/$CF03
        ldy #0
        lda PARAM_Y_LO
        sta (ZP_TMP2_LO),y
        iny
        lda PARAM_Y_HI
        sta (ZP_TMP2_LO),y

        lda RESULT              ; adjust_pos: the box.  snap: void, A ignored.
        ldx #0
        rts

walk_ptr_fnid: .byte 0


; =============================================================================
; Layer 4 — Name-copy infrastructure
; =============================================================================

; -----------------------------------------------------------------------------
; install_name_helper — copy name_helper_data to $1420 (64 bytes)
; Must be called with interrupts disabled (caller does SEI).  Reinstalled
; before every use: the install loop is tiny and needs no "installed?" flag.
; Clobbers: A, Y
; Preserves: X, $22-$25
;
; CRITICAL: must live in LOWCODE — writes $35 to $01.  See cc65-gotchas.md
; Gotcha 17.
; -----------------------------------------------------------------------------
.segment "LOWCODE"
install_name_helper:
        ; Save $01 to stack, set $01=$35 for RAM visibility
        lda $01
        pha
        lda #$35
        sta $01

        ldy #0
@cp:    lda name_helper_data,y
        sta NAME_HELPER_ADDR,y
        iny
        cpy #NAME_HELPER_SIZE
        bne @cp

        ; Restore $01
        pla
        sta $01
        rts

; -----------------------------------------------------------------------------
; rom_ensure_name_helper — public wrapper
; C: void rom_ensure_name_helper(void)
; I-flag transparent (PHP/PLP): callers like room_msg.s rrc invoke this
; INSIDE their own SEI window and then run the $1420 helper expecting
; interrupts to still be masked.  The old unconditional CLI here silently
; re-enabled IRQs, so the helper's rule-4 bank flip (maps the bundle bank
; without stamping the EF shadows) could be interrupted by the SID raster
; IRQ, whose epilogue restores banking FROM the shadows — unmapping the
; cart mid-copy and feeding RAM bytes into MSG_BUFFER (the intro "mangled
; dialogue line" bug; harmless before SID M1 armed the first
; IRQ source).  Never CLI inside a helper a SEI'd caller can nest.
; Stays in LOWCODE because it directly calls install_name_helper; while it
; does not write $01 itself, keeping it adjacent simplifies maintenance.
; -----------------------------------------------------------------------------
_rom_ensure_name_helper:
        php
        sei
        jsr install_name_helper
        plp
        rts

; ---- end of LOWCODE block ----
.segment "CODE"

; -----------------------------------------------------------------------------
; name_copy — copy bytes from ROM name bank to RAM
; C: void name_copy(u16 rom_offset, u8* dest, u8 count)
; count in A | dest on stack (popax) | rom_offset on stack (popax)
;
; Bank selection:
;   offset < $4000         → Bank 25
;   offset $4000-$7FFF     → Bank 1  (subtract $4000)
;   offset $8000-$BFFF     → Bank 44 (subtract $8000)
;   offset $C000-$FFFF     → Bank 45 (subtract $C000)
;
; Clobbers: A, X, Y
; Preserves: (nothing — but ZP $22-$25 are used only during the helper call)
; -----------------------------------------------------------------------------
_name_copy:
        ; count (last arg) in A
        sta $0274               ; NAME_PARAM count

        ; Pop dest pointer
        jsr popax
        sta $0272               ; dst_lo
        stx $0273               ; dst_hi

        ; Pop rom_offset
        jsr popax
        sta $0270               ; src_lo
        stx $0271               ; src_hi

        ; --- Install name helper (SEI for KERNAL workspace safety) ---
        ; php/sei ... plp, not sei ... cli — never CLI in a helper a SEI'd
        ; caller can nest ($80BB pattern; naked-CLI
        ; audit). Main-loop callers get their I=0 back unchanged.
        php
        sei
        jsr install_name_helper

        ; --- Bank selection based on src_hi ---
        ldx #$19                ; default Bank 25
        lda $0271               ; src_hi
        cmp #$C0
        bcc @nck2
        sbc #$C0                ; carry set from cmp
        sta $0271
        ldx #$2D                ; Bank 45
        bne @ncdo
@nck2:  cmp #$80
        bcc @nck1
        sbc #$80
        sta $0271
        ldx #$2C                ; Bank 44
        bne @ncdo
@nck1:  cmp #$40
        bcc @ncdo               ; keep Bank 25
        sbc #$40
        sta $0271
        ldx #$01                ; Bank 1
@ncdo:  stx NAME_HELPER_BANK_PATCH  ; patch bank byte at $143F

        jsr NAME_HELPER_ADDR    ; JSR $1420
        plp                     ; restore caller's I flag (was cli)
        rts


; =============================================================================
; rom_get_room_message — look up message from MS64 section of name bank
;
; C: const char* rom_get_room_message(u8 room_id, u8 msg_id)
; msg_id in A (rightmost param), room_id on cc65 stack (popax)
; Returns: pointer to MSG_BUFFER (A=$20, X=$CE) or NULL (A=X=0)
;
; Name bank layout:
;   0x0000: NM64 header + object names
;   ????:   Room table
;   ????:   MS64 section (messages for rooms with stripped bundles)
;   0xFFFE: 2-byte LE offset to MS64 section start (0 = none)
;
; MS64 section format:
;   Header (8 bytes): "MS64", version, room_count, reserved[2]
;   Room index (6 bytes/entry): room_id, msg_count, data_offset(u16), reserved(u16)
;   Per-room data: [msg_id(1), str_off(2)] × count, then string pool (PETSCII)
;
; Temps (bitmap padding, safe — not used concurrently):
;   $3F80/$3F81: accumulating absolute offset (ms64_base → data_base)
; ZP (safe during SEI with BASIC ROM out):
;   $FB/$FC: ROM indirect pointer
;   $22: room_id   $23: msg_id   $24: msg_count   $25: saved $01
; =============================================================================

; Place in LOWCODE so it lives below $A000. Code at $A000-$BFFF cannot
; enable 16K cart mode (ROMH overwrites RAM there). LOWCODE is placed
; right after STARTUP ($4033) by the linker, safely in the $4000-$9FFF range.
.segment "LOWCODE"

MSG_BUFFER_ADDR = $CE20
MSG_BUFFER_MAX  = 163           ; max string bytes (164 - 1 for null)

_rom_get_room_message:
        sta $23                 ; save msg_id
        ; BUG FIXED: this was `jsr popax` — but room_id is a u8,
        ; so the caller pushes ONE byte (pusha). popax popped two, raising
        ; the cc65 sp by +1 per call. This was the "+1 per cutscene end"
        ; sp drift (cutscene scripts' setObjectName messages are the main
        ; name-bank-fallback users); together with the obj_class.s
        ; -1-per-sentence leak it produced the slow baseline drift that
        ; livelocked long sessions.
        jsr popa
        sta $22                 ; save room_id

        ; php/sei ... plp (naked-CLI audit — see _name_copy)
        php
        sei
        lda $01
        sta $25                 ; save processor port
        lda #$37
        sta $01                 ; LORAM+HIRAM for ROM visibility

        ; --- Read MS64 pointer from bank tail (offset 0x3FFE → Bank 25 ROMH) ---
        ; The name bank is Bank 25 (16 KB); the MS64 pointer is its last word.
        lda #25
        sta $DE00
        lda #$07
        sta $DE02               ; 16K mode
        lda $BFFE
        sta $3F80               ; ms64_off_lo
        lda $BFFF
        sta $3F81               ; ms64_off_hi
        ora $3F80
        beq @nf                 ; pointer=0 → no messages section

        ; --- Bank-switch to MS64 header, read room_count, scan index ---
        lda $3F80
        sta $FB
        lda $3F81
        jsr @banksel            ; $DE00=bank, $FC=ROM hi

        ; room_count at header byte 5
        ldy #5
        lda ($FB),y
        beq @nf
        tax                     ; X = room_count

        ; Skip 8-byte header → room index
        clc
        lda $FB
        adc #8
        sta $FB
        bcc @rscan
        inc $FC

        ; Scan room index (6 bytes per entry)
@rscan:
        ldy #0
        lda ($FB),y             ; room_id
        cmp $22
        beq @rfound
        clc
        lda $FB
        adc #6
        sta $FB
        bcc :+
        inc $FC
:       dex
        bne @rscan
        ; fall through → not found

@nf:    lda #$04
        sta $DE02               ; cart off
        lda $25
        sta $01
        plp                     ; restore caller's I flag (was cli)
        lda #0
        tax
        rts

@rfound:
        ; Read msg_count (byte 1) and data_offset (bytes 2-3)
        ldy #1
        lda ($FB),y             ; msg_count
        beq @nf
        sta $24
        iny
        lda ($FB),y             ; data_off_lo
        tax
        iny
        lda ($FB),y             ; data_off_hi

        ; data_base = ms64_base + data_offset
        pha                     ; save data_off_hi
        clc
        txa                     ; A = data_off_lo
        adc $3F80
        sta $3F80               ; data_base_lo
        sta $FB
        pla
        adc $3F81
        sta $3F81               ; data_base_hi
        jsr @banksel

        ; --- Scan message index (3 bytes per entry) ---
@mscan:
        ldy #0
        lda ($FB),y             ; msg_id
        cmp $23
        beq @mfound
        clc
        lda $FB
        adc #3
        sta $FB
        bcc :+
        inc $FC
:       dec $24
        bne @mscan
        beq @nf                 ; not found (always taken)

@mfound:
        ; Read string offset (bytes 1-2)
        ldy #1
        lda ($FB),y             ; str_off_lo
        tax
        iny
        lda ($FB),y             ; str_off_hi

        ; string_addr = data_base + str_offset
        pha
        clc
        txa
        adc $3F80
        sta $FB
        pla
        adc $3F81
        jsr @banksel

        ; --- Copy string to MSG_BUFFER (null-terminated, max 163 chars) ---
        ldx #0                  ; output index
        ldy #0                  ; source index
@scpy:  lda ($FB),y
        sta MSG_BUFFER_ADDR,x
        beq @ok                 ; null terminator → done
        inx
        cpx #MSG_BUFFER_MAX
        beq @trunc
        iny
        bne @scpy
        inc $FC                 ; Y wrapped → next ROM page
        bne @scpy               ; always taken (ROM hi never 0)

@trunc: lda #0
        sta MSG_BUFFER_ADDR,x   ; force null terminator

@ok:    lda #$04
        sta $DE02               ; cart off
        lda $25
        sta $01
        plp                     ; restore caller's I flag (was cli)
        lda #<MSG_BUFFER_ADDR
        ldx #>MSG_BUFFER_ADDR
        rts

; --- Bank selection for 64KB name bank offset ---
; Input: A = abs_offset_hi (bits 15-14 select bank)
;        $FB = abs_offset_lo (already set)
; Output: $DE00 = EasyFlash bank, $FC = ROM address hi byte
; The name_helper ORs hi with $80, but for direct reads we need the full
; ROM address: ($80 | (offset_hi & $3F)) as the pointer hi byte.
@banksel:
        pha
        lsr                     ; shift bits 15-14 → bits 1-0
        lsr
        lsr
        lsr
        lsr
        lsr
        tax
        lda @btbl,x
        sta $DE00
        lda #$07
        sta $DE02               ; ensure 16K mode
        pla
        and #$3F
        ora #$80
        sta $FC
        rts
; Name bank fits in Bank 25 (16KB). All four entries point at Bank 25 so an
; out-of-range offset (would mean a corrupt MS64/CL64 header) reads bank 25
; data instead of unrelated room content in banks 1/44/45.
@btbl:  .byte 25, 25, 25, 25

; =============================================================================
; eval_classofis — evaluate pending classOfIs request
; C: void eval_classofis(void)
;
; Reads class table from name bank, evaluates class bytes with AND semantics.
; ScummVM ref: o5_ifClassOfIs — all conditions must match for result=1.
;
; Comm area (romcall.h VM_CLASSOFIS_*):
;   $185E: obj_id lo, $185F: obj_id hi
;   $1860: class byte count (1-5)
;   $1861-$1865: class bytes (bit 7 = polarity)
;   $1866: result (0xFF=pending, 0=false, 1=true)
;
; Temps: $3F80-$3F83 (class data from ROM), $3F84/$3F85 (addr scratch)
; ZP: $22 (loop index), $23 (saved $01), $FB/$FC (ROM pointer)
; =============================================================================

COI_OBJ_LO   = $185E            ; romcall.h VM_CLASSOFIS_OBJ_LO
COI_OBJ_HI   = $185F
COI_COUNT     = $1860
COI_CLASSES   = $1861
COI_RESULT    = $1866
; Sentence-preposition overlay delta for THIS request (4 bits, 0 = none).
; Latched at entry — before the pool-id remap rewrites COI_OBJ_LO/HI — and
; spent after the ROM read; call-local, never live across calls.
COI_PREP_DELTA = $1867
; The 4 class-data bytes eval_classofis stages from ROM ($3F80-$3F83); the
; evaluation loop below indexes them as COI_CLASSDATA,x.
COI_CLASSDATA  = $3F80

.export _eval_classofis

_eval_classofis:
        ; Check if request pending
        lda COI_RESULT
        cmp #$FF
        beq :+
        rts                     ; not pending → nothing to do
:
        ; Read count — if 0, result=0
        lda COI_COUNT
        bne :+
        jmp @coi_fail
:
.if PREP_OVERLAY_COUNT > 0
        ; --- sentence-preposition overlay lookup -------------------------
        ; SCUMM classes 1..4 are the tier SC_008 walks to decide whether
        ; "Use <obj>" is a complete sentence; class_table.bin carries the
        ; STATIC answer (and its SCUMM64 25..28 promotions) but eight MI1
        ; objects have the tier granted or cleared at RUNTIME — the galley's
        ; four red herrings, the ghost captain's compass, the spyglass that
        ; becomes a lens, the cake that becomes a file, the rubber chicken.
        ; Those grants live as a 4-bit DELTA per object in Var[] (see
        ; game_limits.inc PREP_OVERLAY_*, scumm2mi64/prep_overlay.py), XORed
        ; over the ROM bits below.
        ;
        ; The scan runs HERE, at entry, for two reasons: the pool-id remap
        ; further down REWRITES COI_OBJ_LO/HI in place (a pool id is rebased
        ; onto a compact row, which for a small CLASS_ROWS_COMPACT could
        ; alias a real overlay id), and the delta must be read while the
        ; normal memory map is up — the ROM block below runs at $01=$37.
        ; Var[] at $CC20 is plain RAM either way, but keeping the read on
        ; this side of the php/sei keeps the ROM stretch a pure ROM stretch.
        lda #0
        sta COI_PREP_DELTA
        lda COI_OBJ_HI
        bne @coi_no_prep                ; overlay ids are compact (1..255)
        ldx #(PREP_OVERLAY_COUNT - 1)
        lda COI_OBJ_LO
@coi_prep_scan:
        cmp @coi_prep_ids,x
        beq @coi_prep_hit
        dex
        bpl @coi_prep_scan
        bmi @coi_no_prep                ; always (X wrapped to $FF)
@coi_prep_hit:
        ; slot X → byte PREP_OVERLAY_ADDR + (X>>1), nibble (X&1):
        ; two slots per byte, low nibble first, so the flat byte run matches
        ; the Var[] cells the converter writes (hence "globals must be
        ; contiguous" in gen_game_limits.py).
        txa
        lsr                             ; A = X>>1 (byte), C = X&1 (nibble)
        tay
        lda PREP_OVERLAY_ADDR,y
        bcc @coi_prep_lo
        lsr
        lsr
        lsr
        lsr
@coi_prep_lo:
        and #$0F
        sta COI_PREP_DELTA
@coi_no_prep:
.endif

        ; PHP/SEI ... PLP, NOT sei ... cli (the $80BB pattern — "never CLI
        ; inside a helper a SEI'd caller can nest", see the name-helper
        ; comment above install_name_helper).  This function runs in TWO
        ; contexts: the main loop (I=0, cli harmless) AND mid-VM-tick via
        ; the $CEE9 COIWRAP trampoline (vm_slot_helpers.s inline classOfIs
        ; resolve).  The tick is a SEI'd stretch: a naked cli here left
        ; I=0 for the REST of the tick, so the raster IRQ could fire inside
        ; a later shadow-blind $1D00 Bank-18 flip (SETSTATE etc.) — its
        ; epilogue restores Bank 17 from the EF shadows, unmapping the
        ; running Bank-18 code → runaway execution → the $80BB KIL JAM
        ; (walked-in bar entries, roaming-pirate population,
        ; frozen-image forensics: IRQ frame P=$02 at persist_find $A06E).
        php                     ; preserve caller's I flag
        sei
        lda $01
        sta $23                 ; save processor port
        lda #$37
        sta $01                 ; LORAM+HIRAM for ROM visibility

.if GAME_CL24_CLASSOFIS
        ; --- class 24 from the global class-24 store ----------------------
        ; ScummVM's getClass reads the live _classData; the ROM class table
        ; read below is the STATIC one.  For an object the class-24 store
        ; (gfx/conv_class24.s) holds a runtime value for, answer every
        ; class-24 condition here: a met one is zeroed (the loop skips class
        ; 0), an unmet one fails the request (AND semantics).  Loom's pond
        ; (room 47) asks whether the universe holes are healed this way.
        ; Runs before the pool-id remap rewrites COI_OBJ_LO/HI: the store
        ; holds runtime ids.  Table ABI (conv_class24.s): Bank 18 ROMH,
        ; count $A980, ids_lo $A981, ids_hi $A981+CL24_MAX; bitmaps CL24_VALID
        ; $1D20 / CL24_VAL $1D33 (bit k&7 of byte k>>3).
        lda #18
        sta $DE00
        lda #$07
        sta $DE02               ; 16K mode: Bank 18 ROMH at $A000
        ldx $A980               ; count
        beq @c24_done
@c24_scan:
        dex
        lda $A981,x
        cmp COI_OBJ_LO
        bne @c24_next
        lda $A981+152,x         ; CL24_MAX
        cmp COI_OBJ_HI
        beq @c24_hit
@c24_next:
        txa
        bne @c24_scan
        beq @c24_done
@c24_hit:
        txa
        and #7
        tay
        lda #1
        cpy #0
        beq :++
:       asl a
        dey
        bne :-
:       sta $3F84               ; slot bit mask (scratch, reused below)
        txa
        lsr
        lsr
        lsr
        tax                     ; bitmap byte
        lda $1D20,x             ; CL24_VALID: changed at runtime?
        and $3F84
        beq @c24_done           ; no: the static class stands
        lda $1D33,x             ; CL24_VAL: 1 = untouchable
        and $3F84
        beq :+
        lda #$80
:       sta $3F85               ; $80 = has class 24, 0 = has not
        ldx #0
@c24_cls:
        cpx COI_COUNT
        beq @c24_done
        lda COI_CLASSES,x
        and #$7F
        cmp #24
        bne @c24_cnext
        lda COI_CLASSES,x
        and #$80                ; $80 = "is set" check
        cmp $3F85
        beq :+
        jmp @coi_fail_restore   ; condition unmet: the request is false
:       lda #0
        sta COI_CLASSES,x       ; condition met: skipped by the loop
@c24_cnext:
        inx
        bne @c24_cls            ; always (count <= 5)
@c24_done:
.endif

        ; Read CL64 offset from Bank 25 ROMH tail (offset 0x3FFC).
        ; Was Bank 45 before the name bank shrank to 16KB; see MS64 read above.
        lda #25
        sta $DE00
        lda #$07
        sta $DE02               ; 16K mode
        lda $BFFC
        sta $3F84               ; cl64_off_lo
        lda $BFFD
        sta $3F85               ; cl64_off_hi
        ora $3F84
        bne :+
        jmp @coi_fail_restore   ; offset=0 → no class table
:
        ; --- Pool-id remap -------------------------------------------------
        ; class_table.bin is a compact block of CLASS_ROWS_COMPACT rows indexed
        ; by (id-1), followed by a pool block for the CLASS_POOL_BASE+scumm_id
        ; ids gen_object_defs_wholegame gives non-stateful objects.  A pool id
        ; is ~40000, so without this it indexed far off the end of the table
        ; and read whatever the name bank held there — "no classes at all" for
        ; all 176 pool objects.  That is what disabled script 2's class
        ; branches on the island-map edge exits (class 10 = walk to the click
        ; point) and sent the ego to their (0,0) walk point instead.
        ;
        ; Row = CLASS_ROWS_COMPACT + (id - CLASS_POOL_BASE), reached by
        ; rewriting the id to CLASS_ROWS_COMPACT+1 + delta so the (id-1)*4
        ; below lands on it.  CLASS_POOL_ROWS is a power of two, so "delta is
        ; in range" is just "the subtraction's high byte came out 0" — which
        ; also rejects ids BELOW the pool base (they borrow, leaving $FF).
        sec
        lda COI_OBJ_LO
        sbc #<CLASS_POOL_BASE
        tax                     ; X = delta lo
        lda COI_OBJ_HI
        sbc #>CLASS_POOL_BASE
        bne @coi_notpool        ; hi != 0 → below the pool base, or past it
        txa
        clc
        adc #<(CLASS_ROWS_COMPACT + 1)
        sta COI_OBJ_LO
        lda #0
        adc #>(CLASS_ROWS_COMPACT + 1)
        sta COI_OBJ_HI
@coi_notpool:
        .assert CLASS_POOL_ROWS = 256, error, "pool bound check assumes 256 rows"

        ; Compute address: cl64_offset + (obj_id - 1) * 4
        ; Step 1: obj_id - 1 (16-bit)
        sec
        lda COI_OBJ_LO
        sbc #1
        tax                     ; X = (obj_id-1) lo
        lda COI_OBJ_HI
        sbc #0
        tay                     ; Y = (obj_id-1) hi

        ; Step 2: * 4 via two left shifts
        txa
        asl a
        tax
        tya
        rol a
        tay                     ; Y:X = (obj_id-1)*2
        txa
        asl a
        tax
        tya
        rol a
        tay                     ; Y:X = (obj_id-1)*4

        ; Step 3: add cl64_offset
        clc
        txa
        adc $3F84
        sta $FB                 ; addr lo
        tya
        adc $3F85               ; A = addr hi

        ; Bank selection (same logic as rom_get_room_message @banksel)
        ; bits 15-14 of offset → bank index
        pha
        lsr
        lsr
        lsr
        lsr
        lsr
        lsr
        tax
        lda @coi_btbl,x
        sta $DE00
        lda #$07
        sta $DE02               ; 16K mode
        pla
        and #$3F
        ora #$80
        sta $FC                 ; ROM ptr hi = $80 | (offset_hi & $3F)

        ; Read 4 bytes of class data → $3F80-$3F83
        ldy #0
        lda ($FB),y
        sta $3F80
        iny
        lda ($FB),y
        sta $3F81
        iny
        lda ($FB),y
        sta $3F82
        iny
        lda ($FB),y
        sta $3F83

        ; Cart off — class data is now in RAM
        lda #$04
        sta $DE02

        ; Restore processor port (done with ROM reads)
        lda $23
        sta $01
        plp                     ; restore caller's I flag (was cli — see entry)

.if PREP_OVERLAY_COUNT > 0
        ; Apply the preposition delta latched at entry: live = static XOR
        ; delta, over BOTH copies of the tier — the raw SCUMM classes 1..4
        ; (byte 0, low nibble; fixed by the dialect) and the SCUMM64 promotions
        ; CLASS_REMAP actually queries, located by the generated
        ; PREP_OVERLAY_SYN_OFF/SHIFT (gen_game_limits.py refuses to emit them
        ; unless those four classes are contiguous and nibble-aligned).
        ; The delta's high nibble is zero, so each eor leaves every other
        ; class bit in the byte untouched.  Delta 0 — the boot state, and the
        ; state of every savegame written before this existed — is a no-op,
        ; which is the whole point of storing a difference and not a value.
        lda COI_PREP_DELTA
        beq @coi_prep_done
.if PREP_OVERLAY_SYN_SHIFT <> 0
        asl
        asl
        asl
        asl
        pha                     ; promotions live in the byte's HIGH nibble
        lda COI_PREP_DELTA
.endif
        eor COI_CLASSDATA
        sta COI_CLASSDATA       ; SCUMM classes 1..4
.if PREP_OVERLAY_SYN_SHIFT <> 0
        pla
.else
        lda COI_PREP_DELTA
.endif
        eor COI_CLASSDATA + PREP_OVERLAY_SYN_OFF
        sta COI_CLASSDATA + PREP_OVERLAY_SYN_OFF
@coi_prep_done:
.endif

        ; Evaluate: AND semantics — all conditions must match for result=1.
        ; ScummVM: cond starts true, any mismatch sets false.
        lda #0
        sta $22                 ; loop index

@coi_loop:
        ldx $22
        cpx COI_COUNT
        beq @coi_pass           ; processed all → all matched

        ; Read class byte, save for polarity check
        lda COI_CLASSES,x
        sta $3F84               ; save cls

        ; bit_index = (cls & 0x7F) - 1; valid range 1-32
        and #$7F
        beq @coi_cls_next       ; cls & 0x7F == 0 → skip invalid
        cmp #33
        bcs @coi_cls_next       ; cls & 0x7F > 32 → skip out of range
        sec
        sbc #1                  ; A = bit_index (0-31)

        ; byte_idx = bit_index >> 3, bit_pos = bit_index & 7
        pha                     ; save bit_index
        lsr
        lsr
        lsr
        tax                     ; X = byte_idx (0-3)
        pla
        and #$07
        tay                     ; Y = bit_pos (0-7)

        ; Build mask: 1 << bit_pos
        lda #1
        cpy #0
        beq @coi_test
@coi_shift:
        asl a
        dey
        bne @coi_shift
@coi_test:
        ; A = mask, X = byte_idx
        and $3F80,x             ; test bit in class data
        beq @coi_bit_clear

        ; Bit IS set in class data
        ; Polarity: bit 7 set → "is set" check → pass
        ;           bit 7 clear → "not set" check → fail
        lda $3F84
        bmi @coi_cls_next       ; is-set check, bit present → pass
        bpl @coi_cond_fail      ; not-set check, bit present → fail

@coi_bit_clear:
        ; Bit NOT set in class data
        ; Polarity: bit 7 set → "is set" check → fail
        ;           bit 7 clear → "not set" check → pass
        lda $3F84
        bmi @coi_cond_fail      ; is-set check, bit absent → fail
        ; bpl → not-set check, bit absent → pass (fall through)

@coi_cls_next:
        inc $22
        jmp @coi_loop

@coi_pass:
        lda #1
        sta COI_RESULT
        rts

@coi_cond_fail:
        lda #0
        sta COI_RESULT
        rts

@coi_fail_restore:
        lda #$04
        sta $DE02               ; cart off
        lda $23
        sta $01
        plp                     ; restore caller's I flag (was cli — see entry)
@coi_fail:
        lda #0
        sta COI_RESULT
        rts

@coi_btbl:
        ; Same shape as @btbl — name bank fits in Bank 25, other entries are
        ; harmless aliases.
        .byte 25, 25, 25, 25

.if PREP_OVERLAY_COUNT > 0
; SCUMM64 object id owning each preposition-overlay slot, generated from the
; whole-game setClass scan (scumm2mi64/prep_overlay.py → game_limits.inc).
; Lives in LOWCODE next to its only reader, and below $8000 so it stays
; visible whatever the cart is doing.
@coi_prep_ids:
        GAME_PREP_OVERLAY_IDS
.endif

.segment "CODE"          ; return to normal CODE segment

; =============================================================================
; Import pusha/pushax for rom_bmptext_centered's call to rom_bmptext_string
; =============================================================================
.import pusha, pushax

; =============================================================================
; Room-load module wrappers (Bank 18 ROML, shared with bmptext)
; =============================================================================

; -----------------------------------------------------------------------------
; void __fastcall__ rom_zx0_decode_raw(const u8* src, u8* dst)
; Mask-compression spike: decode a ZX0 stream (src, already staged in RAM) into
; dst, via Bank 18's zx0_decompress_raw. Both src/dst are low RAM, so no bank
; juggling — just preset zx0_src ($51/52) / zx0_dst ($53/54) and dispatch.
; fastcall: dst (rightmost) in A/X; src popped via popax.
; -----------------------------------------------------------------------------
_rom_zx0_decode_raw:
        sta $53                 ; zx0_dst lo
        stx $54                 ; zx0_dst hi
        jsr popax               ; src → A/X
        sta $51                 ; zx0_src lo
        stx $52                 ; zx0_src hi
        lda #ROOMLOAD_FUNC_ZX0_RAW
        ldx #BANK_BMPTEXT
        jmp do_rom_call         ; tail-call (its RTS returns to our caller)

; -----------------------------------------------------------------------------
; u8 rom_load_room_bundle(u8 bank, u8 flags, u8 mask_offset_hi)
; Phase C: load_room_bundle body on Bank 18.  cc65 convention:
; mask_offset_hi (rightmost) in A; flags, bank on the cc65 stack (popa LIFO).
; Stages PARAM_A=bank, PARAM_B=flags, PARAM_C=mask_offset_hi.
; Returns 1 on success, 0 on bad bundle magic.
; -----------------------------------------------------------------------------
_rom_load_room_bundle:
        sta PARAM_C             ; mask_offset_hi → $CF06
        jsr popa                ; flags
        sta PARAM_B             ; → $CF05
        jsr popa                ; bank
        sta PARAM_A             ; → $CF04
        lda #ROOMLOAD_FUNC_LOAD_BUNDLE
        ldx #BANK_BMPTEXT
        jsr do_rom_call
        lda RESULT
        ldx #0
        rts

; -----------------------------------------------------------------------------
; void rom_conv_draw_arrow(u8 row, u8 col, u8 direction, u8 color)
; cc65 convention: color in A; direction, col, row on cc65 stack (popa LIFO).
; Stages PARAM_A=row, PARAM_B=col, PARAM_C=direction, PARAM_E=color and
; invokes CONV_FUNC_DRAW_ARROW (Bank 18).
; -----------------------------------------------------------------------------
_rom_conv_draw_arrow:
        sta PARAM_E             ; color (rightmost arg, in A)
        jsr popa                ; direction
        sta PARAM_C
        jsr popa                ; col
        sta PARAM_B
        jsr popa                ; row
        sta PARAM_A
        lda #CONV_FUNC_DRAW_ARROW
        ldx #BANK_BMPTEXT
        jmp do_rom_call

; -----------------------------------------------------------------------------
; void rom_conv_recolor_option(u8 option_idx, u8 color)
; cc65 convention: color in A; option_idx on cc65 stack (popa).
; Stages PARAM_A=option_idx, PARAM_E=color and invokes
; CONV_FUNC_RECOLOR_OPTION (Bank 18). Void return → tail-call do_rom_call.
; -----------------------------------------------------------------------------
_rom_conv_recolor_option:
        sta PARAM_E             ; color (rightmost arg, in A)
        jsr popa                ; option_idx
        sta PARAM_A
        lda #CONV_FUNC_RECOLOR_OPTION
        ldx #BANK_BMPTEXT
        jmp do_rom_call

; -----------------------------------------------------------------------------
; void rom_persist_inject(void)
; Room-entry persistent ext-state re-seed: replays setState for every
; allowlisted id >= 58 object with non-zero persisted state present in the
; new room (gfx/conv_persist.s, CONV_FUNC_PERSIST_INJECT on Bank 18).
; Called by game_change_room.s right after _obj_seed_untouchable.
; -----------------------------------------------------------------------------
.export _rom_persist_inject
_rom_persist_inject:
        lda #CONV_FUNC_PERSIST_INJECT
        ldx #BANK_BMPTEXT
        jmp do_rom_call

; -----------------------------------------------------------------------------
; void rom_conv_fetch_global(u8 msg_id)
; Stages PARAM_E=msg_id, re-stamps the refill trampolines ($031C + $0380), then
; invokes CONV_FUNC_FETCH_GLOBAL (Bank 18).  The bank impl reads DLG_SOURCE_*
; ($1DA8-$1DAA, fixed RAM) plus msg_id, batch-reads the global-script message
; from ROM via the $0380 refill wrapper, and writes the string to MSG_BUFFER
; ($CE20).  Re-stamping the refill here (not in the bank) keeps the impl
; callback-free — the bank can't reach _rom_reinstall_refill (shadowed MAIN).
; -----------------------------------------------------------------------------
_rom_conv_fetch_global:
        sta PARAM_E             ; msg_id (in A) → $CF0A
        jsr _rom_reinstall_refill   ; re-stamp $031C + $0380 (refill_from_ram)
        lda #CONV_FUNC_FETCH_GLOBAL
        ldx #BANK_BMPTEXT
        jmp do_rom_call         ; tail-call; its RTS returns to the C caller

; -----------------------------------------------------------------------------
; u8 rom_load_view(u8 view_param, u8 bank, u8 flags, u8 view_offset_hi,
;                  u8 fullscreen)
;
; cc65 calling convention with 5 u8 args:
;   arg 5 (fullscreen)   in A
;   arg 4 (view_offset_hi) on cc65 stack (popa)
;   arg 3 (flags)         on cc65 stack (popa)
;   arg 2 (bank)          on cc65 stack (popa)
;   arg 1 (view_param)    on cc65 stack (popa)
; Returns view_bgcolor in A (X=0 for u8 return).
;
; Stages params into the ROM param block at $CF00 and invokes
; ROOMLOAD_FUNC_LOAD_VIEW (Bank 18). The impl reads PARAM_A..PARAM_E and
; writes view_bgcolor to RESULT.
; -----------------------------------------------------------------------------
_rom_load_view:
        sta PARAM_E             ; fullscreen → $CF0A
        jsr popa                ; view_offset_hi
        sta PARAM_C             ; → $CF06
        jsr popa                ; flags
        sta PARAM_B             ; → $CF05
        jsr popa                ; bank
        sta PARAM_A             ; → $CF04
        jsr popa                ; view_param
        sta PARAM_X_LO          ; → $CF00
        lda #ROOMLOAD_FUNC_LOAD_VIEW
        ldx #BANK_BMPTEXT
        jsr do_rom_call
        lda RESULT
        ldx #0
        rts
