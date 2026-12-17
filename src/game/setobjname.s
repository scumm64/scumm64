; setobjname.s — void apply_pending_setobjname(void).
;
; Applies the pending setObjectName (VM_PENDING_SETOBJNAME), an object
; rename.  Called from the main loop's VM drain AND from handle_room_change
; before game_change_room clears the mailbox: a global script's rename must
; not be dropped because ANOTHER script loaded a room while it was parked on
; WAIT_SETOBJNAME (ScummVM applies the rename at once, before any loadRoom).
;
; The name resolves against the source captured at OP_SETOBJNAME time:
;   SRC_BANK != 0: a global script -> its own inline message table, through
;     DLG_SOURCE + fetch_dialogue_message (the parrot's name).  The live
;     DLG_SOURCE and MSGID_HI_FETCH are saved and restored around the fetch
;     so an in-flight dialogue's source is untouched.  Messages are ASCII
;     and every other name is in the font's PETSCII form, so the capitals
;     are shifted once, here (dlg_text_to_petscii: idempotent, NULL-safe).
;   SRC_BANK == 0: a room script -> the current room's messages
;     (get_room_message); its name-bank fallback is PETSCII already and
;     says so by clearing DLG_SOURCE_BANK.
; A renamed object in the inventory redraws the panel (inventory rows only
; redraw on add/remove; the corroding-mug names needed this).
;
; Main loop only (never ROM-side, never an IRQ).

.export _apply_pending_setobjname
.import _fetch_dialogue_message, _get_room_message, _dlg_text_to_petscii
.import _name_override_set, _obj_is_in_inventory, _ui_draw_inventory
.import _obj_get_initial_room            ; game/obj_class.s (A/X = id -> A = home room)
.import pushax

VM_PENDING_SETOBJNAME    = $19BF
VM_SETOBJNAME_OBJ_LO     = $0301
VM_SETOBJNAME_OBJ_HI     = $0302
VM_SETOBJNAME_MSG        = $0303
VM_SETOBJNAME_SRC_BANK   = $0287
VM_SETOBJNAME_SRC_TBL_LO = $028D
VM_SETOBJNAME_SRC_TBL_HI = $028E
DLG_SOURCE_BANK          = $1DA8
DLG_SOURCE_MSG_TBL_LO    = $1DA9
DLG_SOURCE_MSG_TBL_HI    = $1DAA
MSGID_HI_FETCH           = $CB42
XROOM_SRC                = $1D1D   ; cross-room msg source latch (obj_class.s)

.segment "CODE"

_apply_pending_setobjname:
        lda VM_SETOBJNAME_SRC_BANK
        beq @room
        lda DLG_SOURCE_BANK     ; save the live source (restored below)
        pha
        lda DLG_SOURCE_MSG_TBL_LO
        pha
        lda DLG_SOURCE_MSG_TBL_HI
        pha
        lda MSGID_HI_FETCH
        pha
        lda VM_SETOBJNAME_SRC_BANK
        sta DLG_SOURCE_BANK
        lda VM_SETOBJNAME_SRC_TBL_LO
        sta DLG_SOURCE_MSG_TBL_LO
        lda VM_SETOBJNAME_SRC_TBL_HI
        sta DLG_SOURCE_MSG_TBL_HI
        lda #0
        sta MSGID_HI_FETCH      ; setObjectName msg ids are always < 256
        lda VM_SETOBJNAME_MSG
        jsr _fetch_dialogue_message
        sta nmsg
        stx nmsg+1
        pla
        sta MSGID_HI_FETCH
        pla
        sta DLG_SOURCE_MSG_TBL_HI
        pla
        sta DLG_SOURCE_MSG_TBL_LO
        pla
        sta DLG_SOURCE_BANK
        jmp @shift
@room:  ; The cross-room latch (XROOM_SRC, obj_class.s) is for a handler running
        ; out of an inventory item's home room.  A hover probe sets it and,
        ; printing nothing, leaves it set, so a later ROOM-script rename read
        ; its text from that room: MI2 room 60's planks were named "I intend
        ; to." (room 7's messages).  Keep it only when the renamed
        ; object lives in the latched room (the corroding mug, renamed by its
        ; own handler); otherwise the current room's messages apply.
        lda XROOM_SRC
        beq @nolatch
        lda VM_SETOBJNAME_OBJ_LO
        ldx VM_SETOBJNAME_OBJ_HI
        jsr _obj_get_initial_room
        cmp XROOM_SRC
        beq @nolatch
        lda #0
        sta XROOM_SRC
@nolatch:
        lda VM_SETOBJNAME_MSG
        jsr _get_room_message
        sta nmsg
        stx nmsg+1
        lda DLG_SOURCE_BANK
        beq @have
@shift: lda nmsg
        ldx nmsg+1
        jsr _dlg_text_to_petscii
@have:  lda nmsg
        ora nmsg+1
        beq @done
        lda VM_SETOBJNAME_OBJ_LO
        ldx VM_SETOBJNAME_OBJ_HI
        jsr pushax
        lda nmsg
        ldx nmsg+1
        jsr _name_override_set
        lda VM_SETOBJNAME_OBJ_LO
        jsr _obj_is_in_inventory
        tax
        beq @done
        jsr _ui_draw_inventory
@done:  lda #0
        sta VM_PENDING_SETOBJNAME
        rts

nmsg:   .res 2
