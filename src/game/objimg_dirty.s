; objimg_dirty.s — objimg_draw_dirty() drain for the UNIFIED object-state
; table (object-model migration; the C→asm original predates it).
;
; The old three-store scan (core stride-3 20..39, ext-core 40..57, linear
; ext 58+) collapsed into one loop over the single obj_state[MAX_OBJECTS]
; table (stride 2 {state, owner}, pinned $1DF4).  Semantics preserved:
;
; - Early-out on OBJ_DIRTY_FLAG == 0; clear BEFORE the scan (safe: every
;   dirty-bit writer runs before this drain in the main loop, and the blits
;   below can't set any).  The flag was ext_state.dirty_any at $1ED0, now
;   relocated to $CB44 (that address fell inside the grown table).
; - Visibility is STATE-ONLY ((state & 0x0F) != 0 → drawn), like ScummVM v4
;   drawRoomObjects.  NO owner gate — a pickupable item is usually BAKED INTO
;   the room view and its object image is the "item gone" patch; an owner gate
;   re-reveals the baked item (the store-sword regression).
; - Positioned objects (state bit 6): draw AND erase at the RoomObject
;   position (mode-3 blit staged via OID_POS_COL/ROW) — never at the baked
;   bbox.  Hide-parked pieces (x=400) no-op via the blit's column filter.
;   Object not in the room table → no-op.  (With the whole-game compact id
;   space, positioned objects now carry ordinary compact ids, so the single
;   loop checks bit 6 for every entry — no longer an ext-only concern.)
; - Dirty bit (7) is cleared in the table BEFORE the blit call.  The scan
;   starts at COMPACT_ID_BASE (game.json; 20 for MI1, whose ids 1..19 have no
;   real objects and host the MUG_DYN_CLASS overlay; 14 for Zak).
;
; id*2 can reach 470 (> 255), so the CURSOR walk uses a ZP pointer (recopied
; from a DATA-resident cursor each iteration so a dispatch clobbering ptr1 is
; safe).  That walk now serves only the forced modes (redraw_live /
; redraw_positioned); the dirty-bit drain — every main-loop call — goes through
; fast_scan, which reads obj_state with absolute,Y off its pinned base and does
; not need a pointer at all.  See the comment block on fast_scan.

.export _objimg_draw_dirty
.export _objimg_redraw_live
.export _objimg_redraw_positioned_col
.import _objimg_draw_object, _objimg_erase_object
.import _repaint_req                    ; main_loop.s
.import _objimg_redundant_hide          ; gfx/objimg_draw.s
SCROLL_ENABLED = $CFED                  ; romcall.h
.import _objimg_draw_object_at, _objimg_erase_object_at
.import _objimg_draw_object_at_col, _objimg_pos_fcol
.import _obj_state
.importzp ptr1

.include "game_limits.inc"      ; MAX_OBJECTS

OBJ_DIRTY_FLAG = $CB44          ; objimg draw-queue arm (objects.h
                                ; OBJ_DIRTY_FLAG_ADDR; hand-synced literal)
ROOMOBJ_SIZE   = 11             ; sizeof(RoomObject): id2 x2 y1 w2 h1 wx2 wy1
SCENERY_SIZE   = 5              ; v8 short row: id2 x2 y1 (the first five bytes
                                ; of a long row, so the compare and the x/y
                                ; reads below are stride-agnostic)
; Bundle RAM base $0C20 + header byte 44 = v8 scenery row count; 0 on v7 and on
; any v8 room with no short rows.  Same hardcoded-header-address idiom the rest
; of the engine uses (vm_rom.c $0C20+41, verb_dispatch.s $0C41).
BUNDLE_SCENERY_COUNT = $0C4C    ; = bundle RAM $0C20 + header byte 44

; --- EXT2 side table: identity objects with id >= MAX_OBJECTS (hand-synced
;     with conv_set_state.s).  Runtime-computed-id drawObject anims.
EXT2_ID_LO = $0058              ; u8 id_lo[40] ($0058-$007F, zero page)
EXT2_ID_HI = $CB57              ; u8 id_hi[40] ($CB57-$CB7E)
EXT2_VAL = $0BC7                ; u8  val[40] ($0BC7-$0BEE)
EXT2_CNT = $0BEF                ; u8  count

CURRENT_ROOM_OBJECTS_LO = $CF18 ; RoomObject*
OID_POS_COL = $35               ; objimg_draw.s OID_SCRATCH+19
OID_POS_ROW = $36               ; objimg_draw.s OID_SCRATCH+20

.segment "DATA"
dd_id:   .res 1     ; current object id (20..MAX-1)
dd_pl:   .res 1     ; walk cursor -> &obj_state[dd_id].state (lo)
dd_ph:   .res 1     ; walk cursor (hi)
dd_st:   .res 1     ; masked state of the entry being drained
dd_red:  .res 1     ; $10: its state-0 write was a redundant hide (bit 4)
dd_oid:  .res 2     ; object id as u16 (for the blit helpers)
dd_tmp:  .res 1
dd_ei:   .res 1     ; EXT2 scan index (reloaded after each blit — blits clobber X/Y)
dd_pass: .res 1     ; 0 = erase pass, 1 = draw pass (see the two-pass note)
dd_stride: .res 1   ; blit_positioned row stride: 11 long table, 5 scenery
dd_force: .res 1   ; 0 = drain dirty bits (normal); 1 = redraw every LIVE
                   ; object regardless of its dirty bit (redraw_live);
                   ; 2 = redraw only LIVE + POSITIONED (redraw_positioned)
dd_ysave: .res 1   ; fast_scan's Y across a dispatch (blits clobber X/Y)
fs_half: .res 1    ; fast_scan half currently walked: 0 = A (ids 20..147),
                   ; 1 = B (ids 148..MAX-1).  Also the index into the three
                   ; tables below, which let ONE hit handler serve both halves.
dd_colm: .res 1    ; bit 7 set = redraw_positioned_col: positioned draws go
                   ; through the one-column blit (mode 6) at _objimg_pos_fcol
dd_band: .res 1    ; DRAW-pass sub-order (see run_draw_bands): 0 = everything
                   ; at RoomObject row 0 plus every non-positioned object,
                   ; 1 = positioned objects BELOW row 0.

.segment "CODE"

; void objimg_draw_dirty(void)
;
; TWO PASSES: every ERASE first, then every DRAW.  An erase blits each cell's
; BACKGROUND half, which restores bare room view over cells another object also
; occupies — so in one mixed pass an erase landing after a draw wipes it.  The
; deserted bar is the case: mugs 24-28 sit inside the bbox of the pirate frames
; 341-343, so the entry drain drew the mugs (compact ids, scanned first) and
; then blanketed them erasing the pirates (EXT2, scanned second).  Room entry
; papered over it by running objimg_draw_revealed afterwards to repaint, which
; is why the mugs FLASHED once that reveal was fixed.  Ordering
; the drain itself makes draws win everywhere, including the main loop where no
; reveal follows — the fix game_change_room.s has pointed at since 2026-07-23.
;
; Each entry is still blitted exactly once: an entry keeps its dirty bit until
; the pass that owns it consumes it (pass_match), so pass 2 sees exactly what
; pass 1 left.
_objimg_draw_dirty:
        lda OBJ_DIRTY_FLAG
        bne @armed
        rts
@armed: lda #0
        sta OBJ_DIRTY_FLAG
        sta dd_force                    ; dirty-bit mode
        sta dd_band
        sta dd_pass                     ; A = 0: erases first
        jsr drain_once                  ; pass 0: erases
        inc dd_pass                     ; pass 1: draws, band-ordered
        jsr run_draw_bands
        rts

; ---------------------------------------------------------------------------
; run_draw_bands — the DRAW pass, split into two sub-passes by RoomObject row.
;
; SCUMM paints objects from addObjectToDrawQue() in INSERTION order, so the
; script's own draw order decides what ends up on top.  This drain walks
; obj_state by ASCENDING ID and threw that order away: room 39's layouts draw a
; big arch and then an organ (heart / brain / eyes) inside its mouth, and the
; organ only landed on top when its compact id happened to be the higher one.
; Two of three lost on a measured layout, and the arch repainted its bare
; magenta hole over them — the "purple squares" in the maze.
;
; No single id order fixes it (the same layout wants ascending for one pair and
; descending for the others).  The real answer is a draw queue, which needs
; ~66 B of low RAM.  This is the interim: order
; POSITIONED objects by depth instead, painting row 0 first and everything
; below it after, which is the ordinary painter's rule and is what these
; overlays need (arches sit at y=0, their organs at y=8).
;
; Scope: only objects carrying state bit 6 are reordered, and those exist in
; exactly two rooms (the forest and room 39).  Non-positioned objects are all
; drawn in band 0, so every other room keeps the id order it had.
;
; An object in the wrong band is DEFERRED with its dirty bit still set, which
; is why find_pos has to run before the bit is consumed.
; ---------------------------------------------------------------------------
run_draw_bands:
        lda #0
        sta dd_band
        jsr drain_once
        inc dd_band
        jsr drain_once
        lda #0
        sta dd_band
        rts

; void objimg_redraw_live(void)
;
; Repaint EVERY live object of the current room (state nibble != 0), dirty bit
; or not — the same walk as the drain, so POSITIONED objects (bit 6) go through
; blit_positioned at their current RoomObject position, and the id >=
; MAX_OBJECTS side table is covered too.
;
; Needed after a whole-window view reload that stays INSIDE the room: the
; setCameraAt path (main_loop.s) calls load_wide_view(), which repaints the window
; from the bare room view and wipes every object cell.  objimg_draw_room()
; alone only brings back the STATIC default-ON set, so everything the scripts
; revealed at runtime stayed erased.  Room 39 (the hell maze) is where that
; became fatal: its LS_202 issues setCameraAt on entry and at every half
; crossing, and the whole maze is drawObject-positioned pieces — the layout
; drew correctly and was then covered by the bare view one beat later.
;
; Draws only (no erase pass): a nibble of 0 is "hidden", which this never
; admits.  NOT used at room entry — objimg_draw_live (objimg_draw.s mode 5) skips
; positioned objects there, because the bundle reload has just reset their
; RoomObject positions and the entry script re-stamps them.
_objimg_redraw_live:
        lda #1
        sta dd_force
        sta dd_pass                     ; draw pass only
        jsr run_draw_bands
        lda #0
        sta dd_force
        rts

; void objimg_redraw_positioned_col(u8 global_col)
;
; redraw_live restricted to POSITIONED (state bit 6) objects, and to the cells
; that land in ONE global room column — the coarse-scroll refill for the pieces
; objimg_draw_column cannot bring back.
;
; objimg_draw_column (mode 1) repaints an exposed column from each object's
; BAKED cell coordinates, which is correct for every ordinary object: the
; coarse shift carries the already-visible pixels along and only the new edge
; column needs redrawing.  A drawObject-POSITIONED object has no cells at its
; baked columns any more, so the filter never matches it (mode 1 skips it
; outright) and the edge column comes back as bare background.
;
; This used to re-blit EVERY live positioned object in full on every scrolled
; column.  Correct but visible: room 39's maze is layered pieces (walls and
; arches at row 0, organs drawn into the arch mouths below it), and with no
; back buffer each full repaint showed a back layer over a front one until the
; front piece came round again — the organs and overlays blinked on and off
; for the whole scroll, and the pan crawled.  Now each piece is blitted through
; mode 6, which keeps only the cells whose TRANSLATED column is global_col, so
; pixels already on screen are never touched.  Band order still decides who
; wins inside the new column.
;
; Called per column load from main_loop.s.  Rooms with no positioned live objects
; pay only the obj_state scan.
_objimg_redraw_positioned_col:
        sta _objimg_pos_fcol
        lda #$80
        sta dd_colm
        lda #2
        sta dd_force
        lda #1
        sta dd_pass                     ; draw pass only
        jsr run_draw_bands
        lda #0
        sta dd_force
        sta dd_colm
        rts

