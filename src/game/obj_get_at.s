; obj_get_at.s — hand-asm conversion of objects.c:obj_get_at()
;
; Point-in-hotspot object picker: given game coords (game_x, game_y), return a
; pointer to the FIRST RoomObject in current_room_objects whose hotspot contains
; the point and which is currently selectable (touchable + owned-by-room /
; always-visible).  SCUMM returns the FIRST match (ScummVM findObject returns
; from inside its loop); overlap priority comes from the room's authored OC
; order, which convert_room.py preserves in objects.json.
;
; Converted from C to reclaim MAIN RAM (cc65 emitted 353 B for this
; codegen-bound loop).
; The untouchable-mask test is inline so this stays a PURE LEAF
; — no C calls, so cc65 ZP temps are free scratch after the entry popax.
;
; C semantics preserved exactly:
;   - X/right comparisons are 16-bit; all operands are bounded non-negative
;     (< 32768), so unsigned 16-bit compares match the C signed int compares.
;   - game_y > 255 OR negative (hi byte != 0) can never match any hotspot
;     (obj_y in 0..143, obj_bottom is a u8), so we early-return NULL — exactly
;     what the C loop would yield for every object.
;   - obj_bottom = (obj_y + h) truncated to u8 (C assigns to `u8 obj_bottom`),
;     so the add ignores carry.
;
; The C original also skipped "trigger-only" objects (walk_x==0 && walk_y==0).
; That test was DELETED — ScummVM's findObject has no such rule and
; it silently removed 27 objects' hotspots, the map screens' boat-mode edge
; exits among them.  See the note at @inside below.

.export _obj_get_at

.importzp ptr1, ptr2, ptr3, tmp1, tmp2, tmp3, tmp4, sreg
.import popax
.import _obj_state

; current_room_objects pointer lives at $CF18/$CF19 (objects.h macro). Address
; inlined as a literal below — an existing symbol (CURRENT_ROOM_OBJECTS_LO) owns
; it, and a second named equate would trip the build's same-address alias gate.
; untouchable bitmask, indexed by object list index (obj_class.s)
UNTOUCH_BASE   = $CEC4
; structural constants — mirror objects.h (table sizes, not game data)
.include "game_limits.inc"
; MAX_OBJECTS from game_limits.inc (generated)
OWNER_ROOM     = $0F
; Room bundle RAM window (romcall.h).  Header byte 43 = parent-gate entry
; count, bytes 31-32 = obj_scripts_offset (the gate table ends there).
BUNDLE_RAM     = $0C20

; ZP scratch (leaf).  gy is stored before popax, so it must live in tmp1..tmp4
; ($22-$25) which popax preserves (proven by actor_get_at).  Everything else is
; set up AFTER popax and popax is never called again, so it is all free.
gy   = tmp4        ; game_y lo (hi asserted 0 at entry)
gx   = tmp1        ; game_x lo
gxh  = tmp2        ; game_x hi
idx  = tmp3        ; object list index (for untouchable mask)
obj  = ptr1        ; current RoomObject pointer (2)
best = ptr2        ; best match pointer (2), 0 = none
id   = ptr3        ; obj->obj_id (2)
; sreg / sreg+1 — per-iteration 16-bit scratch (obj_right, obj_bottom, id*3)

.rodata
bit_masks: .byte $01,$02,$04,$08,$10,$20,$40,$80

.code

; const RoomObject* obj_get_at(int game_x, int game_y)
;   fastcall: game_y in A=lo / X=hi ; game_x popped via popax
;   returns RoomObject* in A=lo / X=hi
_obj_get_at:
        sta     gy              ; game_y lo
        cpx     #0              ; game_y hi must be 0
        beq     @gy_ok          ; in [0..255] → proceed
        lda     #0              ; else no hotspot can match → return NULL
        tax
        rts
@gy_ok:
        jsr     popax           ; game_x → A=lo X=hi
        sta     gx
        stx     gxh

        lda     #0
        sta     best            ; best = NULL
        sta     best+1
        sta     idx

        lda     $CF18           ; obj = current_room_objects (pointer @ $CF18/19)
        sta     obj
        lda     $CF19
        sta     obj+1
        ora     obj             ; null pointer?
        bne     @loop           ; have objects → scan
        jmp     @done           ; none → return NULL

