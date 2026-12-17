; fs_hover.s — fullscreen hover label.
;
; A room with no command UI (room_fullscreen) has nowhere to put the sentence
; line, so the name of whatever the cursor is over is drawn NEXT TO IT
; instead.  This is the engine's stand-in for SCUMM's per-frame
; `print(255,[Pos(mouse),Text(getName(obj))])` hover loop (MI1 SC_024), which
; SCUMM64 cannot run as written: the getName() escape carries no text through
; the converter (scumm_disasm read_string consumes codes 5/6), so SC_024
; converts to a bare CLEAR_TEXT.  The engine probes the same things the
; script would, in its order: actorFromPos, then findObject.
;
; No game knowledge: "label what the cursor is over when there is no sentence
; line" is a UI policy, and every id here comes from the room bundle.  An NPC
; in a sprite slot is named through its slot's object id (the bundle's
; actor_obj_map row), so the Melee map's pirates get a label too.  The ego is
; not probed: actor_get_at knows only the two NPC slots.
;
; The label sits just under the thing (just above it near the bottom), centred
; on it via MSG_NEXT_ANCHOR, and follows it:
; it is redrawn only when the thing, its text column or its row changes.  A
; cursor-following label (what SCUMM does) would mean a save/restore on every
; frame the mouse moves.  bmptext_message_color gives wrap + background
; save/restore + the dismiss timer; the timer is re-armed when it runs out
; under a resting cursor.  Colour 15, SCUMM's own (SC_024 uses Color(15)).
;
; MAIN code, called from the main loop only ($01 = $35): _npc_dy and this
; file's BSS live under the KERNAL.

.export _fs_hover_label

.import _sprite_to_game_x, _sprite_to_game_y, _actor_get_at, _obj_get_at
.import _obj_get_name, _bmptext_message_color, _bmptext_clear
.import _bmptext_is_active, _room_fullscreen, _npc_dy
.import pushax, pusha
.importzp ptr1

.include "game_limits.inc"      ; GAME_TEXT_POSITION

CURSOR_X           = $1BE4      ; int, lo/hi (romcall.h CURSOR_X_ADDR)
CURSOR_Y           = $1BE6
SCROLL_X           = $CFEA      ; u16, game px (romcall.h)
VM_CUTSCENE_ACTIVE = $CFA5      ; rom/romcall.h
DLG_MODE           = $02DA      ; game/dialogue.h dlg_mode
NPC_SLOT0_ACTOR    = $02D8
NPC_SLOT0_OBJ      = $1DF0      ; slot 0 obj id lo/hi, slot 1 at +2
MSG_NEXT_ANCHOR    = $09DB      ; rom/romcall.h: col << 1 | left
ACTOR_HALF_W       = 6          ; half an NPC cell (vm_queries.s)
ACTOR_HIT_H        = 40         ; actor_get_at's box height above the feet
FS_HOVER_COLOR     = 15

; DATA, not BSS: it lands in the HITAIL image, where there is room; BSS
; (HIRAM) has none left in a DEBUG_STEP/DEBUG_RNG build.
.segment "DATA"
fs_obj: .res 2          ; id of the drawn label, 0 = none
fs_row: .res 1          ; its row
fs_at:  .res 1          ; its MSG_ANCHOR
gx:     .res 2          ; cursor, room coords
gy:     .res 2
id:     .res 2          ; this frame's thing
cx:     .res 2          ; its centre x, room coords
bot:    .res 2          ; its bottom y and top y
top:    .res 1
row:    .res 1
at:     .res 1          ; stays 0 without GAME_TEXT_POSITION

.segment "CODE"

_fs_hover_label:
        lda     _room_fullscreen
        beq     @none
        lda     VM_CUTSCENE_ACTIVE
        ora     DLG_MODE
        beq     @on

        ; --- Nothing to name (or no hover at all): drop a drawn label.
@none:  lda     fs_obj
        ora     fs_obj+1
        beq     @rts
        lda     #0
        sta     fs_obj
        sta     fs_obj+1
        jmp     _bmptext_clear          ; restores the background it saved
@rts:   rts

@on:

        lda     CURSOR_X
        ldx     CURSOR_X+1
        jsr     _sprite_to_game_x
        sta     gx
        stx     gx+1
        lda     CURSOR_Y
        ldx     CURSOR_Y+1
        jsr     _sprite_to_game_y
        sta     gy
        stx     gy+1

        ; --- Actors first.  The probe is re-centred by half a cell, as
        ; svc_actorfrompos does: actor_get_at tests [npc_x, npc_x + 12) but
        ; the cell is drawn from npc_x - 6, so this names the figure SEEN.
        lda     gx
        ldx     gx+1
        clc
        adc     #ACTOR_HALF_W
        bcc     :+
        inx