; C=0/Z=1 (beq) when the entry staged in dd_st belongs to the current pass:
; nibble 0 means "hidden" → an erase → pass 0; anything else → a draw → pass 1.
; Clobbers A/X only — the compact loop's ptr1 and the EXT2 loop's Y stay live.
pass_match:
        ldx #1                          ; assume draw
        lda dd_st
        and #$0F
        bne :+
        dex                             ; nibble 0 → erase
:       cpx dd_pass
        rts

drain_once:
        ; cursor = &obj_state[COMPACT_ID_BASE].state (game.json
        ; limits.compact_id_base: MI1/Loom/Indy3/MI2 20, Zak 14 -- its objects
        ; 14..19 are real, and a hardcoded 20 never drained the fish bowl)
        lda #COMPACT_ID_BASE
        sta dd_id
        lda #<(_obj_state + 2 * COMPACT_ID_BASE)
        sta dd_pl
        lda #>(_obj_state + 2 * COMPACT_ID_BASE)
        sta dd_ph
        lda dd_force
        beq fast_scan           ; dirty-bit mode — the hot path, see below
        cmp #2
        bne :+
        jmp fast_scan_pos       ; redraw_positioned — the per-column scan.
                                ; jmp, not beq: fast_scan_pos lives in HICODE
                                ; ($E000) and a relative branch cannot reach it
                                ; from MAIN.
