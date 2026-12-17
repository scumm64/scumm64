; SCUMM64 — drawObject "same-bbox family" clear, Bank 18 ROMH.
; ============================================================
; ScummVM o5_drawObject (engines/scumm/script_v5.cpp) ends with:
;
;     x = od->x_pos; y = od->y_pos; w = od->width; h = od->height;
;     i = _numLocalObjects - 1;
;     do {
;         if (_objs[i].obj_nr && _objs[i].x_pos == x && _objs[i].y_pos == y &&
;             _objs[i].width == w && _objs[i].height == h)
;             putState(_objs[i].obj_nr, 0);
;     } while (--i);
;     putState(obj, state);
;
; i.e. drawing an object first resets to state 0 EVERY object in the room whose
; hit-box rectangle is byte-identical to the drawn one's.  That is what makes
; SCUMM's canonical ambient-animation idiom terminate — the frame-objects of one
; animation are stacked at the same rectangle, so drawing one "un-draws" its
; siblings:
;
;     Local[1] = Local[0] + getRandomNr(2);       ; 3 stacked frame objects
;     unless (getState(Local[1]) == 0) goto top;  ; only draw an unused frame
;     drawObject(Local[1],255,255);               ; <-- clears the family, then
;     breakHere();                                ;     sets THIS one to state 1
;     goto top;
;
; SCUMM64 converted drawObject to a plain setState(obj,1) and had no family clear,
; so after one pass every frame object was latched at state 1, the getState
; guard never passed again and the animation froze forever (room 31's three
; torches: objects 424-426 / 427-429 / 430-432, three families of three at
; identical rectangles).  Animations whose script does NOT guard on getState
; (e.g. the SCUMM Bar fireplace, LF_028 LS_200) were unaffected — which is why
; only some rooms showed the bug.
;
; Reached from _conv_set_state_impl (gfx/conv_set_state.s) on the converter's
; $FD "this setState came from drawObject" state sentinel — a plain
; setState(obj,N) must NOT clear anything (ScummVM's o5_setState is just
; putState).  See tools/convert/scumm2mi64/opcodes.py STATE_DRAWOBJ.
;
; WHY A BAKED TABLE AND NOT A RUNTIME RECTANGLE SCAN
; --------------------------------------------------
; The obvious port — walk the runtime RoomObject table and compare (x,y,w,h) —
; does not work: SCUMM64's room bundles only carry objects that have a hit-box or
; a script.  Pure-image animation frames (room 31's 424-432, the bar's 325-327)
; are NOT in that table at all; they exist only as objimg blobs in a cart bank
; that Bank-18 code cannot map without unmapping itself.  So the equivalence
; classes are computed at BUILD time from the same rectangles ScummVM compares
; (`data/<game>/rooms/*/objects.json` x/y/width/height) and baked into this
; bank as a table — engine-agnostic data, no game constant in the engine.
;
; TABLE LAYOUT IS ABI (build_crt.py build_family_table / FAMILY_OFF, and the
; DRAWFAM segment start in gfx/bmptextcode.cfg):
;
;   table  := block* $00
;   block  := room u8, skip u8, family* $00       ; skip = bytes after `skip`,
;   family := count u8, (id u16 LE) * count       ;        i.e. to the next block
;
; Rooms are keyed by the `_current_room` mirror at ACTOR_ROOM_TABLE+0 ($CEE6;
; readable in every bank context; the real `current_room` lives in the
; $A000-$BFFF cart-shadow and would read back as cart bytes here).  A room with
; no same-rectangle objects gets no block, and an id in no family clears
; nothing — both fall through to the plain setState.
;
; Pure RAM/ROM leaf: reads this bank's table plus the object-state stores
; ($1DF4 unified table / $0058+$CB57+$0BC7 EXT2 side table, none of them in
; cart-shadowed).  Clears are state writes with NO dirty bit: ScummVM's
; putState does not queue a redraw either (only the drawn object is added to
; the draw queue), and arming dirty here would make the objimg drain ERASE a
; sibling after the new frame was blitted — the drain walks obj_state ascending
; and EXT2 in insertion order, so the erase can land after the draw.  The new
; frame covers the old pixels because the rectangles are identical, which is
; exactly why they qualified as a family.
;
; Scratch discipline (same convention as conv_set_state.s / conv_untouch.s /
; conv_drawobj.s — free from Bank 18's view during a VM opcode):
;   $F7/$F8      table cursor (conv_set_state's SS_PTR, not live until this
;                routine returns; saved across persist_set_hook, which owns
;                $F7-$F9 itself)
;   $02F1-$02F3  the SETSTATE comm bytes are re-staged per cleared sibling and
;                restored before returning (see drawobj_family_clear)
; No fixed-address RAM scratch of its own — nothing here can collide with the
; $0288-$028A bytes conv_drawobj and conv_untouch already share.
; ============================================================

.export drawobj_family_clear
.import persist_set_hook        ; persistent ext-state overlay (conv_persist.s)

FAM_PTR_LO = $F7                ; table cursor (conv_set_state SS_PTR_LO)
FAM_PTR_HI = $F8

VM_SS_OBJ_LO = $02F1            ; SETSTATE comm (vm_fetch.s _vm_op_setstate)
VM_SS_OBJ_HI = $02F2
VM_SS_VALUE  = $02F3
; ACTOR_ROOM_TABLE+0 ($CEE6) = actor_room[0], which game_change_room.s keeps as the
; _current_room mirror (actor 0 is unused) — same name as there so the
; alias guard sees one symbol, not two.
ACTOR_ROOM_TABLE = $CEE6

OBJ_STATE_BASE    = $1DF4       ; obj_state[id].state = base + id*2
OBJ_STATE_BASE_HI = $1EF4       ; +$100 arm for id*2 >= 256
EXT2_ID_LO = $0058              ; u8 id_lo[40] ($0058-$007F, zero page)
EXT2_ID_HI = $CB57              ; u8 id_hi[40] ($CB57-$CB7E) — identity ids >= MAX_OBJECTS
EXT2_VAL = $0BC7                ; u8  val[40] ($0BC7-$0BEE)
EXT2_CNT = $0BEF
.include "game_limits.inc"      ; MAX_OBJECTS

; ---------------------------------------------------------------------------
; The table itself.  Pinned at $A400 by the DRAWFAM segment; build_crt.py
; overwrites this placeholder with the real blocks.  The placeholder is a bare
; end-of-table marker so an unpatched link (engine-only builds) is still a
; well-formed empty table rather than $FF fill.
; ---------------------------------------------------------------------------
.segment "DRAWFAM"
drawfam_table:
        .byte 0

.segment "CONVDRAW"

; void drawobj_family_clear(void)
; Object id staged in VM_SS_OBJ_LO/HI, state in VM_SS_VALUE.
drawobj_family_clear:
        ; Gate: only a drawObject-sourced setState clears anything.  Tested
        ; here rather than at the (Bank-18 ROML) call site — that segment is
        ; the byte-starved one.  $FD becomes a plain state 1 for the rest of
        ; _conv_set_state_impl.
        lda     VM_SS_VALUE
        cmp     #$FD
        beq     :+
        rts
:
        ; The per-sibling putState re-stages the SETSTATE comm bytes (they are
        ; the id channel for both persist_set_hook and clear_staged_state), so
        ; park the drawn object's id on the stack and restore it on the way out
        ; — _conv_set_state_impl reads it again the moment this returns.
        lda     VM_SS_OBJ_LO
        pha
        lda     VM_SS_OBJ_HI
        pha

        lda     #<drawfam_table
        sta     FAM_PTR_LO
        lda     #>drawfam_table
        sta     FAM_PTR_HI

        ; --- find this room's block ---
@blk:   ldy     #0
        lda     (FAM_PTR_LO),y
        beq     @done                   ; room 0 -> end of table
        cmp     ACTOR_ROOM_TABLE
        beq     @room
        iny
        lda     (FAM_PTR_LO),y          ; skip count -> next block header
        clc
        adc     #2
        jsr     fam_advance
        jmp     @blk
@room:  lda     #2                      ; step over room + skip bytes
        jsr     fam_advance

        ; --- find the family holding the drawn id ---
@fam:   ldy     #0
        lda     (FAM_PTR_LO),y          ; member count
        beq     @done                   ; 0 -> end of this room's families
        tax
        ldy     #1
@id:    lda     (FAM_PTR_LO),y
        cmp     VM_SS_OBJ_LO
        bne     @idnx
        iny
        lda     (FAM_PTR_LO),y
        dey
        cmp     VM_SS_OBJ_HI
        beq     @hit
@idnx:  iny
        iny
        dex
        bne     @id
        tya                             ; Y = 1 + 2*count -> next family
        jsr     fam_advance
        jmp     @fam

        ; --- putState(member, 0) for every member, drawn object included
        ; (_conv_set_state_impl re-sets it to 1 the moment this returns —
        ; exactly ScummVM's trailing putState(obj, state)) ---
@hit:   ldy     #0
        lda     (FAM_PTR_LO),y
        tax                             ; X = member count
        ldy     #1
@clr:   lda     (FAM_PTR_LO),y
        sta     VM_SS_OBJ_LO
        iny
        lda     (FAM_PTR_LO),y
        sta     VM_SS_OBJ_HI
        iny
        lda     #0
        sta     VM_SS_VALUE
        txa                             ; clear_member eats X/Y and $F7-$F9
        pha
        tya
        pha
        lda     FAM_PTR_LO
        pha
        lda     FAM_PTR_HI
        pha
        jsr     clear_member
        pla
        sta     FAM_PTR_HI
        pla
        sta     FAM_PTR_LO
        pla
        tay
        pla
        tax
        dex
        bne     @clr

@done:  pla                             ; restore the drawn object + state 1
        sta     VM_SS_OBJ_HI
        pla
        sta     VM_SS_OBJ_LO
        lda     #1
        sta     VM_SS_VALUE
        rts

; FAM_PTR += A
fam_advance:
        clc
        adc     FAM_PTR_LO
        sta     FAM_PTR_LO
        bcc     :+
        inc     FAM_PTR_HI
:       rts

; ---------------------------------------------------------------------------
; clear_member — putState(obj, 0) for the object staged in VM_SS_OBJ_LO/HI.
; Runs the persistent-overlay capture first (conv_persist.s: an allowlisted
; object's cross-room state must follow the clear, or a later getState would
; answer from a stale overlay and re-freeze the very loop this fixes), then
; writes the state store.
;
; Writes the state byte ONLY: bit 6 (conv_drawobj's "positioned" flag) is
; preserved exactly as _conv_set_state_impl preserves it, and bit 7 (dirty) is
; deliberately left clear (see header).  Identity ids >= MAX_OBJECTS live in
; the EXT2 side table; a miss there means the state is already 0.
; ---------------------------------------------------------------------------
clear_member:
        jsr     persist_set_hook
        lda     VM_SS_OBJ_HI            ; id hi
        bne     @ext                    ; id >= 256 -> EXT2
        lda     VM_SS_OBJ_LO            ; id lo
        cmp     #MAX_OBJECTS
        bcs     @ext                    ; [MAX_OBJECTS..255] has no slot either
        asl     a                       ; id*2, C = bit 8
        tax
        bcs     @hi
        lda     OBJ_STATE_BASE,x
        and     #$40
        sta     OBJ_STATE_BASE,x
        rts
@hi:    lda     OBJ_STATE_BASE_HI,x
        and     #$40
        sta     OBJ_STATE_BASE_HI,x
        rts

        ; EXT2 arm (identity ids >= MAX_OBJECTS).  Y = i is the ONLY loop
        ; state — no RAM compare temps, and no X = 2*i shadow cursor: since
        ; 2026-09-20 id[] is split into lo/hi halves that share the index i,
        ; so the txa/lsr recoveries this loop used to need are gone.
@ext:   ldy     #0
@eloop: cpy     EXT2_CNT
        bcs     @eret                   ; not present -> already state 0
        lda     EXT2_ID_LO,y
        cmp     VM_SS_OBJ_LO
        bne     @enext
        lda     EXT2_ID_HI,y
        cmp     VM_SS_OBJ_HI
        beq     @efound
@enext: iny
        bne     @eloop                  ; count <= 40 -> Y never wraps
@eret:  rts
@efound:
        lda     EXT2_VAL,y
        and     #$40                    ; keep positioned bit, drop state+dirty
        sta     EXT2_VAL,y
        rts
