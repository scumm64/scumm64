; SCUMM64 — persistent ext-state overlay for object ids >= 58, Bank 18 ROMH.
; ============================================================
; Original SCUMM keeps
; _objectStateTable global and permanent for every object; SCUMM64's tier-3
; store (linear ext_state table) is wiped on every room change
; (game_change_room.s `sta $1ECF`), so story state on high-id objects
; (the mansion hole 885/886, every id>=58 door) was lost on room exit.
;
; This module adds a persistent overlay for the subset that is ever
; GETSTATE-read (converter-emitted allowlist, ~25 objects today):
;
;   persist table  — sorted id allowlist, PATCHED INTO THIS BANK'S IMAGE
;                    at cart-assembly time by build_crt.py (the engine
;                    build leaves count=0 → all hooks no-op).
;   PERSIST_VAL    — one state byte per allowlist slot at $1970-$199F
;                    (RAM carved from the str29_buf tail, inside
;                    engine_state_save Window 2 → room-load sweep-safe;
;                    saveload.s region 4; obj_init() zeroes it at boot;
;                    NOT touched on room change — that is the point).
;
; Three entry points:
;   persist_set_hook          — called at _conv_set_state_impl entry
;                               (Bank 18, cart-on): captures every visible
;                               setState on an allowlisted id.
;   _conv_persist_get_impl    — CONV_FUNC_PERSIST_GET ($5C), called via
;                               the $1D00 trampoline from the Bank-17
;                               GETSTATE/GETSTATE_VAR handlers right after
;                               they stage the query: on allowlist hit it
;                               writes VM_GETSTATE_RESULT (0..15, never
;                               $FF) so the waiting slot releases without
;                               the game loop's transient-table servicer;
;                               on miss the query stays pending as before.
;   _conv_persist_inject_impl — CONV_FUNC_PERSIST_INJECT ($5D), called via
;                               do_rom_call from game_change_room.s right
;                               after obj_seed_untouchable (object list
;                               valid, entry script not yet run, initial
;                               objimg draw still ahead): replays a
;                               synchronous setState for every allowlisted
;                               object with non-zero persisted state that
;                               exists in the NEW room, so the transient
;                               table + objimg machinery redraw it — the
;                               SCUMM64 equivalent of SCUMM drawing object
;                               images straight from its global table.
;
; Lives in the PERSIST segment = Bank 18 ROMH first page(s), $A000-$A1FF
; (gfx/bmptextcode.cfg ROMH18).  Bank-18 code always runs in the cart-on
; 16K environment ($0200 / $1D00 trampolines), so ROMH is mapped and this
; code + table are addressable alongside the ROML module.  build_crt.py
; seeds the page into the ROMH scavenge allocator (bottom of bank-18 ROMH,
; so orphan bundles pack page-aligned above it) — see "persist page" there.
;
; TABLE LAYOUT IS ABI: _persist_count at $A000 (file offset 8192 of
; bmptext_rom.bin), ids_lo at $A001, ids_hi at $A031.  build_crt.py
; patches these offsets — keep in lockstep (PERSIST_* constants there).
;
; Scratch discipline (same as conv_untouch.s / conv_set_state.s — free ZP
; from Bank 18's view; conv_set_state's SS_PTR/SS_TMP only go live AFTER
; the entry hook returns):
;   $F7/$F8  persist_find target id / room_has_obj scan pointer
;   $F9      persist_find high bound
; No new RAM scratch bytes: targets are read from the already-staged
; SETSTATE/GETSTATE comm bytes ($02F1/2, $02F4/5).
; ============================================================

.export _conv_persist_get_impl
.export _conv_persist_inject_impl
.export persist_set_hook
.import _conv_set_state_impl

PF_TLO = $F7                    ; persist_find: target id lo
PF_THI = $F8                    ; persist_find: target id hi
PF_BHI = $F9                    ; persist_find: high bound (exclusive)
ZP_PTR_LO = $F7                 ; room_has_obj: scan pointer (disjoint use —
ZP_PTR_HI = $F8                 ;   never live at the same time as PF_T*)

