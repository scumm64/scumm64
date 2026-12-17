; obj_state_val.s — hand-asm obj_get_state_val() / obj_get_state_raw() /
; obj_set_state_val() for the UNIFIED object-state table (object-model
; migration).
;
; Single whole-game table obj_state[MAX_OBJECTS], stride 2 {u8 state, u8 owner},
; pinned at $1DF4 (OBJ_CORE segment).  The old split (obj_state[40] core +
; obj_state_ext[18] + a linear ext_state table for ids >= 58) collapsed into
; this one array over a whole-game compact id space, and the per-slot room
; byte was dropped (served from ROM via obj_get_initial_room).
;
;   obj_id == 0 or obj_id >= MAX_OBJECTS  -> no slot: get returns 0, set no-ops.
;   0 < obj_id < MAX_OBJECTS              -> slot at $1DF4 + id*2.
;        get: return .state (raw) ; the masked wrapper AND #$1F hides the
;             conv_set_state.s dirty bit 7, conv_drawobj.s positioned bit 6
;             and conv_untouch.s's persistent class-24 reveal bit 5.
;        set: .state = value, PRESERVING positioned bit 6 (a drawObject-stamped
;             object must not revert to baked-position semantics); bit 7 in the
;             value additionally arms OBJ_DIRTY_FLAG so objimg_draw_dirty scans.
;
; id*2 can reach 470 (> 255), so slot addressing uses a ZP pointer
; (ptr1 = _obj_state + id*2), not an absolute,Y index.  Pure leaves — cc65 ZP
; temps are free scratch.
;
; FLAGS: the "id >= 256?" test at the top of both entry points must branch on a
; value this routine LOADED.  `stx idhi` sets no flags, so a bare `sta idlo /
; stx idhi / bne` branches on whatever Z the CALLER left behind — and cc65's
; ldaxi helper leaves Z from the LOW byte of the id, so every object with a
; nonzero low byte took the "id >= 256" path and read 0 out of the EXT2 side
; table.  That is what made the room-entry object pass see state 0 for every
; object in the room and draw nothing at room entry: the deserted bar's mugs,
; drawn by the dirty drain, were then blanketed by the same drain's erase of
; the pirate frames sharing their cells, and only came back on a scroll refill
; (obj_live_on reads obj_state itself).  Regression from the object-model migration, which
; dropped the `lda idhi` that used to set the flags.  Hence `txa`.

.export _obj_get_state_val
.export _obj_get_state_raw
.export _obj_set_state_val
.export _obj_is_in_inventory

.importzp ptr1, tmp1, tmp2, tmp3
.import popax
.import _obj_state

.include "game_limits.inc"      ; MAX_OBJECTS
.include "ego_bound.inc"        ; EGO_*: the actor the ego object represents

OBJ_DIRTY_FLAG = $CB44          ; objimg draw-queue arm (objects.h
                                ; OBJ_DIRTY_FLAG_ADDR; hand-synced literal)

; --- EXT2 side table for identity objects with id >= MAX_OBJECTS ---
; Restores runtime-computed-id drawObject/setState animations the object-model
; migration dropped (see conv_set_state.s for the full rationale).  Hand-synced
; layout (id_lo[] $0058-$007F, id_hi[] $CB57-$CB7E, val[]+cnt at $0BC7-$0BEF).
EXT2_SLOTS = 40                 ; id_lo[] $0058, id_hi[] $CB57, val[] $0BC7-$0BEE
EXT2_ID_LO = $0058              ; u8  id_lo[40] ($0058-$007F, zero page)
EXT2_ID_HI = $CB57              ; u8  id_hi[40] ($CB57-$CB7E)
EXT2_VAL   = $0BC7              ; u8  val[40] ($0BC7-$0BEE)
EXT2_CNT   = $0BEF              ; u8  count

; ZP scratch (leaf).  `state` is stored before popax in obj_set_state_val, so it
; lives in tmp1 ($22) which popax preserves (proven by actor_get_at).
state = tmp1
idlo  = tmp2
idhi  = tmp3
; ptr1  — resolved slot pointer

.code

; ---- resolve_slot(A = id_lo, 1..MAX-1) → ptr1 = &obj_state[id] ----
;   ptr1 = _obj_state + id*2.  Clobbers A.
resolve_slot:
        asl     a               ; A = (id*2) lo, C = (id*2) bit 8
        sta     ptr1            ; stash index lo
        lda     #0
        rol     a               ; A = index hi (0 or 1)
        clc
        adc     #>_obj_state
        sta     ptr1+1          ; base hi + index hi (low carry added next)
        lda     ptr1
        clc
        adc     #<_obj_state
        sta     ptr1
        bcc     @done
        inc     ptr1+1
@done:  rts

; ---- u8 obj_get_state_val(u16 obj_id) ----
;   fastcall: obj_id in A=lo / X=hi ; returns state & $1F in A (script-facing:
;   hides dirty bit 7, positioned bit 6 and the persistent class-24 reveal
;   bit 5).  obj_get_state_raw is the unmasked variant for engine-side checks.
;
;   $1F not $3F: a 2026-09-04 fix gave bit 5 to the persistent class-24 (untouchable)
;   override and taught the WRITE side to preserve it (mask $60), but left this
;   read mask at $3F — so every object that ever took a setClass(...,24-clear)
;   reported state | 32 to scripts.  The mansion door (room 36) is revealed
;   that way once the poodles are drugged; SC_025 then failed its
;   `getState(door) == 0` gate and the Open verb did nothing, and the Walk-to
;   handler's `getState(door) == 1` never loaded the foyer.  Visible states are
;   0..15 game-wide (every other reader masks $0F), so nothing legitimate lives
;   above bit 4.
_obj_get_state_val:
        jsr     _obj_get_state_raw
        and     #STATE_READ_MASK  ; $1F, or $0F (dialect state_read_nibble): see game_limits.inc
        ldx     #0
        rts