:

@loop:  lda dd_pl               ; ptr1 = cursor
        sta ptr1
        lda dd_ph
        sta ptr1+1
        ldy #0
        ; Test dd_force FIRST: `ldx` sets N/Z from what it loaded, so probing
        ; it after the state byte would leave `bmi` reading dd_force's sign
        ; instead of the dirty bit — with dd_force = 0 that is never negative
        ; and the whole drain goes dead.
        ldx dd_force
        bne @forced
        lda (ptr1),y            ; .state
        bmi @dirty              ; bit 7 set → drain
@cont:  clc                     ; cursor += 2
        lda dd_pl
        adc #2
        sta dd_pl
        bcc :+
        inc dd_ph
:       inc dd_id
        lda dd_id
        cmp #MAX_OBJECTS
        bcc @loop
        jmp scan_ext2           ; then drain the id>=MAX_OBJECTS side table

        ; redraw_live: the LIVE nibble is the trigger, not the dirty bit.
@forced:
        lda (ptr1),y            ; .state (Y is still 0)
        and #$0F
        beq @cont               ; not live
        cpx #2                  ; X still holds dd_force
        bne @forced_ok          ; mode 1: every live object
        lda (ptr1),y
        and #$40
        beq @cont               ; mode 2: POSITIONED only
@forced_ok:
        lda (ptr1),y            ; reload the full state byte
        ; fall through

