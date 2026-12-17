; ============================================================================
; objimg_draw.s — Phase 3 runtime: draw default-ON object images.
;
; Reads the per-object "OG" index (bank 8 ROMH $1000 = address $B000 in 16K
; mode) and, for every object of the current room whose default-ON bit is set,
; blits its sparse changed-cells DIRECTLY from cart ROM onto the live bitmap
; ($2000), screen RAM ($0400) and colour RAM ($D800).  No decompression, no
; RAM scratch for the blob — object data is read in place via a bank switch
; (uncompressed direct-ROM map; see docs/room_bundles.md).
;
; Two entry points share the scan/blit machinery:
;   _objimg_draw_room        — draw ALL visible object cells (room entry / full
;                              redraw).  Used for both single-screen and wide
;                              rooms; the per-cell screen column is computed
;                              from the current scroll (scroll_x>>2).
;   _objimg_draw_column(col) — draw ONLY the cells whose global column == `col`
;                              (cc65 u8 arg in A).  Called after a coarse scroll
;                              fills one freshly-exposed view column from ROM
;                              (main_loop.s coarse-scroll path), to paint
;                              that column's object cells.  The already-visible
;                              object pixels are carried along by the coarse
;                              bitmap shift, so only the new edge column needs
;                              repainting.
;   _objimg_draw_object(id)  — blit the single object whose obj_id == `id`
;                              (cc65 u16 arg, A=lo/X=hi), REGARDLESS of its
;                              default-ON bit.  Used for runtime visibility
;                              changes (setState → drawn): the game loop calls
;                              this when a script reveals an object (door opens,
;                              item appears).  drawn ⇔ (state & 0x0F) != 0; the
;                              caller gates on that, this routine just blits.
;
; On-cart formats consumed here:
;   OG index   : "OG" | per room { scumm_id u8, num_objs u8,
;                num_objs x (obj_id u16, flags_bank u8, offset u16) } | 0
;                flags_bank: low 6 bits = EF bank, bit7 = default-ON,
;                bit6 = a state-image row (state tag in the id's top nibble).
;                offset = combined 16K-window offset (0..8191 ROML $8000+off,
;                8192..16383 ROMH $A000+(off-8192)) → address $8000+offset.
;   object blob: col0 row0 cols rows | changed_count u16 | changed_count x
;                { col u8, row u8, bitmap[8], screen u8, color u8,   ; object
;                  bg_bitmap[8], bg_screen u8, bg_color u8 }         ; background
;                (22 B/cell: object half drawn on show, background half blitted
;                 on hide to restore the room view — see oid_blit_off)
;                col/row are ABSOLUTE global cell coords.
;                changed_count's top bits are format flags, so a cell count is
;                capped at $1FFF (build_crt asserts it):
;                  bit15 v2 — cells are 12 B, NO background half.  The hide-
;                        miner proved no shipped bytecode can erase this
;                        object, so erase is a no-op (strip_objimg_bg).
;                  bit14 v3 — the background halves were deduplicated into a
;                        per-ROOM table (dedup_objimg_bg).  Header grows to 9 B
;                        with { table_bank u8, table_off u16 } after
;                        changed_count, and each cell is 12 B + a bg index:
;                          col,row, bitmap[8], screen, color, idx[1 or 2]
;                        table entry = $8000 + table_off + idx*10, holding
;                          { bg_bitmap[8], bg_screen, bg_color }.
;                        The OBJECT half stays inline, so drawing a v3 blob is
;                        the v2 draw path with a wider cell — only the erase
;                        path learns the table.
;                  bit13 — v3 only: the bg index is 2 bytes (room has >256
;                        distinct backgrounds; the bar and the mansion do).
;                v2 and v3 are mutually exclusive: a never-hidden object drops
;                its bg entirely, which beats indexing it.
;
; Wide-room column translation: the blob `col` is a room-space GLOBAL cell
; column (0..ceil(width/8)-1).  The live $2000 bitmap shows a 40-cell window
; starting at scroll column `scroll_x>>2` (scroll_x is in multicolor pixels,
; 4 mc-px per 8-px cell).  screen_col = global_col - (scroll_x>>2); cells with
; screen_col outside [0,40) are off-window and skipped.  Single-screen rooms
; have scroll_x==0, so screen_col == global_col (unchanged from increment 1).
;
; CRITICAL — $A000-$BFFF CART SHADOW: while this routine has the cart mapped in
; 16K mode ($DE02=$07), the cart ROMH SHADOWS $A000-$BFFF, so any *RAM* read in
; that range returns cart ROM, not RAM.  `_current_room` (a cc65 BSS variable)
; lives in $A000-$BFFF, so it MUST be latched into zero page BEFORE the bank
; switch and compared from there — reading it after the switch returns cart
; bytes and the scan never matches (the bug that made objects invisible until
; 2026-06-20).  Same gotcha as mask_sprite.s.  scroll_x ($CFEA) and the OG
; index ($8000-$BFFF cart) are NOT in the shadow hazard: page-$CF RAM reads
; fine and the cart window is what we *want* to read.  (Writes to
; $2000/$0400/$D800 are intended.)
;
; This code switches the cart bank in and out, so it MUST live in LOWCODE
; ($4000-$45xx — below the cart window, clear of the $A000-$BFFF BASIC-ROM
; shadow under $01=$37).  See cc65-gotchas.md Gotcha 17.  It makes NO external
; calls while the cart is mapped.  IRQs: see the music window in setup_common.
; ============================================================================

        .export _objimg_draw_room
        .export _objimg_draw_column
        .export _objimg_draw_object
        .import _current_room
        .import _bmptext_tee_cell       ; gfx/bmptext_save_region.s (HICODE)

        .segment "LOWCODE"

; Set by objimg_dirty.s around one erase (dispatch_oid): $10 = this object's
; state-0 write found it hidden already (gfx/conv_set_state.s bit 4).
        .export _objimg_redundant_hide
_objimg_redundant_hide: .byte 0

; ---- scroll state (shared RAM, see game.c) ----
SCROLL_X_LO = $CFEA             ; scroll_x low  (multicolor pixels)
SCROLL_X_HI = $CFEB             ; scroll_x high

; ---- zero-page pointers (C64 spare ZP, not used by cc65 runtime) ----
SRC     = $FD                   ; ROM source pointer (blob)
DST     = $FB                   ; RAM destination pointer (bitmap/screen/color)

; ---- combined-window address of the OG index when its bank is mapped ----
; Per cart (game.json "og_index", default bank 8 ROMH $B000): GAME_OG_BANK /
; GAME_OG_ADDR come from game_limits.inc (gen_game_limits.py), the same
; game_paths.og_index_region build_crt writes the index from.
.include "game_limits.inc"
.include "../rom/efshadow.inc"

; Lights (docs/archive/plan_lights.md §4.8): an object image's screen/colour byte is
; kept only for a cell inside the lit rectangle (world columns [FL_WC0,
; FL_WC1) x rows [FL_R0, FL_R1), rom/romcall.h), else written as 0: an
; object drawn in the dark stays dark, and only its part inside a
; flashlight window shows (ScummVM draws it to the back buffer, which the
; window blits).  Nothing for games without game.json "lights".
FL_WC0      = $0B3C
FL_WC1      = $0B3D
FL_R0       = $0B3E
FL_R1       = $0B3F
FL_TMP      = $0B3B
.macro LIGHTS_AND
.if GAME_LIGHTS
        jsr     lights_cell
.endif
.endmacro
OGIDX   = GAME_OG_ADDR

; ---- scratch in zero page $22-$32 (transient; obj_class.s / bmptext dispatch
;      use $22-$2F the same way, $30-$32 are otherwise only touched by boot-time
;      ef_startup; none live across a room-change/scroll draw).  ZP is always
;      RAM, readable while the cart is mapped, and keeps every access one byte
;      smaller — material in the tight RAM code window.  No IRQ touches it
;      (the music window in setup_common relies on that). ----
OID_SCRATCH  = $22
; Positioned-blit target (mode 3): staged by the C caller (objects.c
; objimg_draw_positioned) right before the call, converted in-place to
; per-cell DELTAS (target - baked bbox) at blit_object entry.  ZP scratch
; extending the OID window past oid_blit_off ($34), same claim pattern as
; +16..+18: unclaimed by any other equate (alias-guard verified), always-RAM,
; and no IRQ handler uses this ZP range.
OID_POS_COL  = OID_SCRATCH+19   ; $35: target cell column
OID_POS_ROW  = OID_SCRATCH+20   ; $36: target cell row

; Text-over-animation guard rect, hand-synced with rom/romcall.h.  Low RAM so
; blit2_draw can reach it with a cart bank mapped.
MSG_GUARD_LO  = $09D6           ; first text row ($FF = no message on screen)
MSG_GUARD_HI  = $09D7           ; last text row + 1
MSG_GUARD_CL  = $09EA           ; first text column
MSG_GUARD_CR  = $09EB           ; last text column + 1
oid_save01   = OID_SCRATCH+0
oid_idx_lo   = OID_SCRATCH+1
oid_idx_hi   = OID_SCRATCH+2
oid_remaining = OID_SCRATCH+3
oid_flags    = OID_SCRATCH+4
oid_off_lo   = OID_SCRATCH+5
oid_off_hi   = OID_SCRATCH+6
oid_cc_lo    = OID_SCRATCH+7
oid_cc_hi    = OID_SCRATCH+8
oid_row      = OID_SCRATCH+9
oid_sc       = OID_SCRATCH+10
oid_t_lo     = OID_SCRATCH+11
oid_t_hi     = OID_SCRATCH+12
oid_cur      = OID_SCRATCH+13   ; latched _current_room (see CART SHADOW note)
oid_scroll_col = OID_SCRATCH+14 ; scroll_x>>2 (cell column at screen col 0)
oid_mode     = OID_SCRATCH+15   ; 0 = all default-ON objects (room entry)
                                ; 1 = default-ON objects, one global column only
                                ; 2 = one object by obj_id (ignores default-ON)
                                ; 3 = mode 2 + POSITIONED: every cell offset by
                                ;     (target - baked bbox); target col/row
                                ;     pre-staged at OID_POS_COL/ROW ($35/$36)
                                ; 4 = mode 2, one global column only (column
                                ;     staged at OID_POS_COL; copied into
                                ;     oid_arg_lo once the id has matched)
oid_arg_lo   = OID_SCRATCH+16   ; mode 1: filter column; mode 2: obj_id low byte
oid_arg_hi   = OID_SCRATCH+17   ; mode 2: obj_id high byte
oid_blit_off = OID_SCRATCH+18   ; 0 = blit OBJECT half of each cell (draw),
                                ; 10 = blit BACKGROUND half (erase/restore)

; Per-blit cell-advance constants (blit_object_new only) — ALIASES of scratch
; slots that are dead during a blit: oid_off_lo/hi are consumed building SRC
; at @do_blit before the jsr, and oid_t_lo's scroll math finished in
; setup_common.  No new ZP bytes claimed.
oid_dbias    = oid_off_lo       ; 2 + oid_blit_off (cell start -> data half)
oid_adv2     = oid_off_hi       ; cell size - dbias (data half -> next cell)
oid_adv      = oid_t_lo         ; full cell size (22 v1 / 12 v2)

; Each v1 blob cell is 22 bytes: col,row | object{bitmap[8],screen,color} |
; background{bitmap[8],screen,color}.  Drawing reads the object half (offset 0
; into the 20-byte data); erasing reads the background half (offset 10) to
; restore the room view where the object was — used when a script hides an
; object (setState state&$0F==0).  oid_blit_off selects which half.
; v2 "no-bg" blobs (changed_count bit 15 set; build_crt strip_objimg_bg) carry
; 12-byte cells with NO background half — only for objects the hide-miner
; proved are never erased; their erase entry is a no-op.
; v3 blobs (bit 14) index their background half into a per-room table; a blob
; with bit 12 carries a second, solid-cell run (8 equal bitmap bytes stored as
; one fill byte; blit2_entry / oid_sect_end / solid_blit).  The cell count is
; the low 12 bits.  Full table: docs/room_bundles.md, ".objimg".

; ----------------------------------------------------------------------------
; _objimg_erase_object — cc65 entry, u16 obj_id in A(lo)/X(hi).  Restore the
; background under the object's cells (blit the cells' background half), to
; erase a now-hidden object.  Same scan/scroll-translate path as draw.
; ----------------------------------------------------------------------------
; ----------------------------------------------------------------------------
; _objimg_draw_live — mode 5, room entry (game_change_room, after the entry
; drain): draw every object of the room's OG row whose LIVE state is on,
; except POSITIONED ones (state bit 6: drawObject stamps such as the forest
; pieces, whose RoomObject positions the bundle reload just reset — the entry
; script re-stamps them).  SCUMM draws every object with a nonzero state when
; a room loads.  Walking the OG row, not the HOTSPOT list, redraws image-only
; objects too (room 15's full lake, compact objects 91/92 in state 1 after the
; dam blast).
; ----------------------------------------------------------------------------
        .export _objimg_draw_live
