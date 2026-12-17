; SCUMM64 — OP_DRAW_OBJECT body, relocated to Bank 18
; ============================================================
; This is the hit-box reposition handler for OP_DRAW_OBJECT (0x05), in Bank
; 18 to save Bank 17 space.  SCUMM64's
; drawObject repositions a RoomObject's hit-box / walk-to point at runtime
; (metaroom pseudo-rooms); it does NOT draw pixels.
;
; It is a pure RAM/zero-page leaf — zero calls into Bank-17 ROM — which is
; exactly why it relocates cleanly: Bank-18 code cannot JSR back into
; Bank-17 ROM.  The VM C dispatcher (vm_rom.c, OP_DRAW_OBJECT case) stages
; the 5 params into the comm bytes below, sets FUNC_ID = CONV_FUNC_DRAW_OBJECT
; ($CF07), and `jsr $1D00` (the Bank-17→18 cart-on trampoline); the Bank-18
; dispatcher (bmptext_dispatch.s) routes here.  The dispatcher's conv path
; does NOT redirect the cc65 sp, which is fine — this body uses no cc65
; runtime/stack.  PC advance (#6) stays caller-side in vm_rom.c.
;
; Param placement (must match vm_rom.c's staging stores and survive a
; coarse-scroll blit — see the original note in vm_fetch.s history):
;   $02BF-$02C3  obj_lo/hi, x_lo/hi, y   (kept clear of the wide-scroll
;                HELPER_BMP/SCR_COL/ROWS helper at $0281-$0285)
;   $0288-$028A  delta_x lo/hi, delta_y  (scratch; written and read
;                synchronously within this one call, no interleaving)
; ============================================================

.export _conv_draw_object_impl
.import _conv_set_state_impl          ; Bank-18 setState body (conv_set_state.s)

.include "game_limits.inc"            ; GS_CONV_SCRATCH1/2_ADDR

ZP_PTR_LO               = $F7         ; free zero-page from Bank 18's view
ZP_PTR_HI               = $F8         ; (bank-18 cc65 ZP is $02-$1B)
ZP_TMP                  = $F9         ; scan temp (conv_set_state's SS_TMP;
                                      ; not live until the tail call)
CURRENT_ROOM_OBJECTS_LO = $CF18
CURRENT_ROOM_OBJECTS_HI = $CF19
VM_DRAWOBJ_OBJ_LO       = $02BF
VM_DRAWOBJ_OBJ_HI       = $02C0
VM_DRAWOBJ_X_LO         = $02C1
VM_DRAWOBJ_X_HI         = $02C2
VM_DRAWOBJ_Y            = $02C3
VM_DRAWOBJ_DELTA_X_LO   = $0288
VM_DRAWOBJ_DELTA_X_HI   = $0289
VM_DRAWOBJ_DELTA_Y      = $028A

.segment "CODE"

_conv_draw_object_impl:
        ; $FFFF in the obj comm bytes is the VAR-FORM sentinel (OP_DRAW_OBJECT_V,
        ; vm_rom.c): the VM popped the real object id to VM_GLOBAL_VAL_LO/HI and
        ; could not afford to stage it — Bank 17 is byte-exact full.  Resolve it
        ; out of line in the ROMH half, where there is room; ROML pays 3 bytes.
        lda VM_DRAWOBJ_OBJ_LO
        and VM_DRAWOBJ_OBJ_HI
        cmp #$FF
        bne :+
        jsr _conv_resolve_var_obj
:
        ; x_hi = $FF is the VAR-POSITION sentinel (no room is 64 K px wide):
        ; drawObject(obj, <var x>, <var y>).  The converter has already left
        ; the SCUMM64 x (cells * 4) in the first converter-scratch global and
        ; the y (cells * 8) in the second, statement-adjacent, so nothing can
        ; have touched them (tools/convert/scumm2mi64/ls.py draw_object).  MI2's card
        ; drawer raises the picked card this way (room 32 LS_205).
        lda VM_DRAWOBJ_X_HI
        cmp #$FF
        bne @xy_ok
        lda GS_CONV_SCRATCH1_ADDR
        sta VM_DRAWOBJ_X_LO
        lda GS_CONV_SCRATCH1_ADDR+1
        sta VM_DRAWOBJ_X_HI
        lda GS_CONV_SCRATCH2_ADDR
        sta VM_DRAWOBJ_Y
@xy_ok:
        lda CURRENT_ROOM_OBJECTS_LO
        sta ZP_PTR_LO
        lda CURRENT_ROOM_OBJECTS_HI
        sta ZP_PTR_HI
        ora ZP_PTR_LO
        bne @do_scan                  ; null table -> rts
@do_ret:
        rts

        ; v8: the long table ran out.  Its 11-byte terminator is followed by
        ; the scenery short-row table (build_room.py puts it there precisely so
        ; this scan can continue with no pointer and no arithmetic), so hand
        ; ZP_PTR — still aimed AT the terminator — to the ROMH18 continuation.
        ; Kept out of line to save Bank-18 ROML; same split conv_drawfamily.s
        ; uses.
@do_scenery:
        jmp _conv_draw_scenery

@do_scan:
        ; Read obj_id at ptr+0/1
        ldy #0
        lda (ZP_PTR_LO),y
        sta ZP_TMP                    ; temp for compare ($F9, free here —
                                      ; conv_set_state's SS_TMP, not yet live)
        iny
        lda (ZP_PTR_LO),y
        ; end-of-table marker is obj_id == 0 (both bytes 0)
        ora ZP_TMP
        beq @do_scenery               ; (backward, in range)

        ; Compare with target obj_id
        lda ZP_TMP
        cmp VM_DRAWOBJ_OBJ_LO
        bne @do_next
        ldy #1
        lda (ZP_PTR_LO),y
        cmp VM_DRAWOBJ_OBJ_HI
        bne @do_next

        ; --- Match: compute delta_x = new_x - cur_x ---
        ldy #2                          ; cur_x lo offset
        sec
        lda VM_DRAWOBJ_X_LO
        sbc (ZP_PTR_LO),y
        sta VM_DRAWOBJ_DELTA_X_LO
        iny                             ; cur_x hi offset
        lda VM_DRAWOBJ_X_HI
        sbc (ZP_PTR_LO),y
        sta VM_DRAWOBJ_DELTA_X_HI

        ; Store new x to cur_x
        ldy #2
        lda VM_DRAWOBJ_X_LO
        sta (ZP_PTR_LO),y
        iny
        lda VM_DRAWOBJ_X_HI
        sta (ZP_PTR_LO),y

        ; --- delta_y = new_y - cur_y (8-bit) ---
        ldy #4                          ; cur_y offset
        sec
        lda VM_DRAWOBJ_Y
        sbc (ZP_PTR_LO),y
        sta VM_DRAWOBJ_DELTA_Y

        ; Store new y to cur_y
        ldy #4
        lda VM_DRAWOBJ_Y
        sta (ZP_PTR_LO),y

        ; --- walk_x += delta_x (offsets 8/9, 16-bit) ---
        ldy #8
        clc
        lda (ZP_PTR_LO),y
        adc VM_DRAWOBJ_DELTA_X_LO
        sta (ZP_PTR_LO),y
        iny
        lda (ZP_PTR_LO),y
        adc VM_DRAWOBJ_DELTA_X_HI
        sta (ZP_PTR_LO),y

        ; --- walk_y += delta_y (offset 10, 8-bit two's-complement) ---
        ldy #10
        clc
        lda (ZP_PTR_LO),y
        adc VM_DRAWOBJ_DELTA_Y
        sta (ZP_PTR_LO),y

        ; --- SCUMM drawObject also DRAWS: putState(obj, 1) + render ---
        ; Mark the object
        ; visible + POSITIONED (state bit 6) + dirty via the Bank-18 setState
        ; body (same bank — direct jsr; params in the $02F1 comm bytes; the
        ; impl ORs in the dirty bit $80 itself).  The per-frame drain
        ; (objimg_draw_dirty) sees bit 6 and blits the image at the
        ; RoomObject position stored above (positioned blit, objimg_draw.s
        ; mode 3) instead of the baked cells.  Pieces parked off-screen
        ; (x*8 >= BM width) fall out via the blit's column filter.
        lda VM_DRAWOBJ_OBJ_LO
        sta $02F1                       ; VM_SS_OBJ_LO
        lda VM_DRAWOBJ_OBJ_HI
        sta $02F2                       ; VM_SS_OBJ_HI
        lda #$41                        ; state 1 | positioned (bit 6)
        sta $02F3                       ; VM_SS_VALUE
        jmp _conv_set_state_impl        ; tail call — its rts returns to the
                                        ; Bank-18 dispatcher

@do_next:
        ; ptr += 11 (RoomObject record size)
        clc
        lda ZP_PTR_LO
        adc #11
        sta ZP_PTR_LO
        bcc :+
        inc ZP_PTR_HI
:       jmp @do_scan


; ============================================================================
; _conv_draw_scenery — OP_DRAW_OBJECT against a v8 scenery SHORT row.
;
; Entered from the long scan above with ZP_PTR aimed at the object table's
; 11-byte terminator.  The scenery table starts immediately after it (see
; docs/room_bundles.md "Scenery table"), so there is no pointer to load and no
; base to compute: step over the terminator and rescan with stride 5.
;
; A short row is `obj_id u16 | x u16 | y u8` — byte-identical to the first five
; bytes of a long row, so the id compare (offsets 0/1) and the x/y stores
; (offsets 2/3/4) below are the same instructions the long path uses.  What is
; deliberately ABSENT is the walk_x/walk_y shift: a short row has no walk
; point, and build_room.py only shortens a row when nothing can ever read one
; (no name, no verb script, no authored walk-to, not in position_targets.json).
; ScummVM's v4 o5_drawObject DOES shift walk_x by the draw delta and MI1's
; forest crossing depends on it (obj 668, getDist<=16) — which is exactly why
; obj 668 keeps a long row and never reaches this code.  The delta itself is
; therefore not computed here at all.
;
; Lives in CONVDRAW (Bank 18 ROMH) to save Bank-18 ROML, which pays only
; the 3-byte jmp.  Ends the same way the
; long path does — tail call into _conv_set_state_impl with state $41
; (visible | POSITIONED), which is in ROML CODE and reachable because both
; halves of the bank are mapped in 16K mode.
; ============================================================================

; Bundle RAM base $0C20 + header byte 44 = v8 scenery row count (0 on v7 and on
; any v8 room with no short rows).  Hardcoding the header address matches how
; the rest of the engine reads this header (vm_rom.c's $0C20+41 ls_table_offset,
; verb_dispatch.s's $0C41 name_table_offset).
BUNDLE_SCENERY_COUNT    = $0C4C       ; = bundle RAM $0C20 + header byte 44

.segment "CONVDRAW"

_conv_draw_scenery:
        lda BUNDLE_SCENERY_COUNT
        beq @cs_ret                   ; v7 room, or no short rows -> done

        ; Step over the long table's 11-byte terminator.
        clc
        lda ZP_PTR_LO
        adc #11
        sta ZP_PTR_LO
        bcc @cs_scan
        inc ZP_PTR_HI

@cs_scan:
        ldy #0
        lda (ZP_PTR_LO),y
        sta ZP_TMP
        iny
        lda (ZP_PTR_LO),y
        ora ZP_TMP
        beq @cs_ret                   ; 2-byte zero terminator -> not here

        lda ZP_TMP
        cmp VM_DRAWOBJ_OBJ_LO
        bne @cs_next
        ldy #1
        lda (ZP_PTR_LO),y
        cmp VM_DRAWOBJ_OBJ_HI
        bne @cs_next

        ; --- Match: store the new x (offsets 2/3) and y (offset 4) ---
        ldy #2
        lda VM_DRAWOBJ_X_LO
        sta (ZP_PTR_LO),y
        iny
        lda VM_DRAWOBJ_X_HI
        sta (ZP_PTR_LO),y
        ldy #4
        lda VM_DRAWOBJ_Y
        sta (ZP_PTR_LO),y

        ; --- SCUMM drawObject also DRAWS: putState(obj, 1) + render ---
        lda VM_DRAWOBJ_OBJ_LO
        sta $02F1                       ; VM_SS_OBJ_LO
        lda VM_DRAWOBJ_OBJ_HI
        sta $02F2                       ; VM_SS_OBJ_HI
        lda #$41                        ; state 1 | positioned (bit 6)
        sta $02F3                       ; VM_SS_VALUE
        jmp _conv_set_state_impl        ; tail call — rts returns to the
                                        ; Bank-18 dispatcher

@cs_next:
        clc
        lda ZP_PTR_LO
        adc #5                          ; scenery row size
        sta ZP_PTR_LO
        bcc @cs_scan
        inc ZP_PTR_HI
        jmp @cs_scan

@cs_ret:
        rts

; ----------------------------------------------------------------------------
; _conv_resolve_var_obj — OP_DRAW_OBJECT_V's object id, popped by the VM into
; VM_GLOBAL_VAL_LO/HI ($CF5B/$CF5C), copied into the drawObject comm bytes.
; Out of line in CONVDRAW (ROMH) purely for space: Bank-18 ROML is byte-tight.
; ----------------------------------------------------------------------------
VM_GLOBAL_VAL_LO        = $CF5B
VM_GLOBAL_VAL_HI        = $CF5C

.segment "CONVDRAW"

_conv_resolve_var_obj:
        lda VM_GLOBAL_VAL_LO
        sta VM_DRAWOBJ_OBJ_LO
        lda VM_GLOBAL_VAL_HI
        sta VM_DRAWOBJ_OBJ_HI
        rts