@dirty: jsr dirty_entry
        jmp @cont

; ---------------------------------------------------------------------------
; fast_scan — the dirty-bit walk (dd_force == 0), which is every main-loop
; drain.  Same objects, same ascending order, same dispatch as the cursor loop
; above; it just stops paying for a pointer it does not need.
;
; The cursor loop costs ~57 cycles per object and spends 14 of them recopying
; ptr1 from dd_pl/dd_ph — a recopy that only exists because a BLIT can clobber
; ptr1, i.e. for the one iteration in a few hundred that actually dispatches.
; The other ~40 go on advancing a 16-bit cursor and an id counter through
; absolute memory.  obj_state is linker-PINNED ($1DF4, see c64_4000.cfg
; OBJ_CORE_MEM), so the state bytes can just be read with absolute,Y and the
; id derived from Y on the rare hit.  ~15 cycles per object instead of ~57.
;
; That matters because objimg_draw_dirty walks the whole 216-entry table THREE
; times per call (erase pass + two draw bands) whether two objects are dirty or
; none are, and it profiled at 19.6% of a pass in the SCUMM bar.
;
; Y is 8-bit and the span is 430 bytes, so it goes in two halves.  Half A runs
; Y = 0,2,..254 and exits when `iny/iny` wraps Y to 0 — exactly 128 entries,
; ids 20..147.  Half B runs Y = 0,2,..  up to ids 148..MAX_OBJECTS-1.
; ---------------------------------------------------------------------------
OBJS_A = _obj_state + 2 * COMPACT_ID_BASE  ; ids BASE..BASE+127 (MI1: 20..147)
OBJS_B = OBJS_A + 256           ; ids BASE+128..MAX-1 (MI1: 148..)
FAST_B_END = 2 * (MAX_OBJECTS - (COMPACT_ID_BASE + 128))
.assert MAX_OBJECTS > COMPACT_ID_BASE + 128 && FAST_B_END <= 256, error, "objimg_dirty: half B must hold 1..128 entries"