_objimg_draw_live:
        lda     #5
        sta     oid_mode
        lda     #0
        sta     oid_blit_off
        jmp     setup_common

        .export _objimg_erase_object
_objimg_erase_object:
        sta     oid_arg_lo
        stx     oid_arg_hi
        lda     #2
        sta     oid_mode
        lda     #10
        sta     oid_blit_off
        jmp     setup_common

; ----------------------------------------------------------------------------
; _objimg_draw_object — cc65 entry, u16 obj_id in A(lo)/X(hi).  Blit the single
; current-room object whose obj_id matches, ignoring its default-ON bit.
; ----------------------------------------------------------------------------
_objimg_draw_object:
        sta     oid_arg_lo
        stx     oid_arg_hi
        lda     #2
        sta     oid_mode
        lda     #0
        sta     oid_blit_off
        jmp     setup_common

; ----------------------------------------------------------------------------
; _objimg_draw_object_at — cc65 entry, u16 obj_id in A(lo)/X(hi).  POSITIONED
; blit: like _objimg_draw_object, but every cell is offset so the image's
; bbox top-left lands at the target cell staged at OID_POS_COL/OID_POS_ROW
; (caller: objects.c objimg_draw_dirty positioned branch, which derives the
; target from the drawObject-updated RoomObject: col = x>>2, row = y>>3).
; Runtime drawObject stamping — the forest metaroom; pieces baked at (0,0)
; draw anywhere.
; ----------------------------------------------------------------------------
        .export _objimg_draw_object_at
_objimg_draw_object_at:
        sta     oid_arg_lo
        stx     oid_arg_hi
        lda     #3
        sta     oid_mode
        lda     #0
        sta     oid_blit_off
        jmp     setup_common