VM_SS_OBJ_LO       = $02F1      ; SETSTATE comm (vm_fetch.s _vm_op_setstate)
VM_SS_OBJ_HI       = $02F2
VM_SS_VALUE        = $02F3
VM_GETSTATE_OBJ_LO = $02F4      ; GETSTATE query comm (romcall.h)
VM_GETSTATE_OBJ_HI = $02F5
VM_GETSTATE_RESULT = $02F6
CURRENT_ROOM_OBJECTS_LO = $CF18
CURRENT_ROOM_OBJECTS_HI = $CF19
PERSIST_VAL   = $1970           ; 48 B RAM (romcall.h PERSIST_VAL_BASE)
N_PERSIST_MAX = 48
; Unified obj_state table (object-model migration): {u8 state, u8 owner} stride 2
; at $1DF4.  state of obj N = $1DF4 + N*2; N*2 can reach 470 so it splits on
; bit 8: ids with N*2 < 256 use $1DF4,X, ids with N*2 >= 256 use $1EF4,X.
OBJ_STATE_BASE    = $1DF4       ; matches gfx/conv_set_state.s (same table)
OBJ_STATE_BASE_HI = $1EF4       ; $1DF4 + 256 (for id*2 >= 256)
.include "game_limits.inc"
; MAX_OBJECTS from game_limits.inc (generated)

.segment "PERSIST"

; ---- allowlist table (ABI: first bytes of the segment, see header) ----
_persist_count:  .byte 0
_persist_ids_lo: .res N_PERSIST_MAX, 0
_persist_ids_hi: .res N_PERSIST_MAX, 0

; ---- persist_find: binary-search the sorted allowlist ----
; in:  PF_TLO/PF_THI = target id
; out: C=1 + Y=slot index on hit; C=0 on miss.  Clobbers A, X, PF_BHI.
persist_find:
        ldx #0                  ; lo bound
        lda _persist_count
        sta PF_BHI              ; hi bound (exclusive)
@pf_loop:
        cpx PF_BHI
        bcs @pf_miss            ; lo >= hi → not present
        txa
        clc
        adc PF_BHI
        lsr                     ; mid = (lo+hi)/2  (< 96, carry-free)
        tay
        lda _persist_ids_hi,y
        cmp PF_THI
        bne @pf_order
        lda _persist_ids_lo,y
        cmp PF_TLO
        beq @pf_hit
@pf_order:                      ; C=1 → table[mid] > target → search left
        bcs @pf_left
        iny                     ; table[mid] < target → lo = mid+1
        tya
        tax
        jmp @pf_loop
@pf_left:
        sty PF_BHI              ; hi = mid
        jmp @pf_loop
@pf_miss:
        clc
        rts
@pf_hit:
        sec
        rts

; ---- setState capture hook ----
; Called at _conv_set_state_impl entry, BEFORE its `ora #$80` dirty mark,
; so VM_SS_VALUE is the clean script value (< $FE; the untouchable
; sentinels branch to conv_untouch.s and never reach here).  drawObject
; tail-calls pass 1|$40 (positioned) — the $0F mask strips engine bits, so
; the overlay stores pure SCUMM state.  Positioned semantics stay
; room-local by design.
persist_set_hook:
        lda VM_SS_OBJ_HI
        sta PF_THI
        bne @sh_go              ; id >= 256 → may be listed
        lda VM_SS_OBJ_LO
        cmp #MAX_OBJECTS
        bcc @sh_out             ; id < 58 → core/ext tiers, never listed
@sh_go: lda VM_SS_OBJ_LO
        sta PF_TLO
        jsr persist_find
        bcc @sh_out
        lda VM_SS_VALUE
        and #$0F
        sta PERSIST_VAL,y
@sh_out:
        rts

; ---- CONV_FUNC_PERSIST_GET ($5C) ----
; Guard id < MAX_OBJECTS exactly like persist_set_hook: those ids live in the
; unified obj_state table (object-model migration), so getState must fall through
; to the game-loop servicer (_obj_get_state_val), NOT this overlay.  Without the
; guard the read side was ASYMMETRIC with the write side — the allowlist still
; lists id>=58 GETSTATE targets, which post-migration includes compact door ids
; (127, 113, …).  setState skipped PERSIST_VAL for them (its guard), but getState
; returned the stale (never-written) PERSIST_VAL=0, so every allowlisted door
; read as closed: couldn't be entered and lost open-state across rooms.
_conv_persist_get_impl:
        lda VM_GETSTATE_OBJ_HI
        sta PF_THI
        bne @pg_go              ; id >= 256 → may be listed (high non-compact ids)
        lda VM_GETSTATE_OBJ_LO
        cmp #MAX_OBJECTS
        bcc @pg_out             ; id < MAX_OBJECTS → unified obj_state, not overlay