fs_id0:      .byte COMPACT_ID_BASE, COMPACT_ID_BASE + 128   ; first object id of each half

fast_scan:
        ldy #0
fs_a:    lda OBJS_A,y
        bmi fs_hit_a
fs_a_next:
        iny
        iny
        bne fs_a                 ; wraps at 256 -> 128 entries done
        ldy #0
fs_b:    lda OBJS_B,y
        bmi fs_hit_b
fs_b_next:
        iny
        iny
        cpy #FAST_B_END
        bne fs_b
        jmp scan_ext2

        ; A hit is rare (two per pass in a busy room against 648 iterations),
        ; so rebuilding dd_id and the cursor here costs nothing on average —
        ; and one shared handler for both halves costs no MAIN bytes to spare.
        ; X selects the half; the three parallel tables live in DATA (HITAIL),
        ; which is not the segment under pressure.
fs_hit_a: ldx #0
        jsr hit_entry
        jmp fs_a_next
fs_hit_b: ldx #1
        jsr hit_entry
        jmp fs_b_next

; hit_entry — dispatch ONE matched entry.  Entry: A = its state byte, X = the
; half (0 = A, 1 = B), Y = the byte index within that half.  Restores Y and
; returns; the caller owns advancing its own walk.  Split out of fast_scan
; so fast_scan_pos below can share it — rebuilding dd_id and the
; cursor is the only expensive part of a hit and duplicating it would cost
; MAIN bytes that do not exist.
hit_entry:
        stx fs_half
        pha                     ; the state byte, for dirty_entry
        sty dd_ysave
        tya
        lsr a                   ; Y/2 = entries into this half
        clc
        adc fs_id0,x            ; + the half's first id
        sta dd_id
        tya
        clc
        adc #<OBJS_A            ; both halves share the low byte (B = A + 256)
        sta dd_pl
        lda #>OBJS_A
        adc fs_half             ; + the half, and the carry out of the low add
        sta dd_ph
        pla
        jsr dirty_entry
        ldy dd_ysave            ; the dispatch clobbered X/Y
        rts

; ---------------------------------------------------------------------------
; fast_scan_pos — the mode-2 (POSITIONED-only) walk, for
; objimg_redraw_positioned_col, which main_loop.s calls once per SCROLLED COLUMN.
;
; It used to share the slow forced cursor loop above, at ~57 cycles per object
; over ids 20..MAX-1, twice (run_draw_bands runs two bands).  Measured
; 2026-09-21, that cost **43 ms per
; scrolled column — 21% of ALL per-column scroll work** — and room 33 paid
; every millisecond of it while having ZERO positioned objects (not one byte
; in obj_state has bit 6 set).  Every wide room without positioned pieces was
; paying for a search that could not possibly find anything.
;
; Same trick fast_scan uses for the dirty bit: obj_state is linker-PINNED
; ($1DF4, c64_4000.cfg OBJ_CORE_MEM), so the state bytes can be read with
; absolute,Y and the id derived from Y on the rare hit, instead of advancing a
; 16-bit cursor through absolute memory.  The bit-6 test goes FIRST because it
; rejects essentially every object: 16 cycles per object instead of ~57.
;
; Same objects, same ascending order, same dispatch (hit_entry -> dirty_entry
; -> pass_match) as the loop it replaces, so it is a drop-in: mode 2 still
; means "live AND positioned", and it still falls through to scan_ext2 for the
; id >= MAX_OBJECTS side table.
;
; SPACE: HICODE (the $E000 image), not MAIN.  Eligible per the c64_4000.cfg rules: every caller of drain_once
; (objimg_draw_dirty, objimg_redraw_live, objimg_redraw_positioned_col) runs from
; main()'s loop at the $01=$35 steady state, never from ROM-side code or an
; IRQ handler.  It calls INTO ROM via the blits and returns with the caller's
; mapping restored, which is the ordinary direction and is safe.
; ---------------------------------------------------------------------------
.segment "HICODE"
fast_scan_pos:
        ldy #0
fp_a:   lda OBJS_A,y
        and #$40                ; positioned? (rejects almost everything)
        beq fp_a_next
        lda OBJS_A,y
        and #$0F
        beq fp_a_next           ; positioned but hidden
        lda OBJS_A,y            ; full state byte for dirty_entry
        ldx #0
        jsr hit_entry