@loop:
        ; id = obj->obj_id ; obj_id == 0 marks end of list
        ldy     #0
        lda     (obj),y
        sta     id
        ldy     #1
        lda     (obj),y
        sta     id+1
        ora     id
        bne     @have_id        ; obj_id != 0 → process
        jmp     @done           ; obj_id == 0 → end of list
@have_id:

        ; --- X range: game_x >= obj->x ?  (obj->x @ +2, u16) ---
        lda     gx
        ldy     #2
        cmp     (obj),y         ; obj_x lo
        lda     gxh
        ldy     #3
        sbc     (obj),y         ; obj_x hi
        bcc     @miss           ; game_x < obj_x → miss

        ; --- obj_right = obj->x + obj->w  (w @ +5, u16) ---
        clc
        ldy     #2
        lda     (obj),y         ; obj_x lo
        ldy     #5
        adc     (obj),y         ; + w lo
        sta     sreg
        ldy     #3
        lda     (obj),y         ; obj_x hi
        ldy     #6
        adc     (obj),y         ; + w hi
        sta     sreg+1
        ; game_x < obj_right ?
        lda     gx
        cmp     sreg
        lda     gxh
        sbc     sreg+1
        bcs     @miss           ; game_x >= obj_right → miss

        ; --- Y range: game_y >= obj->y ?  (obj->y @ +4, u8) ---
        ldy     #4
        lda     gy
        cmp     (obj),y         ; obj_y
        bcc     @miss           ; game_y < obj_y → miss

        ; --- obj_bottom = (obj_y + h) & 0xFF  (h @ +7, u8) ---
        clc
        ldy     #4
        lda     (obj),y         ; obj_y
        ldy     #7
        adc     (obj),y         ; + h  (carry dropped = u8 truncation)
        sta     sreg            ; obj_bottom
        ; game_y < obj_bottom ?
        lda     gy
        cmp     sreg
        bcc     @inside         ; game_y < obj_bottom → inside hotspot
@miss:  jmp     @advance        ; trampoline: range branches above are >127 B
                                ; from @advance, so they hop through here.
@inside:

        ; ===== point is inside this hotspot =====
        ; NOTE: there is deliberately NO "walk point is (0,0) → skip" test here.
        ; ScummVM's findObject (object.cpp) has none, and an authored walk point
        ; of (0,0) is a normal SCUMM idiom for "this object decides where the ego
        ; goes" — the map screens' edge exits (room 2 objects 29/30/31 and their
        ; siblings in rooms 3-6) are class-10 objects whose SC_002 branch walks
        ; the ego to the CLICK point, and room 028's object 328 is class 8, whose
        ; branch does not walk at all.  A skip was added here on 2026-04-08
        ; to stop object 328 walking the ego to (0,0); the real cause
        ; was that SC_002's class branches had no class data to read yet, fixed
        ; by the class-table synthesis that landed 2026-04-30.  The skip cost 27
        ; objects their hotspot game-wide — every map edge exit among them, which
        ; left boat mode unable to leave a map screen.  Do not reintroduce it.
        ;
        ; skip untouchable (class 24) by list index (mask: obj_class.s):
        ; byte = UNTOUCH_BASE[idx>>3], bit = idx&7
        lda     idx
        lsr
        lsr
        lsr
        tay                     ; idx >> 3
        lda     idx
        and     #$07
        tax                     ; idx & 7
        lda     UNTOUCH_BASE,y
        and     bit_masks,x
        bne     @skip           ; untouchable → not selectable
        jmp     @gate           ; hop over the trampoline
@skip:  jmp     @advance        ; trampoline: the gate block below pushed
                                ; @advance out of branch range for the three
                                ; reject paths above and inside it.