@pg_go:
        lda VM_GETSTATE_OBJ_LO
        sta PF_TLO
        jsr persist_find
        bcc @pg_out
        lda PERSIST_VAL,y       ; stored pre-masked (0..15) → never $FF
        sta VM_GETSTATE_RESULT
@pg_out:
        rts

; ---- CONV_FUNC_PERSIST_INJECT ($5D) ----
; Re-applies each allowlisted object's persisted state on room entry so open
; doors etc. redraw (conv_set_state marks them dirty → objimg_draw_dirty).
; State SOURCE per id: compact ids (< MAX_OBJECTS) live in the unified obj_state
; table (the migration made it persistent), NOT PERSIST_VAL — which setState
; skips writing for them, so it stays stale 0 and open compact doors never got
; redrawn (twin of the getState read-guard above).  High ids
; (>= MAX_OBJECTS) still come from PERSIST_VAL.
_conv_persist_inject_impl:
        ldy #0
@ij_loop:
        cpy _persist_count
        bcs @ij_done
        ; --- pick state source ---
        lda _persist_ids_hi,y
        bne @ij_use_pv          ; id >= 256 → PERSIST_VAL
        lda _persist_ids_lo,y
        cmp #MAX_OBJECTS
        bcs @ij_use_pv          ; id >= MAX_OBJECTS → PERSIST_VAL
        ; compact id → obj_state[id].state ($1DF4 + id*2), X = index (Y preserved)
        lda _persist_ids_lo,y
        asl                     ; id*2, C = bit 8
        bcc @ij_os_lo
        tax
        lda OBJ_STATE_BASE_HI,x
        jmp @ij_gotstate
@ij_os_lo:
        tax
        lda OBJ_STATE_BASE,x
@ij_gotstate:
        jmp @ij_havestate
@ij_use_pv:
        lda PERSIST_VAL,y
@ij_havestate:
        and #$0F
        beq @ij_next            ; default state → nothing to re-seed
        tax                     ; X = state (nonzero)
        lda _persist_ids_lo,y
        sta VM_SS_OBJ_LO        ; stage for room_has_obj + conv_set_state
        lda _persist_ids_hi,y
        sta VM_SS_OBJ_HI
        jsr room_has_obj        ; C=1 if id in current_room_objects
        bcc @ij_next            ;   (preserves X and Y)
        stx VM_SS_VALUE
        tya
        pha                     ; conv_set_state clobbers Y + $F7-$F9
        jsr _conv_set_state_impl ; appends + dirty bit + dirty_any — the
        pla                     ;   nested persist_set_hook re-stores the
        tay                     ;   same value (idempotent)
@ij_next:
        iny
        bne @ij_loop            ; count <= 48 → never wraps
@ij_done:
        rts

; ---- room_has_obj: is VM_SS_OBJ_LO/HI in current_room_objects? ----
; out: C=1 found.  Preserves X and the caller's Y.  RoomObject stride is
; 11 bytes, list terminated by obj_id == 0 (same walk as conv_untouch.s).
room_has_obj:
        tya
        pha
        lda CURRENT_ROOM_OBJECTS_LO
        sta ZP_PTR_LO
        lda CURRENT_ROOM_OBJECTS_HI
        sta ZP_PTR_HI
        ora ZP_PTR_LO
        beq @ro_miss            ; no list installed
@ro_scan:
        ldy #1
        lda (ZP_PTR_LO),y       ; id hi
        ldy #0
        ora (ZP_PTR_LO),y       ; id==0 → end marker
        beq @ro_miss
        lda (ZP_PTR_LO),y       ; id lo
        cmp VM_SS_OBJ_LO
        bne @ro_next
        ldy #1
        lda (ZP_PTR_LO),y       ; id hi
        cmp VM_SS_OBJ_HI
        beq @ro_hit
@ro_next:
        clc
        lda ZP_PTR_LO
        adc #11
        sta ZP_PTR_LO
        bcc @ro_scan
        inc ZP_PTR_HI
        bne @ro_scan            ; always: ptr never wraps past $FFFF
@ro_miss:
        pla
        tay
        clc
        rts
@ro_hit:
        pla
        tay
        sec
        rts

; Footprint sentinel at $A1FF — see bmptextcode.cfg PERSISTX.
.segment "PERSISTX"
        .byte $5A