fp_a_next:
        iny
        iny
        bne fp_a                ; wraps at 256 -> 128 entries done
        ldy #0
fp_b:   lda OBJS_B,y
        and #$40
        beq fp_b_next
        lda OBJS_B,y
        and #$0F
        beq fp_b_next
        lda OBJS_B,y
        ldx #1
        jsr hit_entry
fp_b_next:
        iny
        iny
        cpy #FAST_B_END
        bne fp_b
        jmp scan_ext2
.segment "CODE"

; ---------------------------------------------------------------------------
; dirty_entry — handle ONE entry whose dirty bit is set.
;
; Factored out of the walk so both scanners can share it: the slow cursor walk
; above (forced modes) and fast_scan below.  Entry: A = the entry's state byte,
; dd_id = its object id, dd_pl/dd_ph = &obj_state[dd_id].state (dd_consume and
; find_pos both re-derive ptr1 from that pair, so ptr1 itself need not be set).
; Every path RTSes; the caller owns advancing the walk.
; ---------------------------------------------------------------------------
dirty_entry:
        and #$7F
        sta dd_st
        ; Bit 4: a state-0 write to an already-hidden object (conv_set_state.s
        ; ss_redundant_hide).  Noted for the erase and stripped, so the
        ; consume below stores a clean state.
        and #$10
        sta dd_red
        eor dd_st
        sta dd_st
        jsr pass_match
        bne @de_ret             ; other pass owns it — leave the dirty bit set
        lda dd_id               ; stage id as u16
        sta dd_oid
        lda #0
        sta dd_oid+1
        lda dd_st
        and #$40                ; positioned?
        bne @pos
        ; --- not positioned: band 0 owns it (see run_draw_bands) -----------
        ; On the ERASE pass dd_band is 0, so erases are unaffected.
        lda dd_band
        bne @de_ret             ; band 1 -> not ours; bit stays set
        jsr dd_consume
        jmp dispatch_oid        ; tail-call: dispatch_oid RTSes for us
        ; --- positioned: resolve the row BEFORE consuming the dirty bit, so
        ;     a wrong-band object can be deferred without losing it ---------
@pos:   jsr find_pos            ; stages OID_POS_COL/ROW; C=1 found
        bcc @pos_gone           ; not in the room table -> nothing to draw
        ; The bands order DRAWS only: the erase pass runs once, with dd_band
        ; 0, so deferring a below-row-0 erase to band 1 left it pending for
        ; good — the dirty bit never cleared and the object stayed on screen
        ; (MI2 room 32's raised card, obj 320, on closing it).
        lda dd_pass
        beq @pos_erase
        lda OID_POS_ROW
        beq @pos_want0
        lda #1                  ; below row 0 -> band 1
        bne @pos_cmp            ; (always)
@pos_want0:
        lda #0
@pos_cmp:
        cmp dd_band
        bne @de_ret             ; wrong band -> DEFER, dirty bit still set
@pos_take:
        jsr dd_consume
        jmp do_pos_blit         ; tail-call
@pos_erase:
        ; A positioned object's cells carry the background of where its
        ; image was BAKED, not of where drawObject put it: erasing a moved
        ; one painted that other place's pixels over the scene (MI2 room 32:
        ; closing a raised card dropped the room's top-left wood onto the
        ; card stack).  ScummVM redraws the dirty strips instead — room
        ; background, then every object still drawn.  In a scrolling room
        ; SCUMM64 can do that: ask the main loop for a repaint of the view
        ; (main_loop.s repaint_req, the camera-jump sequence) and skip the
        ; blit.  A single-screen room has no column loader: baked erase.
        jsr dd_consume
        lda dd_red              ; already hidden: nothing on screen
        bne @pos_done
        lda SCROLL_ENABLED
        beq @pos_blit
        sta _repaint_req        ; A = 1 (main_loop.s ands it with this flag)
@pos_done:
        rts
@pos_blit:
        jmp do_pos_blit
@pos_gone:
        ; Absent from the room table: consume it so the drain cannot spin on
        ; it (matches the old blit_positioned "not found -> no-op").  Only
        ; band 0 does this, or band 1 would eat what band 0 deferred.
        lda dd_band
        bne @de_ret
        jsr dd_consume