; ---- u8 obj_get_state_raw(u16 obj_id) ----
_obj_get_state_raw:
        sta     idlo
        txa                     ; id hi INTO A — see "FLAGS" note above
        sta     idhi
        bne     @get_ext        ; id >= 256 → EXT2 side table
        lda     idlo
        beq     @zero           ; id 0 → no slot
        cmp     #MAX_OBJECTS
        bcs     @get_ext        ; id >= MAX_OBJECTS → EXT2 side table
        jsr     resolve_slot    ; ptr1 = &slot
        ldy     #0
        lda     (ptr1),y        ; .state (raw)
        ldx     #0
        rts
@get_ext:
        ; linear search EXT2: Y = i (id[] split lo/hi) ; match -> val[i] (raw), miss -> 0
        ldy     #0
@gloop:
        cpy     EXT2_CNT
        bcs     @zero           ; i >= count → not found
        lda     EXT2_ID_LO,y
        cmp     idlo
        bne     @gnext
        lda     EXT2_ID_HI,y
        cmp     idhi
        beq     @gfound
@gnext:
        iny
        bne     @gloop          ; count <= SLOTS(40) → iny never wraps
@gfound:
        lda     EXT2_VAL,y      ; val[i] (raw; _obj_get_state_val masks $3F)
        ldx     #0
        rts
@zero:  lda     #0
        tax
        rts

; ---- void obj_set_state_val(u16 obj_id, u8 state) ----
;   fastcall: state (u8) in A ; obj_id popped via popax
_obj_set_state_val:
        sta     state           ; save before popax (tmp1 survives popax)
        ; Dirty-bit values (bit 7) must raise the objimg draw-queue flag or the
        ; early-out in objimg_draw_dirty would skip the drain.  Explicit AND —
        ; `sta` sets no flags and caller flags at entry are not the value's.
        and     #$80
        beq     :+
        lda     #1
        sta     OBJ_DIRTY_FLAG
:       jsr     popax           ; obj_id → A=lo X=hi
        sta     idlo
        txa                     ; id hi INTO A — see "FLAGS" note above
        sta     idhi
        bne     @set_ext        ; id >= 256 → EXT2 side table
        lda     idlo
        beq     @done           ; id 0 → no slot
        cmp     #MAX_OBJECTS
        bcs     @set_ext        ; id >= MAX_OBJECTS → EXT2 side table
        jsr     resolve_slot    ; ptr1 = &slot
        ; .state = state, PRESERVING the conv_drawobj.s positioned bit 6 (same
        ; rule as conv_set_state.s: a setState on a drawObject-stamped object
        ; must not revert it to baked-position semantics).  Non-positioned
        ; objects have bit 6 clear → no-op for them.
        ldy     #0
        lda     (ptr1),y
        ; $60 not $40: bit 6 is conv_drawobj's positioned flag, bit 5 is the
        ; PERSISTENT class-24 (untouchable) override — see obj_class.s
        ; _obj_seed_untouchable.  A later setState must not wipe the reveal.
        and     #$60
        ora     state
        sta     (ptr1),y
@done:  rts
@set_ext:
        ; linear search EXT2; Y = i (id[] split lo/hi) ; match -> val (keep bit 6);
        ; miss & count<SLOTS -> append; else drop.  Mirrors conv_set_state.s.
        ldy     #0
@sloop:
        cpy     EXT2_CNT
        bcs     @smiss          ; i >= count → append/drop
        lda     EXT2_ID_LO,y
        cmp     idlo
        bne     @snext
        lda     EXT2_ID_HI,y
        cmp     idhi
        beq     @sfound
@snext:
        iny
        bne     @sloop
@sfound:
        lda     EXT2_VAL,y
        ; $60 not $40: bit 6 is conv_drawobj's positioned flag, bit 5 is the
        ; PERSISTENT class-24 (untouchable) override — see obj_class.s
        ; _obj_seed_untouchable.  A later setState must not wipe the reveal.
        and     #$60            ; keep positioned bit 6
        ora     state
        sta     EXT2_VAL,y
        rts
@smiss:
        cpy     #EXT2_SLOTS     ; Y = count
        bcs     @done           ; table full → drop (conv_set_state.s counts ovf)
        lda     idlo
        sta     EXT2_ID_LO,y
        lda     idhi
        sta     EXT2_ID_HI,y
        lda     state
        sta     EXT2_VAL,y
        iny
        sty     EXT2_CNT        ; count++
        rts

; ----------------------------------------------------------------------------
; u8 __fastcall__ obj_is_in_inventory(u8 obj_id)   -- A = id.
; 1 when obj_state[id].owner == OWNER_PLAYER (1), else 0; ids 0 and
; >= MAX_OBJECTS are "no" (obj_get_state's NULL).  Hand-asm
; (50 B of C -> 30 B; MAIN).  obj_state is stride 2 {state, owner} at $1DF4
; (OBJ_CORE), so 2*id spans two pages: the asl carry picks the page.
; ----------------------------------------------------------------------------
.segment "CODE"

_obj_is_in_inventory:
        tax
        beq     @no
        cpx     #MAX_OBJECTS
        bcs     @no
        asl     a
        tay
        bcs     @hi
        lda     _obj_state+1,y          ; .owner, ids 1..127
        bcc     @chk                    ; always (asl left C=0)
@hi:    lda     _obj_state+257,y        ; .owner, ids 128..
@chk:   EGO_CMP                      ; OWNER_PLAYER (objects.h)
        bne     @no
        lda     #1
        ldx     #0
        rts
@no:    lda     #0
        ldx     #0
        rts
