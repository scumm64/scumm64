; name_override.s — setObjectName's table, keyed by the FULL 16-bit object id.
;
; Two forms, by limits.object_names (game_limits.inc NAME_TABLE_BYTES):
;
; NAME_TABLE_BYTES > 0 (MI2): SCUMM's rule.  An object keeps its new name until
; a room is left, unless an actor owns it: ScummVM's killScriptsAndResources
; nukes, on every room change, the names of objects owned by a room (15) or by
; no one (0).  Room scripts reapply their own renames on entry (MI2's voodoo
; shop jars, room 14's "laundry guy"), so what has to last is the carried item:
; the mud bucket, the spit paper, money.  name_override_room_change does the
; nuke; game.c calls it before each room change, so the table holds this
; room's names plus the carried ones.  With NAME_TABLE_SAVED the table sits in
; MAIN (LOWCODE), which the save code can read inside the IEC window, and
; saveload.s writes it as its last region: a carried item keeps its name across
; a cart swap.  The text is stored, not a message id, because the room that set
; a name may not be on the next cart.
;
;   name_table = {u8 used, heap[NAME_TABLE_BYTES <= 255]}; the heap holds packed
;   entries {id_lo, id_hi, text, NUL}, oldest first, text at most 31 chars (the
;   $03C0 name buffer).  When a name does not fit, the oldest name of an object
;   no actor owns goes first, then the oldest of all.
;   tools/tests/test_name_override.py runs this code against a model.
;
; NAME_TABLE_BYTES = 0 (MI1, Loom, Indy3): four fixed 31-char slots in BSS,
; unsaved, never pruned; a fifth name overwrites slot 0.  Smaller than the
; form above, which MI1's debug build cannot fit.
;
; Before 2026-11-07 every game had the 4-slot form, and MI2 lost names: of the
; voodoo shop's ten jars at most four kept their labels, and a cart swap reset
; every carried item.  (Earlier still, a C table keyed by the id's low byte:
; room 4's "river", pool id 40059 = $9C7B, renamed inventory banana 123.)
;
; cc65 ABI:
;   const char* name_override_get(u16 obj_id);           ; A/X = obj_id
;   void name_override_set(u16 obj_id, const char* name); ; A/X = name,
;                                                          ; obj_id on C stack
;   void name_override_room_change(void);                 ; NAME_TABLE_BYTES only
;
; HICODE: called only from MAIN code (obj_get_name, game.c), never ROM-side or
; from an IRQ (c64_4000.cfg's eligibility rule).

.include "game_limits.inc"

.if NAME_TABLE_BYTES

.export _name_override_get, _name_override_set, _name_override_room_change
.if NAME_TABLE_SAVED
.export name_table
.endif
.import popax
.importzp ptr1, tmp1, tmp2, tmp3, tmp4

OBJ_NAME_BUFFER = $03C0         ; shared name buffer (obj_get_name's result)
NAME_MAX        = 31            ; romcall.h OBJ_NAME_MAX_LEN
OBJ_STATE       = $1DF4         ; obj_state[]: {state, owner} per compact id
OWNER_ROOM      = 15

.assert MAX_OBJECTS <= 255, error, "room_owned compares a compact id in one byte"
.assert NAME_TABLE_BYTES >= NAME_MAX + 3, error, "the table must hold one name"
.assert NAME_TABLE_BYTES <= 255, error, "the table is indexed with X"

.if NAME_TABLE_SAVED
.segment "LOWCODE"              ; MAIN: visible inside the save's IEC window
.else
.segment "BSS"
.endif
name_table:
nt_used:  .res 1
nt_heap:  .res NAME_TABLE_BYTES

.segment "HICODE"

; X = the entry after the one at X.
next:   inx
        inx
@s:     lda     nt_heap,x
        beq     @z
        inx
        bne     @s
@z:     inx
        rts

; In: tmp1/tmp2 = id.  Out: C=1 and X = its entry, else C=0.
find:   ldx     #0
@l:     cpx     nt_used
        bcs     @no
        lda     nt_heap,x
        cmp     tmp1
        bne     @n
        lda     nt_heap+1,x
        cmp     tmp2
        beq     @yes            ; equal -> C=1
@n:     jsr     next
        jmp     @l
@no:    clc
@yes:   rts

; Remove the entry at X, closing the gap; X then holds the one that followed.
delete: stx     tmp3
        jsr     next
        ldy     tmp3
@c:     cpx     nt_used
        bcs     @d
        lda     nt_heap,x
        sta     nt_heap,y
        inx
        iny
        bne     @c              ; always: Y < X <= 255
@d:     sty     nt_used
        ldx     tmp3
        rts

; C=1 when the entry at X names an object no actor owns: a compact id whose
; owner is 0 or a room, or any other room object (a bundle or pool id, which
; only ever lives in its room).  Actor ids (< COMPACT_ID_BASE) and $E000+ ids
; are kept.  Keeps X.
room_owned:
        lda     nt_heap+1,x
        bne     @hi
        lda     nt_heap,x
        cmp     #COMPACT_ID_BASE
        bcc     @keep
        cmp     #MAX_OBJECTS
        bcs     @yes
        asl     a
        tay
        bcs     @up
        lda     OBJ_STATE+1,y
        bcc     @own            ; always
@up:    lda     OBJ_STATE+257,y
@own:   beq     @yes
        cmp     #OWNER_ROOM
        beq     @yes
@keep:  clc
        rts
@hi:    cmp     #$E0
        bcs     @keep
@yes:   sec
        rts

; Make room: drop the oldest name no actor owns, else the oldest name.
evict:  ldx     #0
@l:     cpx     nt_used
        bcs     @old
        jsr     room_owned
        bcs     delete
        jsr     next
        bcc     @l              ; always: room_owned left C=0
@old:   ldx     #0
        beq     delete          ; always

_name_override_get:
        sta     tmp1
        stx     tmp2
        jsr     find
        bcc     @none
        ldy     #0
@c:     lda     nt_heap+2,x
        sta     OBJ_NAME_BUFFER,y
        beq     @done
        inx
        iny
        bne     @c
@done:  lda     #<OBJ_NAME_BUFFER
        ldx     #>OBJ_NAME_BUFFER
        rts
@none:  lda     #0
        tax
        rts

_name_override_set:
        sta     ptr1            ; name
        stx     ptr1+1
        jsr     popax           ; obj_id
        sta     tmp1
        stx     tmp2
        jsr     find            ; a rename replaces the old name
        bcc     @len
        jsr     delete
@len:   ldy     #0              ; tmp4 = text length, at most NAME_MAX
@sl:    lda     (ptr1),y
        beq     @fit
        iny
        cpy     #NAME_MAX
        bne     @sl
@fit:   sty     tmp4
@chk:   lda     tmp4            ; used + text + 3 (id, NUL) <= BYTES?
        clc
        adc     nt_used
        bcs     @ev
        cmp     #NAME_TABLE_BYTES - 2
        bcc     @put
@ev:    jsr     evict
        jmp     @chk
@put:   ldx     nt_used
        lda     tmp1
        sta     nt_heap,x
        lda     tmp2
        sta     nt_heap+1,x
        inx
        inx
        ldy     #0
@tl:    cpy     tmp4
        beq     @nul
        lda     (ptr1),y
        sta     nt_heap,x
        inx
        iny
        bne     @tl
@nul:   lda     #0
        sta     nt_heap,x
        inx
        stx     nt_used
        rts

; Room change: drop every name of an object no actor owns.
_name_override_room_change:
        ldx     #0
@l:     cpx     nt_used
        bcs     @x
        jsr     room_owned
        bcc     @n
        jsr     delete          ; X now holds the next entry
        jmp     @l
@n:     jsr     next
        jmp     @l
@x:     rts

.else   ; NAME_TABLE_BYTES = 0: the 4-slot table, unchanged since 2026-10-05

.export _name_override_get, _name_override_set
.import popax
.importzp ptr1, tmp1, tmp2

OBJ_NAME_BUFFER = $03C0                ; shared name buffer (obj_get_name's result)
OVR_SLOTS = 4
OVR_NAME_LEN = 32               ; 31 chars + NUL: room 053's "tremendous dangerous-looking yak"

.segment "BSS"
ovr_lo:   .res OVR_SLOTS
ovr_hi:   .res OVR_SLOTS
ovr_name: .res OVR_SLOTS * OVR_NAME_LEN

.segment "CODE"

; In: tmp1/tmp2 = id lo/hi.  Out: C=1 and X = slot on a match, else C=0.
ovr_find:
        ldx     #OVR_SLOTS-1
@l:     lda     ovr_lo,x
        cmp     tmp1
        bne     @n
        lda     ovr_hi,x
        cmp     tmp2
        beq     @f              ; equal -> C=1
@n:     dex
        bpl     @l
        clc
@f:     rts

_name_override_get:
        sta     tmp1
        stx     tmp2
        jsr     ovr_find
        bcc     @none
        txa                     ; X = slot * 32
        asl     a
        asl     a
        asl     a
        asl     a
        asl     a               ; * OVR_NAME_LEN (32)
        tax
        ldy     #0
@c:     lda     ovr_name,x
        sta     OBJ_NAME_BUFFER,y
        beq     @done
        inx
        iny
        cpy     #OVR_NAME_LEN-1
        bne     @c
        lda     #0
        sta     OBJ_NAME_BUFFER,y
@done:  lda     #<OBJ_NAME_BUFFER
        ldx     #>OBJ_NAME_BUFFER
        rts
@none:  lda     #0
        tax
        rts

_name_override_set:
        sta     ptr1            ; name
        stx     ptr1+1
        jsr     popax           ; obj_id
        sta     tmp1
        stx     tmp2
        jsr     ovr_find
        bcs     @have
        ldx     #0              ; claim the first empty slot (id 0)...
@e:     lda     ovr_lo,x
        ora     ovr_hi,x
        beq     @claim
        inx
        cpx     #OVR_SLOTS
        bne     @e
        ldx     #0              ; ...else overwrite slot 0 (the oldest)
@claim: lda     tmp1
        sta     ovr_lo,x
        lda     tmp2
        sta     ovr_hi,x
@have:  txa                     ; X = slot * 32
        asl     a
        asl     a
        asl     a
        asl     a
        asl     a               ; * OVR_NAME_LEN (32)
        tax
        ldy     #0
@c:     lda     (ptr1),y
        beq     @end
        sta     ovr_name,x
        inx
        iny
        cpy     #OVR_NAME_LEN-1
        bne     @c
        lda     #0
@end:   sta     ovr_name,x      ; A = 0: terminate
        rts

.endif