@de_ret:
        rts

; dd_consume — clear the dirty bit of the entry the compact loop is on.
; ptr1 is re-derived from the walk cursor because find_pos uses ptr1 for its
; RoomObject table scan.
dd_consume:
        lda dd_pl
        sta ptr1
        lda dd_ph
        sta ptr1+1
        ldy #0
        lda dd_st
        sta (ptr1),y
        rts

; Draw or erase the u16 id in dd_oid.  Which one is dd_pass by construction —
; pass_match only lets nibble-0 entries through on pass 0 — so no nibble test.
dispatch_oid:
        lda dd_oid
        ldx dd_oid+1
        ldy dd_pass
        beq @er
.if GAME_OBJ_STATE_IMAGES
        ; States 2..15 show their own image, on top of the base one: same
        ; cells (gen_object_patches), and a state with no image keeps the base
        ; (the tagged id matches no row).  Tag = state - 1, in the id's top
        ; nibble for an id below 4096, else in its top two bits (build_crt
        ; _objimg_rt_id; states 2..4 only there).
        jsr _objimg_draw_object
        lda dd_st
        and #$0F
        cmp #2
        bcc @rts
        sbc #1                  ; C set: A = state - 1, the row's tag
        ldx dd_oid+1
        cpx #$10
        bcc :+
        asl a                   ; id >= 4096: tag << 6
        asl a
:       asl a
        asl a
        asl a
        asl a
        ora dd_oid+1
        tax
        lda dd_oid
.endif
        jmp _objimg_draw_object
@er:    lda dd_red              ; a redundant hide: the erase skips it
        sta _objimg_redundant_hide  ;  unless the image is default-ON
        lda dd_oid
        jsr _objimg_erase_object        ; X = dd_oid+1 still
        lda #0
        sta _objimg_redundant_hide
        rts
.if GAME_OBJ_STATE_IMAGES
@rts:   rts
.endif

; find_pos — locate dd_oid in the current room's RoomObject table and stage
; OID_POS_COL/ROW = (x>>2, y>>3).  Returns C=1 on success, C=0 when the object
; is absent (or the room has no table).  Uses ptr1.
;
; Split out of the old blit_positioned so the DRAW pass can read the row while
; the dirty bit is still set: an object in the wrong band has to be deferred
; intact, and the bit used to be consumed before anyone knew where the object
; was.  do_pos_blit below is the other half — it assumes find_pos already ran.
find_pos:
        lda #ROOMOBJ_SIZE
        sta dd_stride
        lda CURRENT_ROOM_OBJECTS_LO
        sta ptr1
        ora CURRENT_ROOM_OBJECTS_LO+1
        beq @ret
        lda CURRENT_ROOM_OBJECTS_LO+1
        sta ptr1+1
@walk:  ldy #1
        lda (ptr1),y            ; id hi
        sta dd_tmp
        dey
        lda (ptr1),y            ; id lo
        ora dd_tmp
        beq @scenery            ; 0 terminator — try the v8 short rows
        lda (ptr1),y
        cmp dd_oid
        bne @next
        lda dd_tmp
        cmp dd_oid+1
        beq @match
@next:  lda ptr1
        clc
        adc dd_stride
        sta ptr1
        bcc @walk
        inc ptr1+1
        jmp @walk

        ; v8: the long table's 11-byte terminator is followed by the scenery
        ; short-row table (build_room.py puts it there so this scan can
        ; continue with no pointer and no arithmetic), so step over the
        ; terminator and rescan at stride 5.  A short row's id (0/1) and x/y
        ; (2/3/4) sit at the same offsets, so @match below is unchanged.
@scenery:
        lda dd_stride
        cmp #ROOMOBJ_SIZE
        bne @ret                ; already scanning short rows -> genuinely absent
        lda BUNDLE_SCENERY_COUNT
        beq @ret                ; v7 room, or no short rows
        lda #SCENERY_SIZE
        sta dd_stride
        lda ptr1
        clc
        adc #ROOMOBJ_SIZE       ; step over the long table's terminator
        sta ptr1
        bcc @walk
        inc ptr1+1
        jmp @walk
