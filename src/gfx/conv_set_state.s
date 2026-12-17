; SCUMM64 — synchronous OP_SETSTATE apply (visible states < $FE), Bank 18.
; ============================================================
; Mirrors obj_set_state_val(obj_id, state) so a visible-state setState is
; applied to obj_state DURING VM execution, instead of through the single-slot
; VM_PENDING_SETSTATE mailbox.  That mailbox is drained once per tick, so when
; an entry/boot script setStates many objects in one dispatch run (no yield
; between them) only the LAST survived — every other reveal was dropped and the
; room drew empty.  Same loss the $FE/$FF untouchable sentinels already dodge
; via synchronous apply (conv_untouch.s); this is the visible-state twin.
;
; Routing (identical to conv_untouch.s): vm_fetch.s _vm_op_setstate stages
; obj_id/value into the SETSTATE comm bytes, sets FUNC_ID = CONV_FUNC_SET_STATE
; ($59) and `jsr $1D00` — the cart-on Bank-17→18 trampoline.  vm_fetch.s ALSO
; posts the mailbox afterwards, so the game loop's reveal blit (B1) still fires;
; the redundant re-apply in process_pending_setstate is harmless (idempotent).
;
; Writes ONLY the .state byte (offset 0 of ObjectState{state,owner}) in the
; UNIFIED table (object-model migration):
;   0 < obj_id < MAX_OBJECTS  -> obj_state[id]  at $1DF4 + id*2
;   obj_id 0 or >= MAX_OBJECTS -> no slot: dropped (room-only object).
; The former split core/ext arrays + linear ext_state table collapsed into
; this one whole-game compact id space, so the linear table (and its full-table
; ovf_drops diagnostic) is gone.  Target is RAM below $8000 — never
; cart-shadowed while Bank 18 is mapped.  Pure RAM leaf; PC advance stays
; caller-side in vm_fetch.s.
;
; HAND-SYNCED ADDRESSES:
;   $02F1/$02F2  obj_id lo/hi   (staged by _vm_op_setstate)
;   $02F3        state value (< $FE)
;   $1DF4        obj_state[0]   (table base; id*2 stride)
;   $CB44        OBJ_DIRTY_FLAG — objimg draw-queue flag (objects.h
;                OBJ_DIRTY_FLAG_ADDR); set below so the game loop's
;                objimg_draw_dirty drain (which early-outs when the flag is
;                clear) knows to scan this tick.
; ============================================================

.export _conv_set_state_impl
.import persist_set_hook        ; persistent ext-state overlay (conv_persist.s)
.import drawobj_family_clear    ; ScummVM o5_drawObject same-bbox clear
.import objbits_clear_entry     ; rom/objbits_rom.s: an evicted EXT2 entry's bit
                                ; (conv_drawfamily.s, Bank-18 ROMH page tail)