@gate:

        ; ===== SCUMM parent gate (bundle v7) =====
        ; An object's OBHD can name a containment PARENT and the state that
        ; parent must be in; ScummVM's findObject walks the chain and only
        ; hit-tests `while ((_objs[b].state & 0xF) == a)`.  That is how the
        ; galley cupboard hides its cereal and the cabin cabinet hides the
        ; chest — no script is involved, so without this the child hotspot is
        ; live even with the container shut.  build_room.py flattens each
        ; chain into one entry per ancestor, so ALL entries carrying this
        ; object's index must pass.
        ;
        ; The table is 4 B/entry {room-object index, parent id lo, hi, state}
        ; and sits immediately before obj_scripts, so its base is derivable
        ; from the header alone — no staging RAM, nothing to go stale.  Nine
        ; rooms in the game have one; everywhere else byte 43 is 0 and this
        ; costs a load and a branch.
        lda     BUNDLE_RAM+43   ; gate entry count
        beq     @gate_ok
        clc                     ; sreg = BUNDLE_RAM + obj_scripts_offset
        lda     BUNDLE_RAM+31
        adc     #<BUNDLE_RAM
        sta     sreg
        lda     BUNDLE_RAM+32
        adc     #>BUNDLE_RAM
        sta     sreg+1
        lda     BUNDLE_RAM+43
        asl     a
        asl     a               ; 4*count (count <= 8)
        eor     #$FF            ; sreg -= 4*count, via two's complement so no
        sec                     ; ZP temp is needed (they are all live here)
        adc     sreg
        sta     sreg
        bcs     @g_nb
        dec     sreg+1
@g_nb:
        ldx     BUNDLE_RAM+43   ; X = entries left
@gloop:
        ldy     #0
        lda     (sreg),y        ; child room-object index
        cmp     idx
        bne     @gnext          ; not this object
        ldy     #1
        lda     (sreg),y        ; parent obj id lo (build asserts it is compact)
        asl     a               ; id*2 ; C = bit 8 of the offset
        bcc     @g_lo
        tay
        lda     _obj_state+$100,y   ; state byte, id*2 >= 256
        jmp     @g_cmp
@g_lo:  tay
        lda     _obj_state,y        ; state byte, id*2 < 256
@g_cmp: and     #$0F            ; ScummVM masks the state with 0xF
        ldy     #3
        cmp     (sreg),y        ; required parent state
        bne     @skip           ; parent not in that state → child is not there
@gnext:
        clc
        lda     sreg
        adc     #4
        sta     sreg
        bcc     @g_nc
        inc     sreg+1
@g_nc:  dex
        bne     @gloop
@gate_ok:

        ; --- selectable? id >= MAX_OBJECTS (always-visible room obj) → yes ---
        lda     id+1
        bne     @setbest        ; id >= 256 → >= MAX_OBJECTS
        lda     id
        cmp     #MAX_OBJECTS
        bcs     @setbest        ; id >= MAX_OBJECTS → always visible

        ; --- else owner check: obj_state[id].owner == OWNER_ROOM ---
        ; unified table: owner = _obj_state+1 + id*2 ; split on bit 8 of id*2.
        asl     a               ; A = (id*2) lo, C = (id*2) bit 8  (A was id)
        bcc     @olo
        tay
        lda     _obj_state+$101,y   ; id*2 >= 256 (_obj_state+1+256)
        jmp     @owner_cmp
@olo:
        tay
        lda     _obj_state+1,y      ; id*2 < 256
@owner_cmp:
        cmp     #OWNER_ROOM
        bne     @advance        ; owned (picked up) / not room → hidden

@setbest:
        ; FIRST match wins, matching ScummVM findObject (object.cpp), which
        ; `return`s inside its scan loop.  SCUMM64 used to keep scanning and take
        ; the LAST match on the theory that a small hotspot should beat its
        ; container — but SCUMM encodes that priority in the room's OC ORDER
        ; instead (authors list foreground detail before the background
        ; catch-all), and convert_room.py now preserves it.  With last-match,
        ; room 40's jungle rectangle and the unhealthy-looking man swallowed
        ; the rope and the note that sit on top of them.
        lda     obj             ; return this one
        ldx     obj+1
        rts

@advance:
        lda     obj             ; obj++  (sizeof RoomObject = 11)
        clc
        adc     #11
        sta     obj
        bcc     :+
        inc     obj+1
:       inc     idx
        jmp     @loop

@done:
        lda     best
        ldx     best+1
        rts