@match: ldy #3
        lda (ptr1),y            ; x hi
        sta dd_tmp
        dey
        lda (ptr1),y            ; x lo (offset 2)
        lsr dd_tmp
        ror
        lsr dd_tmp
        ror
        sta OID_POS_COL         ; (u8)(x >> 2)
        ldy #4
        lda (ptr1),y            ; y (offset 4)
        lsr
        lsr
        lsr
        sta OID_POS_ROW         ; y >> 3
        sec                     ; found
        rts
@ret:   clc                     ; absent / no room table
        rts

; do_pos_blit — draw or erase dd_oid at the OID_POS_COL/ROW find_pos staged,
; chosen by dd_pass exactly as dispatch_oid does.
do_pos_blit:
        lda dd_oid
        ldx dd_oid+1
        ldy dd_pass
        beq @dp_er
        bit dd_colm
        bmi @dp_col
        jmp _objimg_draw_object_at
@dp_col: jmp _objimg_draw_object_at_col
@dp_er: jmp _objimg_erase_object_at

; scan_ext2 — drain the EXT2 side table (identity ids >= MAX_OBJECTS), the
; restored home for runtime-computed-id drawObject/setState animations (bar
; fireplace etc.).  Same draw/erase/positioned rules as the compact scan,
; reusing dispatch_oid / blit_positioned.  The scan index lives in dd_ei (RAM)
; and Y is recomputed from it each pass, because the blit helpers clobber X/Y
; (same reason the compact loop keeps its cursor in dd_id/dd_pl).  X is no
; longer needed as a second cursor now that id[] is split into lo/hi halves.
scan_ext2:
        lda #0
        sta dd_ei
@e_loop:
        lda dd_ei
        cmp EXT2_CNT
        bcs @e_done             ; i >= count
        tay                     ; Y = i
        ldx dd_force            ; before the LDA — see the compact loop
        bne @e_forced
        lda EXT2_VAL,y
        bpl @e_next             ; bit 7 clear → not dirty
@e_hit: and #$7F
        sta dd_st
        jsr pass_match          ; preserves Y (= i)
        bne @e_next             ; other pass owns it — leave the dirty bit set
        ; Y is still i here: pass_match preserves it, and the split id[]
        ; halves are both indexed by i, so no X = 2*i recompute is needed.
        lda EXT2_ID_LO,y
        sta dd_oid
        lda EXT2_ID_HI,y
        sta dd_oid+1
        lda dd_st
        and #$40                ; positioned?
        bne @e_pos
        lda dd_band             ; band 0 owns every non-positioned object
        bne @e_next
        jsr e_consume
        jsr dispatch_oid        ; draw/erase by dd_pass (clobbers X/Y)
        jmp @e_next
        ; Positioned: same band rule as the compact loop — resolve the row
        ; BEFORE consuming the dirty bit so a deferral keeps it.
@e_pos: jsr find_pos            ; C=1 found (clobbers X/Y, uses ptr1)
        bcc @e_gone
        lda OID_POS_ROW
        beq @e_want0
        lda #1
        bne @e_cmp              ; (always)
@e_want0:
        lda #0
@e_cmp: cmp dd_band
        bne @e_next             ; wrong band -> DEFER, dirty bit still set
        jsr e_consume
        jsr do_pos_blit         ; (clobbers X/Y)
        jmp @e_next
@e_gone:
        lda dd_band
        bne @e_next
        jsr e_consume
@e_next:
        inc dd_ei
        jmp @e_loop

        ; redraw_live: live nibble triggers, dirty bit ignored (Y is still i).
@e_forced:
        lda EXT2_VAL,y
        and #$0F
        beq @e_next             ; not live
        cpx #2                  ; X still holds dd_force
        bne @e_forced_ok        ; mode 1: every live object
        lda EXT2_VAL,y
        and #$40
        beq @e_next             ; mode 2: POSITIONED only
@e_forced_ok:
        lda EXT2_VAL,y
        jmp @e_hit
@e_done:
        rts

; e_consume — clear the EXT2 dirty bit of the entry at index dd_ei.  Y is
; recomputed because find_pos / the blits clobber it.  Defined AFTER scan_ext2
; because a global label ends ca65's cheap-local (@) scope: putting it in the
; middle orphaned every @e_* label below it.
e_consume:
        ldy dd_ei
        lda dd_st
        sta EXT2_VAL,y
        rts