; ----------------------------------------------------------------------------
; _objimg_erase_object_at — positioned ERASE twin: blit the BACKGROUND half of
; each cell at the OID_POS_COL/ROW target (a mid-scene hide of a positioned
; object, e.g. the forest's obj 502).  Hide-parked pieces (x=400 → col 100)
; no-op via the same column filter as positioned draws, so the forest's
; per-entry park sweep never touches the framebuffer.  Only reachable for
; state-bit-6 objects, which the hide-miner never bg-strips — so never v2, but
; they CAN be v3 (the bg dictionary applies to exactly the kept-bg set).  Mode 3
; only rewrites each cell's col/row, so it composes with the v3 table lookup
; unchanged.
; ----------------------------------------------------------------------------
        .export _objimg_erase_object_at
_objimg_erase_object_at:
        sta     oid_arg_lo
        stx     oid_arg_hi
        lda     #3
        sta     oid_mode
        lda     #10
        sta     oid_blit_off
        jmp     setup_common

; ----------------------------------------------------------------------------
; _objimg_draw_object_col — asm entry, u16 obj_id in A(lo)/X(hi), global column
; staged at OID_POS_COL.  _objimg_draw_object restricted to one column: the
; coarse-scroll refill for objects only their owner knows are drawn (the
; planted player's frames, sprite_rom.s anim_repaint_column).
; ----------------------------------------------------------------------------
; ----------------------------------------------------------------------------
; _objimg_draw_object_at_col — mode 6: the POSITIONED draw (mode 3, target at
; OID_POS_COL/ROW) restricted to the cells landing in ONE global column, staged
; at _objimg_pos_fcol.  The coarse-scroll refill for drawObject-moved pieces
; (objimg_dirty.s objimg_redraw_positioned_col): only the newly exposed column
; is painted, so pieces already on screen are never repainted over each other
; (room 39's arches covering their organs for a moment, every column).
; ----------------------------------------------------------------------------
        .export _objimg_draw_object_at_col
_objimg_draw_object_at_col:
        sta     oid_arg_lo
        stx     oid_arg_hi
        lda     #6
        sta     oid_mode
        lda     #0
        sta     oid_blit_off
        jmp     setup_common

        .export _objimg_draw_object_col
_objimg_draw_object_col:
        sta     oid_arg_lo
        stx     oid_arg_hi
        lda     #4
        sta     oid_mode
        lda     #0
        sta     oid_blit_off
        jmp     setup_common

; ----------------------------------------------------------------------------
; _objimg_draw_column — cc65 entry, u8 global column in A.  Draw only the cells
; of the current room's default-ON objects whose global col == A.
; ----------------------------------------------------------------------------
_objimg_draw_column:
        sta     oid_arg_lo
        lda     #1
        sta     oid_mode
        lda     #0
        sta     oid_blit_off
        jmp     setup_common

; ----------------------------------------------------------------------------
; _objimg_draw_room — draw every default-ON object cell visible in the window.
; ----------------------------------------------------------------------------
_objimg_draw_room:
        lda     #0
        sta     oid_mode
        sta     oid_blit_off            ; A=0: draw the object half
        ; fall through

; Profiling labels (exported so they land in game.lbl — the PC profiler
; attributes by nearest symbol; before these, everything here showed up
; as _objimg_draw_room). Zero runtime cost.
        .export setup_common, obj_live_on, map_bank8, blit_object
        .export blit2_entry, oid_cell_loop2, blit2_draw
        .export ogrow_cache_room
setup_common:
        ; scroll_col = scroll_x >> 2 (low byte; fits one byte for any room).
        ; Computed BEFORE the bank switch — scroll_x is page-$CF RAM, but doing
        ; it here keeps the per-cell inner loop free of $CFxx reads.
        lda     SCROLL_X_HI
        sta     oid_t_hi
        lda     SCROLL_X_LO
        sta     oid_t_lo
        lsr     oid_t_hi
        ror     oid_t_lo
        lsr     oid_t_hi
        ror     oid_t_lo
        lda     oid_t_lo
        sta     oid_scroll_col

        ; LATCH _current_room into ZP before mapping the cart (it lives in the
        ; $A000-$BFFF shadow region — see CART SHADOW note above).
        lda     _current_room
        sta     oid_cur

        ; index pointer starts just past the "OG" magic
        lda     #<(OGIDX+2)
        sta     oid_idx_lo
        lda     #>(OGIDX+2)
        sta     oid_idx_hi

        php                             ; preserve caller's I flag (naked-CLI
        pla                             ;   audit)
        sei
        sta     oid_caller_p
        lda     $01
        sta     oid_save01
        lda     #$37
        sta     $01                     ; LORAM=1 (cart ROML visible)
        ; ---- music window (cart-3 tempo drops) ----
        ; A planted frame's draw/erase ran wholly SEI'd, often for several
        ; 20 ms ticks, and the music IRQ discards what it misses.  Every
        ; $DE00/$DE02 store below is shadow-first (rom/efshadow.inc rule 1),
        ; so the IRQ's epilogue restores exactly the mapping it interrupted;
        ; the ZP scratch ($22-$36, $FB-$FE) is no IRQ's.  The caller's
        ; shadows are saved here and put back at @done.  Opened only when
        ; the caller ran with IRQs on: a SEI'd caller keeps its atomicity.
        lda     EF_BANK_SHADOW
        sta     oid_sh_bank
        lda     EF_MODE_SHADOW
        sta     oid_sh_mode
        lda     oid_caller_p
        and     #$04
        bne     :+
        cli
:

        ; ---- OG row cache (Item-1 objimg cluster) ----
        ; The room -> index-row mapping is static cart ROM, so the scan result
        ; (first-entry pointer + num_objs) is cached keyed on the LATCHED room
        ; id (pre-alias-redirect, so metaroom pseudo-rooms hit too).  Every
        ; mode paid the full index walk per call before this — once per pan
        ; column and once per flame-churn setState redraw.
        ; A/B toggle (monitor): the `cmp ogrow_cache_room` below is 3 bytes
        ; (cd lo hi); patch to `lda #$FF / nop` (a9 ff ea) to force misses
        ; (the $FF key then self-heals to a real key when restored).
        lda     oid_cur
        cmp     ogrow_cache_room
        bne     @scan_start
        lda     ogrow_cache_first_lo    ; hit: restore first-entry pointer
        sta     oid_idx_lo
        lda     ogrow_cache_first_hi
        sta     oid_idx_hi
        lda     ogrow_cache_num
        sta     oid_remaining
        jsr     map_bank8
        jmp     @oloop
@scan_start:
        sta     ogrow_cache_room        ; A = oid_cur (pre-redirect key)
        jsr     map_bank8               ; map bank 8 ONCE; SRC = index position
        ; ---- scan the OG index for current_room ----
        ; Bank 8 stays mapped for the whole scan (only a blit switches banks,
        ; and its continue path re-maps below) — so each row/entry only needs
        ; the cheap SRC reload, not the full jsr map_bank8 (36 -> 12 cyc).
        ; Bar profile 2026-07-08: map_bank8 alone was 5% of frame time.
@scan:
        lda     oid_idx_lo
        sta     SRC
        lda     oid_idx_hi
        sta     SRC+1
        ldy     #0
        lda     (SRC),y                 ; scumm_id
        bne     @scan_ok
        sta     ogrow_cache_num         ; A=0: cache "no row" for this room
        jmp     @done                   ; 0 terminator → room not in index
@scan_ok:
        cmp     oid_cur                 ; ZP latch (NOT _current_room — shadow!)
        php                             ; remember the id match across num read
        ldy     #1
        lda     (SRC),y                 ; num_objs, or $FF = ALIAS REDIRECT row
        cmp     #$FF                    ;   {alias u8, $FF, parent u8} — emitted
        bne     @real_row               ;   first by build_objimg_index so
        plp                             ;   metaroom pseudo-rooms (forest
        bne     @skip3                  ;   201..220 -> 58) resolve to the
        ldy     #2                      ;   parent's object rows
        lda     (SRC),y                 ; parent scumm id
        sta     oid_cur                 ; retarget: parent row matches below
@skip3: lda     #3
        bne     @adv                    ; always (row is 3 bytes)
@real_row:
        plp
        beq     @found
        ; Skip this room: idx += 2 + num_objs*5, in 16 BITS.
        ;
        ; The original did it in ONE byte on the assumption "num <= 48". A room
        ; that grows past 50 objects wraps it — 52 objects is 262, which
        ; truncates to 7 — and the scan then advances INTO that room's own
        ; object entries, reads object bytes as room ids, and never finds any
        ; room whose row comes later in the index. Every one of those rooms
        ; silently loses ALL objimg drawing: doors that change state but never
        ; look open, ambient frames that stop. Nothing errors; the room the
        ; scan derailed in keeps working, which makes it read as "everywhere
        ; except here" (room 28 at 52 objects).
        ; num*5 as five 16-bit adds of num into the index pointer — MAIN has no
        ; room for a shift-multiply, and this runs only while SKIPPING rooms
        ; during a scan the row cache already makes rare.
        ldy     #1
        lda     (SRC),y                 ; num_objs
        sta     oid_t_lo
        ldx     #5
@sk:    lda     oid_idx_lo
        clc
        adc     oid_t_lo
        sta     oid_idx_lo
        bcc     :+
        inc     oid_idx_hi
:       dex
        bne     @sk
        lda     #2                      ; + row header (exact in one byte)
        bne     @adv                    ; always
@adv:   clc                             ; alias row: A = 3, exact in one byte
        adc     oid_idx_lo
        sta     oid_idx_lo
        bcc     :+
        inc     oid_idx_hi
:       jmp     @scan

@found:
        ldy     #1
        lda     (SRC),y                 ; num_objs
        sta     oid_remaining
        sta     ogrow_cache_num
        ; idx += 2 (past scumm_id,num_objs → first object entry)
        clc
        lda     oid_idx_lo
        adc     #2
        sta     oid_idx_lo
        bcc     :+
        inc     oid_idx_hi
:       lda     oid_idx_lo
        sta     ogrow_cache_first_lo
        lda     oid_idx_hi
        sta     ogrow_cache_first_hi

@oloop:
        lda     oid_remaining
        bne     @oloop_go
        jmp     @done
@oloop_go:
        dec     oid_remaining

        ; read one object entry (5 bytes); bank 8 already mapped (see @scan)
        lda     oid_idx_lo
        sta     SRC
        lda     oid_idx_hi
        sta     SRC+1
        ldy     #2
        lda     (SRC),y                 ; flags_bank
        sta     oid_flags
        iny
        lda     (SRC),y                 ; offset lo
        sta     oid_off_lo
        iny
        lda     (SRC),y                 ; offset hi
        sta     oid_off_hi
        ; idx += 5
        clc
        lda     oid_idx_lo
        adc     #5
        sta     oid_idx_lo
        bcc     :+
        inc     oid_idx_hi
:
        ; --- draw decision ---
        lda     oid_mode
        cmp     #5
        beq     @live                   ; mode 5: live-on, not positioned
        cmp     #2
        bcs     @by_id                  ; mode 2 or 3: match by obj_id
        ; mode 0/1: gate on the default-ON bit (bit7 of flags_bank)
        lda     oid_flags
        bmi     @do_blit                ; default-ON → blit (col filter for mode 1)
        ; Not default-ON.  Mode 1 (coarse-scroll column refill) ALSO repaints
        ; LIVE-ON objects — pirates etc. are revealed via obj_state, not the
        ; static bit, so without this they vanish when a column scrolls back
        ; into view (only the bg refills).  Mode 0 (entry static draw) leaves
        ; live-on objects to objimg_draw_revealed (C).
        ; POSITIONED live objects are skipped, exactly as in mode 5: mode 1
        ; blits BAKED cells, and a drawObject-moved piece is not there any
        ; more — room 39's maze pieces (all baked at x=0) were painted at the
        ; room's left edge whenever that column scrolled in, then covered
        ; again.  objimg_redraw_positioned_col (mode 6) refills them instead.
        lda     oid_mode
        cmp     #1
        bne     @oloop                  ; mode 0 → skip
        ; fall into @live: Z=0 if drawn, then the positioned skip
@live:  jsr     obj_live_on             ; Z=0 if drawn; X = raw state
        beq     @live_skip
        txa
        and     #$40                    ; POSITIONED: the entry script re-stamps it
        beq     @do_blit
@live_skip:
        jmp     @oloop
@by_id:
        ; mode 2: match obj_id (still on bank 8, SRC = this entry's start).
        ; Read obj_id BEFORE the bank switch below.
        ldy     #0
        lda     (SRC),y                 ; obj_id lo
        cmp     oid_arg_lo
        bne     @oloop
        iny
        lda     (SRC),y                 ; obj_id hi
        cmp     oid_arg_hi
        bne     @oloop                  ; no match → next object
        ; matched → blit regardless of default-ON, except a REDUNDANT hide
        ; (objimg_dirty.s sets _objimg_redundant_hide around the erase of an
        ; object whose state-0 write found it hidden already): only a
        ; default-ON image is on screen then (drawn at entry whatever its
        ; state); anything else has nothing to erase, and erasing restored its
        ; baked background over objects drawn there since.
        lda     _objimg_redundant_hide
        beq     @m_blit
        lda     oid_flags
        bmi     @m_blit                 ; default-ON: it is drawn, erase it
        jmp     @done
@m_blit:
        lda     oid_mode
        cmp     #4
        beq     @m4col
        cmp     #6
        bne     @do_blit
        lda     _objimg_pos_fcol        ; mode 6: same, column staged here
        .byte   $2C                     ; bit abs: skip the mode-4 load
@m4col: lda     OID_POS_COL             ; mode 4: the id is done with, so
        sta     oid_arg_lo              ;   oid_arg_lo carries the column

@do_blit:
        ; map this object's bank (still 16K mode)
        lda     oid_flags
        and     #$3F
        sta     EF_BANK_SHADOW          ; shadow first (IRQ window)
        sta     $DE00
        sta     oid_blob_bank           ; v3 erase leaves this bank to read the
                                        ; room's bg table, and must come back
        ; SRC = $8000 + offset
        lda     oid_off_lo
        sta     SRC
        lda     oid_off_hi
        clc
        adc     #$80
        sta     SRC+1
        jsr     blit_object
        ; Modes 2/3 (draw/erase by id): obj_ids are unique per room, so the
        ; job is done — stop (scanning on cost ~half the entry scan on every
        ; flame redraw).
        lda     oid_mode
        cmp     #5
        beq     :+                      ; mode 5 walks the whole row too
        cmp     #2
        bcs     @done
:       ; Modes 0/1/5 continue scanning: the blit switched to the object's bank,
        ; so restore bank 8 + SRC before the next entry.
        jsr     map_bank8
        jmp     @oloop

@done:
        sei                             ; close the window, then put the
        lda     oid_sh_bank             ;   caller's shadows back and the
        sta     EF_BANK_SHADOW          ;   cart off (as before; the bank
        sta     $DE00                   ;   is don't-care while it is off)
        lda     oid_sh_mode
        sta     EF_MODE_SHADOW
        lda     #$04
        sta     $DE02                   ; cart off
        lda     oid_save01
        sta     $01
        lda     oid_caller_p
        pha
        plp                             ; restore caller's I flag (was cli)
        rts

; ----------------------------------------------------------------------------
; obj_live_on — is the OG object at SRC currently "drawn"?  Reads its obj_id
; from (SRC),0/1 (bank 8 mapped) and resolves its state from the unified
; obj_state table (object-model migration): id < MAX_OBJECTS →
; obj_state[id].state; id >= MAX_OBJECTS → off (no slot).
; Returns Z=0 if (state & $0F) != 0 (drawn), Z=1 if off / no slot; when a
; slot is found, X = the raw state byte (bit 6 = positioned).
; obj_state is RAM below $8000, readable while the cart is mapped.  Uses
; oid_cc_lo/hi as id temps (live only inside blit_object, free here).  id*2
; can reach 470, so SRC is repurposed as a base pointer for indirect indexing.
; ----------------------------------------------------------------------------
.import _obj_state                      ; unified table ($1DF4, RAM readable
                                        ; under the mapped cart — not $A000-$BFFF)
.include "game_limits.inc"
; EXT2 side table (id >= MAX_OBJECTS) — hand-synced with conv_set_state.s.
EXT2_ID_LO = $0058                      ; u8 id_lo[40] ($0058-$007F, zero page)
EXT2_ID_HI = $CB57                      ; u8 id_hi[40] ($CB57-$CB7E)
EXT2_VAL = $0BC7                        ; u8  val[40] ($0BC7-$0BEE)
EXT2_CNT = $0BEF                        ; u8  count
obj_live_on:
        ldy     #0
        lda     (SRC),y                 ; target obj_id lo
        sta     oid_cc_lo
        iny
        lda     (SRC),y                 ; target obj_id hi
.if GAME_OBJ_STATE_IMAGES
        ; A state-image row is the image of state tag+1 (gen_object_patches
        ; extra_image_states, build_crt _objimg_rt_id), in one of two forms:
        ; flags_bank bit 6 set: the tag is the id's top nibble (ids < 4096,
        ; states 2..15); else the tag is the id's top two bits (0 on every
        ; base row: ids < 16384; states 2..4).  oid_t_hi is free outside
        ; blit_object.
        tax                             ; X = id hi
        bit     oid_flags
        bvs     @nib
        rol     a
        rol     a
        rol     a
        and     #3
        sta     oid_t_hi
        txa
        and     #$3F
        bpl     @tagd                   ; always
@nib:   lsr     a
        lsr     a
        lsr     a
        lsr     a
        sta     oid_t_hi
        txa
        and     #$0F
@tagd:
.endif
        sta     oid_cc_hi
        bne     @ext_live               ; id >= 256 → EXT2 side table
        lda     oid_cc_lo
        beq     @oloff                  ; id 0 → off
        cmp     #MAX_OBJECTS
        bcs     @ext_live               ; id >= MAX_OBJECTS → EXT2 side table
        ; ptr = _obj_state + id*2 ; SRC is dead here (both callers rebuild it).
        asl     a                       ; A = (id*2) lo, C = (id*2) bit 8
        sta     SRC
        lda     #0
        rol     a                       ; A = (id*2) hi (0/1)
        clc
        adc     #>_obj_state
        sta     SRC+1
        lda     SRC
        clc
        adc     #<_obj_state
        sta     SRC
        bcc     :+
        inc     SRC+1
:       ldy     #0
        lda     (SRC),y                 ; .state is struct offset 0
        tax                             ; X = raw state (mode 5 reads bit 6)
@gate:
        and     #$0F                    ; Z=0 drawn / Z=1 off
.if GAME_OBJ_STATE_IMAGES
        beq     @gated
        ldy     oid_t_hi                ; tag 0: the base image, any live state
        beq     @on
        sec
        sbc     #1
        cmp     oid_t_hi                ; a tagged row only in its own state
        bne     @oloff
@on:    lda     #1                      ; Z=0
@gated:
.endif
        rts
@ext_live:
        ; linear search EXT2 for (oid_cc_lo, oid_cc_hi): match → val & $0F
        ; (Z=0 drawn / Z=1 off), miss → off.  Y = i (id[] split lo/hi).
        ldy     #0
@el:    cpy     EXT2_CNT
        bcs     @oloff                  ; i >= count → not found → off
        lda     EXT2_ID_LO,y
        cmp     oid_cc_lo
        bne     @eln
        lda     EXT2_ID_HI,y
        cmp     oid_cc_hi
        beq     @elf
@eln:   iny
        bne     @el                     ; count <= 40 → iny never wraps
@elf:   lda     EXT2_VAL,y
        tax                             ; X = raw state (mode 5 reads bit 6)
        jmp     @gate
@oloff:
        lda     #0                      ; Z=1 (off / no slot)
        rts

; ----------------------------------------------------------------------------
; map_bank8 — select the OG index bank (GAME_OG_BANK; bank 8 unless the cart
; relocates the index), 16K mode, and reload SRC from oid_idx.
; ----------------------------------------------------------------------------
map_bank8:
        lda     #GAME_OG_BANK
        sta     EF_BANK_SHADOW          ; shadow first (IRQ window)
        sta     $DE00
        lda     #$07
        sta     EF_MODE_SHADOW
        sta     $DE02
        lda     oid_idx_lo              ; SRC = current index position
        sta     SRC
        lda     oid_idx_hi
        sta     SRC+1
        rts

; ----------------------------------------------------------------------------
; blit_object — SRC ($FD/$FE) points at an object blob in the mapped bank.
; Walks changed_count cells and writes each visible cell to bitmap/screen/color.
; Honours oid_filter_on/oid_filter_col (single-column mode) and translates the
; global column to a screen column via oid_scroll_col.  Clobbers A/X/Y, SRC, DST.
;
; The prologue here (bbox early-out, mode-3 delta, header parse, SRC += 6)
; is shared; the per-cell work continues at blit2_entry (the 2026-07-11 PM
; rewrite — the original cell loop was A/B'd byte-identical and neutral-to-
; slightly-faster same-session, then stripped per the fix-#4 protocol).
; ----------------------------------------------------------------------------
blit_object:
        ; Mode 1 (scroll-refill) bbox early-out: the header's col0/cols bytes
        ; bound every cell this blob can touch (mode 1 blits baked coords —
        ; the mode-3 delta path below never applies here), so when the filter
        ; column misses [col0, col0+cols) the whole changed_count cell scan
        ; (~80 cyc per filtered-out cell) is skipped.  Bar: 49 objects /
        ; 1082 cells scanned per column before this; a typical column
        ; intersects 0-9 objects (~130 cells).
        ;
        ; Latch the mode's cell behaviour (oid_mode_cf): N = column filter,
        ; V = positioned.  Modes 3/6 first convert the staged target col/row
        ; into per-cell DELTAS relative to the blob's baked bbox origin
        ; (header bytes 0/1) — once per blob, in place; blit_object runs once
        ; per mode-3/6 call.  The filter modes then test the bbox at its
        ; DRAWN position: baked col0, plus the delta for mode 6.
        ldx     oid_mode
        lda     oid_mode_cf,x
        sta     oid_cf
        bit     oid_cf
        bvc     @no_delta
        ldy     #0
        lda     OID_POS_COL
        sec
        sbc     (SRC),y                 ; target_col - baked col0
        sta     OID_POS_COL
        iny
        lda     OID_POS_ROW
        sec
        sbc     (SRC),y                 ; target_row - baked row0
        sta     OID_POS_ROW
@no_delta:
        bit     oid_cf
        bpl     @not_col_mode
        ldy     #0
        lda     (SRC),y                 ; col0
        bvc     :+
        clc
        adc     OID_POS_COL             ; + delta = drawn col0 (mode 6)
:       sta     oid_t_lo                ; free: setup_common's scroll math is done
.if GAME_LIGHTS
        ; filter RANGE [oid_arg_lo, +_objimg_col_w) (lights lights several
        ; window columns in one scan; 1 everywhere else = the single column)
        ; overlaps the bbox [col0, col0+cols)?
        lda     oid_arg_lo
        clc
        adc     _objimg_col_w           ; range end
        cmp     oid_t_lo
        beq     @bbox_miss
        bcc     @bbox_miss              ; range end <= col0
        ldy     #2
        lda     (SRC),y                 ; cols
        clc
        adc     oid_t_lo                ; bbox end
        cmp     oid_arg_lo
        beq     @bbox_miss
        bcs     @not_col_mode           ; bbox end > range start: overlap
.else
        lda     oid_arg_lo              ; filter column (global cell col)
        sec
        sbc     oid_t_lo                ; - col0
        bcc     @bbox_miss              ; filter < col0 → left of bbox
        ldy     #2
        cmp     (SRC),y                 ; vs cols
        bcc     @not_col_mode           ; inside → scan cells
.endif
@bbox_miss:
        rts
@not_col_mode:
        ; changed_count is at blob offset 4 (after col0,row0,cols,rows).
        ; Bit 15 = v2 "no-bg" blob (build_crt strip_objimg_bg): cells are 12 B
        ; (col,row + object half only) because the hide-miner proved no shipped
        ; bytecode can ever ERASE this object — so there is no background half.
        ldy     #4
        lda     (SRC),y
        sta     oid_cc_lo
        iny
        lda     (SRC),y                 ; cc hi; bit7 = v2, bit6 = v3, bit5 = idx2,
                                        ; bit4 = a solid section follows
        sta     oid_flags               ; repurpose oid_flags as the format latch
                                        ; — its OG flags_bank was consumed at
                                        ; @do_blit's bank map, reloaded per obj
        and     #$0F
        sta     oid_cc_hi
        lda     #0
        sta     oid_v3e                 ; default: bg (if any) is inline
        ; `bit` drops bit7 into N and bit6 into V — one test picks the format.
        bit     oid_flags
        bmi     @is_v2
        bvs     @is_v3
@fmt_ok:                                ; v1 → 6-byte header, 22 B cells
        ; SRC += 6 (skip 6-byte header) -> first cell start
        clc
        lda     SRC
        adc     #6
        sta     SRC
        bcc     :+
        inc     SRC+1
:       jmp     blit2_entry

@is_v2: lda     oid_blit_off
        beq     @fmt_ok                 ; v2 + draw → proceed (12 B cells)
        rts                             ; v2 + erase → nothing to restore

        ; ---- v3: the cell's OBJECT half is
        ; still inline, so DRAWING is exactly the v2 path with a wider cell.
        ; The BACKGROUND half was deduplicated into a per-room table whose
        ; {bank, offset} follows changed_count in a 9-byte header.
@is_v3: lda     oid_blit_off
        beq     @v3_hdr                 ; draw: never touches the table
        lda     #1
        sta     oid_v3e                 ; erase: resolve every cell's index
@v3_hdr:
        ldy     #6
        lda     (SRC),y
        sta     oid_v3_bank             ; EF bank holding the room's bg table
        iny
        lda     (SRC),y                 ; table_off lo
        sta     oid_v3_base
        iny
        lda     (SRC),y                 ; table_off hi (combined 16K window)
        clc
        adc     #$80                    ; -> live address $8000 + table_off
        sta     oid_v3_base+1
        ; SRC += 9 (skip 9-byte header) -> first cell start
        clc
        lda     SRC
        adc     #9
        sta     SRC
        bcc     :+
        inc     SRC+1
:       jmp     blit2_entry

; ----------------------------------------------------------------------------
; blit2_entry — rewritten per-cell blit (objimg column cluster).  Entered from
; blit_object's shared prologue with the header parsed (oid_cc, oid_flags v2
; latch) and SRC = first cell start.  Same on-cart format and semantics as
; the old loop; three structural changes:
;   1. SRC stays at the CELL START while scanning.  The data-half offset
;      (2 + oid_blit_off) is applied only on cells that actually blit; a
;      skipped/clipped cell advances SRC once by the full cell size.
;   2. the bitmap address comes from a row*320 table (bm_row_lo/hi) plus an
;      asl/rol carry fold for the sc*8 term, replacing the per-cell 16-bit
;      shift ladder (~110 -> ~38 cyc); the screen/color address is the
;      bitmap DST shifted right 3.
;   3. the 8-byte bitmap copy is unrolled.
; ~420 -> ~315 cyc per drawn cell, ~125 -> ~80 per scanned-and-skipped cell.
; ----------------------------------------------------------------------------
blit2_entry:
        ; ---- solid-cell section: with bit4
        ; set, `solid_off u16, solid_cnt u8` follow the header.  Solid cells
        ; (8 equal bitmap bytes, stored once) sit after the normal ones in
        ; their own (col,row)-sorted run, so both runs keep a fixed stride and
        ; the mode-1 skip loop its cost; oid_sect_end enters the second run
        ; when the first one ends.  solid_off counts from the extension.
        lda     #0
        sta     oid_spend
        lda     #12
        sta     oid_idxoff              ; v3 bg index offset in a normal cell
        lda     oid_flags
        and     #$10
        beq     @nosol
        ldy     #2
        lda     (SRC),y
        sta     oid_spend               ; solid cells pending
        ldy     #0
        clc
        lda     (SRC),y
        adc     SRC
        sta     oid_sptr
        iny
        lda     (SRC),y
        adc     SRC+1
        sta     oid_sptr+1              ; -> first solid cell
        clc
        lda     SRC
        adc     #3
        sta     SRC                     ; -> first normal cell
        bcc     @nosol
        inc     SRC+1
@nosol:
        ; per-blit advance constants (v2+erase already rts'd in the prologue)
        lda     #0
        sta     oid_idxw2
        bit     oid_flags               ; bit7 = v2 no-bg, bit6 = v3 (header latch)
        bmi     @v2
        bvs     @v3
        lda     #22                     ; v1 cell = col,row + 10 B + 10 B
        bne     @setadv                 ; (always)
@v2:    lda     #12                     ; v2 cell = col,row + 10 B object half
        bne     @setadv                 ; (always)
@v3:    ; v3 cell = col,row + 10 B object half + bg index (1 or 2 B)
        lda     oid_flags
        and     #$20                    ; bit5 = 2-byte index (>256 distinct bg)
        beq     @v3w1
        sta     oid_idxw2               ; non-zero latch
        lda     #14
        bne     @setadv                 ; (always)
@v3w1:  lda     #13
@setadv:
        sta     oid_adv                 ; full cell size
        sec
        sbc     oid_blit_off            ; no borrow: size >= blit_off + 2
        sbc     #2
        sta     oid_adv2                ; size - (2 + blit_off)
        lda     oid_blit_off
        clc
        adc     #2
        sta     oid_dbias               ; cell start -> data half
        ; oid_adv2/oid_dbias are only used by the INLINE data path; a v3 erase
        ; reaches its data through the table and advances by oid_adv instead.
        ; fall through

oid_cell_loop2:
        ; done when changed_count == 0
        lda     oid_cc_lo
        ora     oid_cc_hi
        bne     :+
        jmp     oid_sect_end            ; this run is done: the solid one next
:       lda     oid_cc_lo               ; changed_count-- (16-bit)
        bne     :+
        dec     oid_cc_hi
:       dec     oid_cc_lo

        ldy     #0
        lda     (SRC),y                 ; col (absolute global)
        bit     oid_cf                  ; N = column filter, V = positioned
        bvc     :+
        clc
        adc     OID_POS_COL             ; + (target - baked) col delta
        bit     oid_cf                  ; the adc set N from the sum: re-latch
:       ; column filter BEFORE the row read (cells are (col,row)-sorted at
        ; pack time — the fix-#2b invariant; a positioned blob's delta is one
        ; constant, so its translated cells stay sorted and the compare and
        ; the early "run done" exit are exact for mode 6 too)
        bpl     @row                    ; modes 0/2/3/5: blit every cell
.if GAME_LIGHTS
        sec                             ; filter range (see the bbox test)
        sbc     oid_arg_lo
        bcc     oid_cell_skip           ; col <  range -> keep scanning
        cmp     _objimg_col_w
        bcc     :+
        jmp     oid_sect_end            ; col >= range end -> sorted, run done
:       adc     oid_arg_lo              ; C = 0: A = col again
.else
        cmp     oid_arg_lo
        beq     @row                    ; col == filter -> blit
        bcc     oid_cell_skip                  ; col <  filter -> keep scanning
        jmp     oid_sect_end            ; col >  filter -> sorted, run done
.endif

@row:   tax                             ; col -> X
        ldy     #1
        lda     (SRC),y                 ; row
        bit     oid_cf
        bvc     :+
        clc
        adc     OID_POS_ROW             ; + (target - baked) row delta
:       sta     oid_row
        ; screen_col = global_col - scroll_col; clip to [0,40)
        txa
        sec
        sbc     oid_scroll_col
        bcc     oid_cell_skip                  ; off left edge
        cmp     #40
        bcs     oid_cell_skip                  ; off right edge
        jmp     blit2_draw              ; in window -> blit, then back to loop

oid_cell_skip: ; advance SRC by one full cell (col,row + all data halves)
        lda     oid_adv
        clc
        adc     SRC
        sta     SRC
        bcc     oid_cell_loop2
        inc     SRC+1
        jmp     oid_cell_loop2

; ---- blit2_draw's two uncommon data paths (A = oid_v3e): 1 = a v3 erase
;      (the bg half is in the room table), 2 = a solid run being drawn.  Kept
;      here, in branch range of the one test that picks them. ----
oid_special:
        lsr     a
        bcc     :+
        jmp     oid_v3src
:       jmp     solid_blit

; ---- the in-window cell blit: A = screen col, oid_row set, SRC = cell
;      start.  Jumps back to oid_cell_loop2 with SRC at the next cell. ----
blit2_draw:
        sta     oid_sc
        ; ---- text-over-animation guard ----
        ; Text is not a layer: this write lands straight in the bitmap and would
        ; eat a message occupying the same cell, and bmptext_restore later puts
        ; the rows it saved back over whatever was drawn there meanwhile.  So
        ; while a message is up, a cell in the rows the restore will hand back
        ; ([objimg_tee_lo, MSG_GUARD_HI): the save's first row to the text's
        ; last) is TEED into the save buffer as well (tee_write): the restore
        ; then shows the picture as it is now, not as it was before the text
        ; (Loom room 53: Bobbin raises his head under narrator line 2 and the
        ; restore put the lowered head back for the rest of the scene).  A cell
        ; inside the glyph box MSG_GUARD_[LO,HI) x [CL,CR) goes to the buffer
        ; ONLY, so the text is not eaten.  ScummVM gets this for free: its
        ; text restore copies from the back buffer objects are drawn into.
        ;
        ; This clips CELLS, it does not freeze OBJECTS: everything outside the
        ; box still blits this frame, the dirty bit is still consumed, and the
        ; frame cycles still advance.  (Re-drawing the text on top after the
        ; fact was tried first and flickered — the animation and the repaint
        ; both write while the VIC is reading.  Freezing the drivers outright
        ; was tried and rejected before that: it delays every state-driven
        ; picture update, not just the cells under the text.)
        ;
        ; No message on screen means objimg_tee_lo = $FF, above every real row,
        ; so the common path is one compare and a taken branch.  Low RAM only —
        ; a cart bank is mapped over $8000-$BFFF here.
        lda     oid_row
        cmp     _objimg_tee_lo
        bcc     @noclip
        cmp     MSG_GUARD_HI
        bcs     @noclip
        ldx     #$40                    ; tee: screen and buffer
        cmp     MSG_GUARD_LO
        bcc     @tee
        lda     oid_sc
        cmp     MSG_GUARD_CL
        bcc     @tee
        cmp     MSG_GUARD_CR
        bcs     @tee
        ldx     #$80                    ; under the glyphs: buffer only
@tee:   stx     oid_tb
@noclip:
        ; bitmap DST = $2000 + row*320 + sc*8  (table + carry fold).  Computed
        ; BEFORE the data pointer: it never touches SRC, so the v3 branch below
        ; is free to repoint SRC at the bg table.
        lda     #0
        sta     DST+1
        lda     oid_sc
        asl     a
        asl     a
        asl     a                       ; C = bit 8 of (sc+S)*8
        rol     DST+1                   ; DST+1 = sc*8 hi; C now 0
        ldx     oid_row
        adc     bm_row_lo,x             ; C known 0 (rol shifted in a 0 bit7)
        sta     DST
        lda     DST+1
        adc     bm_row_hi,x
        sta     DST+1
        ; ---- point SRC at the 10-byte data half ----
        lda     oid_v3e
        bne     oid_special             ; v3 erase (1) or a solid run drawn (2)
        ; inline: v1 either half, v2 draw, v3 draw (object half is never deduped)
        lda     oid_dbias
        clc
        adc     SRC
        sta     SRC
        bcc     blit2_blit
        inc     SRC+1
blit2_blit:
        lda     oid_tb
        beq     b2_plain
        jmp     tee_blit                ; a message is up over this cell
b2_plain:
        ; 8 bitmap bytes, unrolled (Y: 0..7)
        ldy     #0
        lda     (SRC),y
        sta     (DST),y
        iny
        lda     (SRC),y
        sta     (DST),y
        iny
        lda     (SRC),y
        sta     (DST),y
        iny
        lda     (SRC),y
        sta     (DST),y
        iny
        lda     (SRC),y
        sta     (DST),y
        iny
        lda     (SRC),y
        sta     (DST),y
        iny
        lda     (SRC),y
        sta     (DST),y
        iny
        lda     (SRC),y
        sta     (DST),y
        ; screen: $0400 + row*40 + sc — exactly the bitmap DST >> 3
        ; ($2000+320*row+8*sc = 8*($0400+40*row+sc))
        lsr     DST+1
        ror     DST
        lsr     DST+1
        ror     DST
        lsr     DST+1
        ror     DST
        ldy     #8
        lda     (SRC),y                 ; screen byte
        LIGHTS_AND
        ldy     #0
        sta     (DST),y
        ; color: $D800 + row*40 + sc  ($D800 = $0400 + $D400)
        lda     DST+1
        clc
        adc     #$D4
        sta     DST+1
        ldy     #9
        lda     (SRC),y                 ; color byte
        LIGHTS_AND
        ldy     #0
        sta     (DST),y
        ; ---- advance to the next cell ----
b2_next:
        lda     oid_v3e
        bne     @adv_v3
        ; SRC += adv2 -> next cell start
        lda     oid_adv2
        clc
        adc     SRC
        sta     SRC
        bcc     :+
        inc     SRC+1
:       jmp     oid_cell_loop2

@adv_v3:
        ; SRC is somewhere in the bg table; the next cell address was staged
        ; before it was repurposed.  Come back to the blob's own bank first.
        lda     oid_blob_bank
        sta     EF_BANK_SHADOW          ; shadow first (IRQ window)
        sta     $DE00
        lda     oid_src_save
        sta     SRC
        lda     oid_src_save+1
        sta     SRC+1
        jmp     oid_cell_loop2

; ---- v3 erase: resolve this cell's bg index into a table entry and map the
;      table's bank.  Entered with SRC at the CELL START and DST already set;
;      exits into the shared blit with SRC = table entry.  The table may live
;      in a different EF bank than the blob (pack_objimg best-fits each blob
;      independently), so the bank is switched per cell and restored above. ----
oid_v3src:
        ; stage the next cell address before SRC is repurposed
        lda     SRC
        clc
        adc     oid_adv
        sta     oid_src_save
        lda     SRC+1
        adc     #0
        sta     oid_src_save+1
        ; bg index at cell offset 12, 5 in a solid cell (+1 when 2 bytes wide)
        ldy     oid_idxoff
        lda     (SRC),y
        sta     oid_tmp
        lda     #0
        sta     oid_tmp+1
        lda     oid_idxw2
        beq     :+
        iny
        lda     (SRC),y
        sta     oid_tmp+1
:       ; SRC = oid_v3_base + idx*10, and idx*10 = idx*2 + idx*8
        asl     oid_tmp
        rol     oid_tmp+1               ; tmp = idx*2
        lda     oid_tmp
        sta     oid_tmp2
        lda     oid_tmp+1
        sta     oid_tmp2+1              ; tmp2 = idx*2
        asl     oid_tmp
        rol     oid_tmp+1
        asl     oid_tmp
        rol     oid_tmp+1               ; tmp = idx*8
        clc
        lda     oid_tmp
        adc     oid_tmp2
        sta     SRC
        lda     oid_tmp+1
        adc     oid_tmp2+1
        sta     SRC+1                   ; SRC = idx*10
        clc
        lda     SRC
        adc     oid_v3_base
        sta     SRC
        lda     SRC+1
        adc     oid_v3_base+1
        sta     SRC+1                   ; SRC = table base + idx*10
        lda     oid_v3_bank
        sta     EF_BANK_SHADOW          ; shadow first (IRQ window)
        sta     $DE00
        jmp     blit2_blit

; ---- end of a run: return, or enter the pending solid run.  A solid cell
;      is the normal cell minus 7 bytes (the bitmap stored once).  Drawing it
;      is solid_blit's job (oid_v3e = 2); erasing uses the normal path, the bg
;      half (v1) or the v3 index now at cell offset 5.  In v3 erase SRC and
;      the blob bank are back in place here (@adv_v3 runs before the loop). ----
oid_sect_end:
        lda     oid_spend
        bne     :+
        rts
:       sta     oid_cc_lo
        lda     #0
        sta     oid_cc_hi
        sta     oid_spend
        lda     oid_sptr
        sta     SRC
        lda     oid_sptr+1
        sta     SRC+1
        lda     oid_adv
        sec
        sbc     #7
        sta     oid_adv                 ; solid stride
        lda     oid_blit_off
        bne     @er
        lda     #2
        sta     oid_v3e                 ; draw: solid_blit (oid_special)
        jmp     oid_cell_loop2
@er:    lda     #5                      ; erase: data half / bg index at +5
        sta     oid_dbias
        sta     oid_idxoff
        lda     oid_adv
        sec
        sbc     #5
        sta     oid_adv2
        jmp     oid_cell_loop2

; ---- a solid cell's draw: SRC = cell start, DST = bitmap cell.  Fill byte,
;      screen, colour at cell offsets 2/3/4; then on to the next cell. ----
solid_blit:
        lda     oid_tb
        beq     s_plain
        ldy     #2
        lda     (SRC),y                 ; fill -> the 8 bitmap bytes
        ldx     #7
:       sta     tee_buf,x
        dex
        bpl     :-
        iny
        lda     (SRC),y                 ; screen byte
        sta     tee_buf+8
        iny
        lda     (SRC),y                 ; colour byte
        sta     tee_buf+9
        jsr     tee_write
        bcc     s_plain
        jmp     oid_cell_skip           ; under the glyphs: buffer only
s_plain:
        ldy     #2
        lda     (SRC),y                 ; fill
        ldy     #0
        sta     (DST),y
        iny
        sta     (DST),y
        iny
        sta     (DST),y
        iny
        sta     (DST),y
        iny
        sta     (DST),y
        iny
        sta     (DST),y
        iny
        sta     (DST),y
        iny
        sta     (DST),y
        lsr     DST+1                   ; screen = bitmap DST >> 3
        ror     DST
        lsr     DST+1
        ror     DST
        lsr     DST+1
        ror     DST
        ldy     #3
        lda     (SRC),y                 ; screen byte
        LIGHTS_AND
        ldy     #0
        sta     (DST),y
        lda     DST+1
        clc
        adc     #$D4
        sta     DST+1
        ldy     #4
        lda     (SRC),y                 ; colour byte
        LIGHTS_AND
        ldy     #0
        sta     (DST),y
        jmp     oid_cell_skip           ; SRC += solid stride, next cell

; ---- a cell under a message (blit2_draw's text guard set oid_tb) ----
; tee_blit: SRC at the 10-byte data half (bitmap[8], screen, colour), cart
; mapped.  Stage it, tee it into the save, then draw it (oid_tb $40) or not
; (oid_tb $80, under the glyphs).
tee_blit:
        ldy     #9
:       lda     (SRC),y
        sta     tee_buf,y
        dey
        bpl     :-
        jsr     tee_write
        bcs     :+
        jmp     b2_plain
:       jmp     b2_next

; tee_write: tee the staged cell into the bmptext save buffer (tee_hi, gfx/
; bmptext_save_region.s), with SEI + $01=$34 as bmpc_core copies it: the
; buffer is RAM under I/O, and the cart is out of the map meanwhile, so the
; cell was staged first.  Returns C = under the glyphs; clears oid_tb.
tee_write:
        lda     tee_buf+8
        LIGHTS_AND
        sta     tee_buf+8
        lda     tee_buf+9
        LIGHTS_AND
        sta     tee_buf+9
        php
        sei
        lda     $01
        pha
        lda     #$34                    ; all RAM: buffer + the HICODE body
        sta     $01
        jsr     _bmptext_tee_cell
        pla
        sta     $01
        plp
        lda     oid_tb
        asl     a                       ; C = bit 7 = under the glyphs
        lda     #0
        sta     oid_tb
        rts

; First row of the rows bmptext_restore will hand back (the save's cy), $FF
; while no message is up (bmptext.c guard reset/arm, bmptext_guard_take).
        .export _objimg_tee_lo
_objimg_tee_lo: .byte   $FF
oid_tb:         .byte   0               ; $40 tee + draw, $80 tee only, 0 off
        .export tee_buf
tee_buf:        .res    10              ; staged cell: bitmap[8], screen, colour

.if GAME_LIGHTS
; A = a screen/colour byte for cell (oid_sc, oid_row).  Returns it if the
; cell's world column (oid_sc + scroll_x >> 2) and row are inside the lit
; rectangle, else 0.  X/Y kept.  (Low RAM / MAIN only: a cart bank may be
; mapped over $8000-$BFFF here.)
lights_cell:
        pha
        lda     $CFEB                   ; SCROLL_X hi
        sta     FL_TMP
        lda     $CFEA                   ; SCROLL_X lo
        lsr     FL_TMP
        ror     a
        lsr     FL_TMP
        ror     a                       ; A = camera column
        clc
        adc     oid_sc                  ; world column
        cmp     FL_WC0
        bcc     @dark
        cmp     FL_WC1
        bcs     @dark
        lda     oid_row
        cmp     FL_R0
        bcc     @dark
        cmp     FL_R1
        bcs     @dark
        pla
        rts
@dark:  pla
        lda     #0
        rts
.endif

; ---- row address tables (RAM below $8000 — readable with the cart mapped;
;      25 rows covers the wide+fullscreen 25-row layout, row <= 24) ----
bm_row_lo:
        .repeat 25, r
        .byte   <($2000 + r*320)
        .endrepeat
bm_row_hi:
        .repeat 25, r
        .byte   >($2000 + r*320)
        .endrepeat
; ---- v3 bg-dictionary state.  Per-BLOB except
;      oid_src_save/oid_tmp*, which are per-cell scratch.  Kept here rather
;      than in the OID zero-page window: ZP $22-$36 is fully claimed, and these
;      are read at most once per cell on the erase path, where an absolute
;      access costs a cycle nobody will notice.  Same RAM-below-$8000 rule as
;      the OG row cache above. ----
oid_v3e:
        .byte   0                       ; 1 = v3 blob AND erasing -> use table,
                                        ; 2 = drawing the solid run (solid_blit)
oid_idxw2:
        .byte   0                       ; non-zero = 2-byte bg index
oid_v3_bank:
        .byte   0                       ; EF bank holding the room's bg table
oid_v3_base:
        .word   0                       ; live address of the table ($8000+off)
oid_blob_bank:
        .byte   0                       ; the blob's own bank, to switch back to
oid_src_save:
        .word   0                       ; next cell's SRC, across the table blit
oid_tmp:
        .word   0                       ; idx, then idx*2 -> idx*8
oid_tmp2:
        .word   0                       ; idx*2 held while tmp becomes idx*8
; ---- solid-cell section state (per blob) ----
oid_spend:
        .byte   0                       ; solid cells still to enter, 0 = none
oid_sptr:
        .word   0                       ; first solid cell
oid_idxoff:
        .byte   12                      ; v3 bg index offset in the current run

; ---- per-blit cell behaviour, latched from oid_mode by blit_object so the
;      cell loop tests one byte with `bit` instead of comparing the mode:
;      bit 7 = one-column filter (column in oid_arg_lo), bit 6 = positioned
;      (each cell offset by the delta in OID_POS_COL/ROW). ----
oid_cf:
        .byte   0
oid_mode_cf:                            ; indexed by oid_mode
        .byte   $00                     ; 0 room draw
        .byte   $80                     ; 1 column refill (baked)
        .byte   $00                     ; 2 by id
        .byte   $40                     ; 3 by id, positioned
        .byte   $80                     ; 4 by id, one column
        .byte   $00                     ; 5 live room draw
        .byte   $C0                     ; 6 by id, positioned, one column
; Mode 6's filter column (the caller stages it here: oid_arg_lo carries the
; id until the id matches, then takes this, as mode 4 does with OID_POS_COL).
        .export _objimg_pos_fcol
.if GAME_LIGHTS
; Column-filter width for modes 1/4/6 (game/lights.s sets it around one
; multi-column relight, then puts back 1).
        .export _objimg_col_w
_objimg_col_w:
        .byte   1
.endif
_objimg_pos_fcol:
        .byte   0

; ---- OG row cache state (LOWCODE loads into RAM, below $8000, so all of
;      these are readable/writable with the cart mapped) ----
ogrow_cache_room:
        .byte   0                       ; cached room key (0 = never a room)
ogrow_cache_first_lo:
        .byte   0
ogrow_cache_first_hi:
        .byte   0
ogrow_cache_num:
        .byte   0                       ; 0 also encodes "room has no OG row"
; ---- music window state (setup_common / @done) ----
oid_caller_p:
        .byte   0                       ; caller's P (I flag) at entry
oid_sh_bank:
        .byte   0                       ; caller's EF_BANK_SHADOW
oid_sh_mode:
        .byte   0                       ; caller's EF_MODE_SHADOW