SS_PTR_LO = $F7                 ; free ZP at this point (vm_fetch's ZP_PTR is done)
SS_PTR_HI = $F8
VM_SS_OBJ_LO = $02F1
VM_SS_OBJ_HI = $02F2
VM_SS_VALUE  = $02F3
OBJ_STATE_BASE = $1DF4          ; obj_state[MAX_OBJECTS], 2 B/entry
OBJ_DIRTY_FLAG = $CB44          ; objimg draw-queue arm (hand-synced literal)
; --- EXT2 side table for identity objects with id >= MAX_OBJECTS -----------
; The whole-game compact obj_state table only covers ids 1..MAX_OBJECTS-1.  But
; the standard SCUMM ambient-animation idiom `drawObject(Local[0])` where
; Local[0] is a RUNTIME-computed id (e.g. bar fireplace LS_200:
; Local[0]=getRandomNr(2)+325) converts to SETSTATE_VAR on a raw id the
; converter cannot compact.  Such objects are classifier "identity" (runtime
; id == scumm id, >= MAX_OBJECTS) and their objimg blobs live under that id, so
; they draw fine IF their state is stored.  The object-model migration
; dropped the raw-id linear ext table that used to hold them, so
; every such animation died game-wide.  This restores it as a small raw-id
; find/append table, in three pieces (it needs RAM below $D000):
; id_lo[40] $0058 (zero page), id_hi[40] $CB57, val[]+cnt+ovf $0BC7.
; Splitting id[] into lo/hi halves DELETED the X = 2*i shadow cursor from all
; six scan loops — every one of them already carried Y = i.
; HISTORY, worth one line so nobody retries it: id[] spent 2026-09-19 at
; $3FA0, on the reasoning that the VIC displays only 8000 of the bitmap
; window's 8192 bytes.  $3F40-$3FFF is written on every room load; id[] was
; wiped on entry and the SCUMM bar arrived empty.  Layout hand-synced
; with obj_state_val.s, objimg_dirty.s, objimg_draw.s, game_change_room.s,
; romcall.h.
EXT2_SLOTS = 40                 ; capacity (id_lo[] $0058, id_hi[] $CB57, val[]+cnt+ovf $0BC7-$0BF0)
EXT2_ID_LO = $0058              ; u8  id_lo[40] ($0058-$007F, zero page)
EXT2_ID_HI = $CB57              ; u8  id_hi[40] ($CB57-$CB7E)
EXT2_VAL   = $0BC7              ; u8  val[40] ($0BC7-$0BEE)
EXT2_CNT   = $0BEF              ; u8  count
EXT2_OVF   = $0BF0              ; u8  ovf_drops (saturating; a drop is a sizing bug)
; MAX_OBJECTS comes from game_limits.inc (generated)
.include "game_limits.inc"

.segment "CODE"

_conv_set_state_impl:
        ; --- $FD = "this setState is a drawObject" (converter sentinel,
        ; tools/convert/scumm2mi64/opcodes.py STATE_DRAWOBJ) ---------------------
        ; ScummVM's o5_drawObject resets to state 0 every object in the room
        ; whose hit-box rectangle equals the drawn one's, THEN putStates the
        ; drawn object.  Without that clear, SCUMM's stacked frame-object
        ; animation idiom (`if getState(frame)==0 drawObject(frame)`) latches
        ; every frame at state 1 after one pass and freezes forever — room 31's
        ; torches.  o5_setState has no such clear, hence the sentinel.  The
        ; whole test lives in the callee, to save Bank-18 ROML: it returns immediately unless
        ; the value is $FD, and rewrites it to a plain 1 when it is — so this
        ; runs BEFORE persist_set_hook and the overlay sees the real state.
        jsr drawobj_family_clear
        ; Persistent-overlay capture FIRST, while VM_SS_VALUE is still the
        ; clean script value (the hook masks $0F; the ora #$80 below would
        ; otherwise leak the dirty bit into the persisted state).  No-op
        ; for ids not in the converter allowlist — see conv_persist.s.
        jsr persist_set_hook
        ; Mark this object DIRTY (state bit 7) so the per-frame drain
        ; (objimg_draw_dirty) redraws it and clears the bit — a RAM-free draw
        ; queue so EVERY setState's object blits this frame, not just the last
        ; one the single $02F0 mailbox kept.  Visible states are 0..15, so
        ; bit 7 is free; obj_get_state_val masks it off for script-facing reads.
        lda VM_SS_VALUE
        ora #$80
        sta VM_SS_VALUE
        lda #1
        sta OBJ_DIRTY_FLAG             ; wake the objimg_draw_dirty drain
        lda VM_SS_OBJ_HI
        bne @linear                     ; id >= 256 -> EXT2 side table
        lda VM_SS_OBJ_LO
        beq @drop                       ; id 0 -> no slot
        cmp #MAX_OBJECTS
        bcs @linear                     ; id >= MAX_OBJECTS -> EXT2 side table
        ; --- unified array: $1DF4 + id*2 ---
        asl a                           ; A = (id*2) lo, C = (id*2) bit 8
        sta SS_PTR_LO
        lda #0
        rol a                           ; A = (id*2) hi (0/1)
        clc
        adc #>OBJ_STATE_BASE
        sta SS_PTR_HI
        lda SS_PTR_LO
        clc
        adc #<OBJ_STATE_BASE
        sta SS_PTR_LO
        bcc @store
        inc SS_PTR_HI
@store:
        ; .state = value, PRESERVING the conv_drawobj.s positioned bit 6 (a
        ; setState on a drawObject-stamped object must not revert it to
        ; baked-position semantics — the drain would erase at the baked bbox).
        ldy #0
        lda (SS_PTR_LO),y
        jsr ss_redundant_hide           ; bit 4 if hidden stays hidden
        lda (SS_PTR_LO),y
        ; $60 not $40: bit 6 is conv_drawobj's positioned flag, bit 5 is the
        ; PERSISTENT class-24 (untouchable) override — see obj_class.s
        ; _obj_seed_untouchable.  A later setState must not wipe the reveal.
        and #$60
        ora VM_SS_VALUE
        sta (SS_PTR_LO),y
@drop:  rts


; --- EXT2 side table: find id (Y=i; id[] is split lo/hi so one index serves);
;     match -> val |= state (keep bit 6);
;     miss & count<SLOTS -> append; else drop + bump ovf.  Mirrors the retired
;     linear ext table (obj_state_val.s @set_ext).  Identity ids >= MAX_OBJECTS.
@linear:
        ldy #0
@lloop:
        cpy EXT2_CNT
        bcs @lappend
        lda EXT2_ID_LO,y
        cmp VM_SS_OBJ_LO
        bne @lnext
        lda EXT2_ID_HI,y
        cmp VM_SS_OBJ_HI
        beq @lfound
@lnext:
        iny
        bne @lloop                      ; count <= SLOTS(40) -> iny never wraps
@lfound:
        lda EXT2_VAL,y
        jsr ss_redundant_hide           ; (keeps Y)
        lda EXT2_VAL,y                  ; keep positioned bit 6 (see @store)
        ; $60 not $40: bit 6 is conv_drawobj's positioned flag, bit 5 is the
        ; PERSISTENT class-24 (untouchable) override — see obj_class.s
        ; _obj_seed_untouchable.  A later setState must not wipe the reveal.
        and #$60
        ora VM_SS_VALUE
        sta EXT2_VAL,y
        rts
@lappend:
        cpy #EXT2_SLOTS
        bcs @lreuse                     ; table full -> look for a dead slot
        jsr @lstore
        iny
        sty EXT2_CNT                    ; count++
        rts
; Table full: take over a DEAD entry.  An entry is never freed inside a room,
; even at state 0, so the table fills with every frame id a room's animations
; ever touch, far more than are ever on at once (room 15 with the dam blown:
; ~50 ids, peak 20 live; the bar: 45 ids, peak ~17 — measured 2026-11-03).  A
; state-0 entry reads exactly like no entry, unless it still has something to
; say: dirty (bit 7, its erase is not drawn yet), positioned (bit 6) or the
; class-24 override (bit 5).  Bit 4 is unused.  Its object-state bit is cleared
; here because the room-exit sync will no longer see it.
@lreuse:
        ldy #0
@lscan: lda EXT2_VAL,y
        and #$EF
        beq @lvictim
        iny
        cpy #EXT2_SLOTS
        bne @lscan
        beq @ldrop                      ; always: every slot is live -> drop
@lvictim:
        jsr objbits_clear_entry         ; preserves Y
@lstore:
        lda #0                          ; a new entry was hidden before
        jsr ss_redundant_hide           ; (keeps Y)
        lda VM_SS_OBJ_LO
        sta EXT2_ID_LO,y
        lda VM_SS_OBJ_HI
        sta EXT2_ID_HI,y
        lda VM_SS_VALUE
        sta EXT2_VAL,y
        rts
@ldrop:
        inc EXT2_OVF                    ; saturating drop diagnostic
        bne @ldone
        dec EXT2_OVF
@ldone: rts

; ---- CONV_FUNC_PICKUP_STATE ($5E) ----
; o4_pickupObject's putState(obj, 1), applied SYNCHRONOUSLY at the PICKUP
; opcode: stage (obj, 1) from the pending-pickup byte the VM handler just
; wrote at $CF95 and fall into the normal sync setState body above.  This
; way a script's LATER setState on the same object wins — v4 self-image
; items compensate in their OC (`pickupObject(n); setState(me, 0)`), and
; with putState deferred to the game-loop drain it landed AFTER the OC's
; hide and re-drew the picked-up item (deserted-bar mugs).
; The main loop's inventory drain (VM_INV_DIRTY) handles owner+inventory only.
; Ids are u8 by the same constraint as the $CF95 mailbox itself.
.export _conv_pickup_state_impl
VM_PENDING_PICKUP = $CF95
_conv_pickup_state_impl:
        lda VM_PENDING_PICKUP
        sta VM_SS_OBJ_LO
        lda #0
        sta VM_SS_OBJ_HI
        lda #1
        sta VM_SS_VALUE
        jmp _conv_set_state_impl

; ss_redundant_hide — A = the object's stored state byte.  A state-0 write
; to an object that is already hidden (nibble 0, no erase pending) has
; nothing on screen to take away, so it is tagged with bit 4 (unused
; otherwise; EXT2's dead-slot test already ignores it) and the drain
; (objimg_dirty.s) skips the erase — unless the image is default-ON, i.e.
; drawn at room entry whatever its state says (objimg_draw.s).  Erasing
; anyway restored the object's BAKED background over whatever had been
; drawn there since: MI2 room 32's entry hides the never-shown raised card
; 320 (baked at the room's top-left, 128x80) a few frames after LS_201
; drew the cabinet pieces 328/329 into that corner, and wiped them.
; ScummVM redraws the dirty strips' objects; this avoids needing to.
ss_redundant_hide:
        and #$8F                        ; dirty + nibble of the old state
        bne @no
        lda VM_SS_VALUE
        and #$0F
        bne @no
        lda VM_SS_VALUE
        ora #$10
        sta VM_SS_VALUE
@no:    rts