:       jsr     pushax
        lda     gy
        ldx     gy+1
        jsr     _actor_get_at           ; A = 0, or actor id + 100
        cmp     #0                      ; Z is X's on return (vm_queries.s)
        beq     @obj
        sbc     #100                    ; C set by the cmp
        ldx     #0                      ; X = slot's stride-4 offset
        cmp     NPC_SLOT0_ACTOR         ; the hit was slot 0's, else slot 1's
        beq     :+
        ldx     #4
:       txa
        lsr     a
        tay                             ; Y = stride-2 offset
        lda     NPC_SLOT0_OBJ,y
        sta     id
        lda     NPC_SLOT0_OBJ+1,y
        sta     id+1
        lda     $0C00,x                 ; npc x lo/hi (scene_click.h npc1_x)
        sta     cx
        lda     $0C01,x
        sta     cx+1
        lda     _npc_dy,x               ; draw y; hi is 0 on a hit
        sta     bot
        sec                             ; top is read only when bot >= 168,
        sbc     #ACTOR_HIT_H            ;   so it never wraps when used
        sta     top
        lda     #0
        sta     bot+1
        lda     id
        ora     id+1
        bne     @have                   ; no mapped object: try objects

        ; --- Objects.
@obj:   lda     gx
        ldx     gx+1
        jsr     pushax
        lda     gy
        ldx     gy+1
        jsr     _obj_get_at             ; -> RoomObject* (NULL = none)
        sta     ptr1
        stx     ptr1+1
        ora     ptr1+1
        bne     :+
        jmp     @none
:       ldy     #0                      ; RoomObject: obj_id, x, y, w, h
        lda     (ptr1),y
        sta     id
        iny
        lda     (ptr1),y
        sta     id+1
        ldy     #6                      ; cx = x + (w >> 1)
        lda     (ptr1),y
        lsr     a
        sta     cx+1
        dey
        lda     (ptr1),y
        ror     a
        ldy     #2
        clc
        adc     (ptr1),y
        sta     cx
        iny
        lda     cx+1
        adc     (ptr1),y
        sta     cx+1
        iny                             ; top = y, bot = y + h
        lda     (ptr1),y
        sta     top
        ldy     #7
        clc
        adc     (ptr1),y
        sta     bot
        lda     #0
        adc     #0
        sta     bot+1

        ; --- Row: just under it, or just above it when that would fall off
        ; the save window (bmptext_save clamps cy to VIEW_ROWS-MAX_MSG_ROWS).
@have:  lda     bot+1                   ; bot < 512: bot >> 3 fits a byte
        lsr     a
        lda     bot
        ror     a
        lsr     a
        lsr     a
        cmp     #21
        bcc     @rowok
        lda     top
        lsr     a
        lsr     a
        lsr     a
        beq     @rowok                  ; row (top >> 3) > 1 ? row - 1 : 0
        sec
        sbc     #1
@rowok: sta     row

.if GAME_TEXT_POSITION
        ; --- Anchor: centre x on the view, clamped to it (seg_place keeps
        ; the line itself on screen), view px / 4 = text column.
        lda     cx
        sec
        sbc     SCROLL_X
        tay
        lda     cx+1
        sbc     SCROLL_X+1
        bmi     @left
        bne     @right
        cpy     #160
        bcc     @in
@right: ldy     #159
        bne     @in
@left:  ldy     #0
@in:    tya
        lsr     a
        and     #$FE                    ; centred (bit 0 = left-aligned)
        sta     at
.endif

        ; --- Unchanged and still on screen: leave it.
        lda     id
        cmp     fs_obj
        bne     @draw
        lda     id+1
        cmp     fs_obj+1
        bne     @draw
        lda     row
        cmp     fs_row
        bne     @draw
        lda     at
        cmp     fs_at
        bne     @draw
        jsr     _bmptext_is_active
        cmp     #0
        beq     @draw                   ; timed out: re-arm it
        rts                             ; still up

@draw:  lda     id
        ldx     id+1
        jsr     _obj_get_name
        sta     ptr1
        stx     ptr1+1
        ora     ptr1+1
        beq     @nameless
        ldy     #0
        lda     (ptr1),y
        bne     :+
@nameless:
        jmp     @none                   ; nameless: no label
:
        lda     id
        sta     fs_obj
        lda     id+1
        sta     fs_obj+1
        lda     row
        sta     fs_row
        lda     at
        sta     fs_at
.if GAME_TEXT_POSITION
        sta     MSG_NEXT_ANCHOR
.endif
        lda     ptr1
        ldx     ptr1+1
        jsr     pushax
        lda     row
        jsr     pusha
        lda     #FS_HOVER_COLOR
        jmp     _bmptext_message_color
