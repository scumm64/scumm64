; SCUMM64 — global class-24 (untouchable) store, Bank 18 ROMH.
; ============================================================
; ScummVM keeps _classData[] global for the whole game: putClass mutates it
; wherever the object lives and nothing ever re-derives it.  SCUMM64's
; untouchable mask ($CEC4) is room-scoped and REBUILT from the static class
; table on every room entry (game/obj_class.s _obj_seed_untouchable).  Its
; only memory of a runtime change was bit 5 of obj_state[id] — one direction
; (a CLEAR) and only for compact ids < MAX_OBJECTS.  Everything else reverted
; on the next room load.  Loom's room 9 is the case that made it fatal: at the
; end of the egg scene SC_47 opens the exit (setClass(267, -24)) and closes
; the wide left-edge object (setClass(268, +24)), then plays a close-up
; (loadRoom 81 -> loadRoom 9).  The reload put both back, so the left edge
; answered with 268's spent handler and the room could never be left.
;
; This module is the global store for the objects that need it: every id a
; converted script literally setClass(..,24)'s.
;
;   CL24 table  — id list, PATCHED INTO THIS BANK'S IMAGE at cart-assembly
;                 time by build_crt.py (build_cl24_table; the engine build
;                 leaves count = 0 -> both hooks no-op).  NOT sorted on hub
;                 carts: there a slot is the object's cart-wide "cl24" index
;                 (object_defs.json, one bit = one object on every cart), with
;                 $FFFF holes, so cl24_find scans it linearly.
;   CL24_VALID  — bit per slot: "class 24 was changed at runtime"
;   CL24_VAL    — bit per slot: its current value (1 = untouchable)
;                 Both live in the retired BIT_VARS block at $1D20 (the
;                 literal-bit opcodes that used it are gone; Bit[] is
;                 packed into the globals).  That block is already in the
;                 save vector (saveload.s region 1) and zeroed at boot by
;                 rom_vm_init, and zero means "never changed, use the static
;                 class" — so old saves load unchanged and the save format
;                 does not move.
;
; Entry points (no new CONV_FUNC id, no MAIN bytes):
;   cl24_set_hook — jsr'd at the top of conv_untouch.s
;                   (_conv_set_untouch_impl) with the $FE/$FF setState
;                   sentinel staged: records the change for a listed id.
;   cl24_inject   — tail of the CONV_FUNC_PERSIST_INJECT dispatch
;                   (bmptext_dispatch.s), i.e. on room entry right after
;                   obj_seed_untouchable built the mask from static data:
;                   re-applies every recorded change for objects in the room.
;
; TABLE LAYOUT IS ABI: count at $A980, ids_lo at $A981, ids_hi at
; $A981 + CL24_MAX.  build_crt.py CL24_OFF / CL24_MAX — keep in lockstep.
;
; Scratch (Bank 18 view, synchronous, never live across a yield):
;   $F7/$F8  target id (same bytes conv_persist's persist_find uses)
;   ($F9 no longer used: cl24_find scans linearly)
;   $FA/$FB  room object list pointer (cl24_inject)
;   $FC      room object index (cl24_inject)
;   $FD      slot bit mask / value
; ($FA-$FD: free user ZP, only ever used as synchronous scratch elsewhere —
; obj_class.s; the sound IRQ owns $1C-$1F.)
; ============================================================

.export cl24_set_hook
.export cl24_inject

CL24_MAX  = 152                 ; 19 bytes per bitmap; Loom 141, MI1 129
CL24_VALID = $1D20              ; romcall.h CL24_VALID_BASE (mirror)
CL24_VAL   = $1D33              ; romcall.h CL24_VAL_BASE (mirror)
.assert CL24_VAL = CL24_VALID + CL24_MAX / 8, error, "CL24_VAL must follow CL24_VALID"

F_TLO = $F7
F_THI = $F8
IP_LO = $FA
IP_HI = $FB
IDX   = $FC
TMP   = $FD

VM_SS_OBJ_LO            = $02F1 ; SETSTATE comm (vm_fetch.s _vm_op_setstate)
VM_SS_OBJ_HI            = $02F2
VM_SS_VALUE             = $02F3 ; $FE = set untouchable, $FF = clear
CURRENT_ROOM_OBJECTS_LO = $CF18
CURRENT_ROOM_OBJECTS_HI = $CF19
UNTOUCH_BASE            = $CEC4

.segment "CL24"

; ---- id table (ABI: first bytes of the segment, see header) ----
_cl24_count:  .byte 0
_cl24_ids_lo: .res CL24_MAX, 0
_cl24_ids_hi: .res CL24_MAX, 0

cl24_bits: .byte $01,$02,$04,$08,$10,$20,$40,$80

; ---- cl24_find: linear scan of the id table ----
; in:  F_TLO/F_THI = target id
; out: C=1 + Y = slot on hit; C=0 on miss.  Clobbers A.
; Linear, not a binary search: a hub cart's table is laid out by the
; objects' cart-wide cl24 index, not by id (MI2 part1: 26 order breaks), and
; the bsearch missed 73 of its 91 ids -- every runtime untouchable change to
; those reverted on the next room load.  The alligator and rope Guybrush
; frees in the Woodtick inn came back and covered the bowl.
; $FFFF holes never match a real id.  <= CL24_MAX (152) entries, run on a
; setClass and once per room object at entry.
cl24_find:
        ldy _cl24_count
@loop:  dey
        cpy #$FF
        beq @miss               ; count 0, or scanned past slot 0
        lda _cl24_ids_lo,y
        cmp F_TLO
        bne @loop
        lda _cl24_ids_hi,y
        cmp F_THI
        bne @loop
        sec
        rts
@miss:  clc
        rts

; ---- slot Y -> X = bitmap byte, TMP = bit mask.  Clobbers A, Y. ----
cl24_slot_bit:
        tya
        lsr
        lsr
        lsr
        tax
        tya
        and #$07
        tay
        lda cl24_bits,y
        sta TMP
        rts

; ---- cl24_set_hook: record a setClass(obj, 24) change ----
cl24_set_hook:
        lda VM_SS_OBJ_LO
        sta F_TLO
        lda VM_SS_OBJ_HI
        sta F_THI
        jsr cl24_find
        bcc @out
        jsr cl24_slot_bit
        lda CL24_VALID,x
        ora TMP
        sta CL24_VALID,x
        lda VM_SS_VALUE
        cmp #$FE
        beq @set
        lda TMP
        eor #$FF
        and CL24_VAL,x
        sta CL24_VAL,x
        rts
@set:   lda CL24_VAL,x
        ora TMP
        sta CL24_VAL,x
@out:   rts

; ---- cl24_inject: re-apply recorded changes to the fresh room mask ----
cl24_inject:
        lda _cl24_count
        beq @done
        lda CURRENT_ROOM_OBJECTS_LO
        sta IP_LO
        lda CURRENT_ROOM_OBJECTS_HI
        sta IP_HI
        ora IP_LO
        beq @done
        lda #0
        sta IDX
@scan:  ldy #0
        lda (IP_LO),y
        sta F_TLO
        iny
        lda (IP_LO),y
        sta F_THI
        ora F_TLO
        beq @done               ; obj_id 0 = end of the room's list
        jsr cl24_find
        bcc @next
        jsr cl24_slot_bit
        lda CL24_VALID,x
        and TMP
        beq @next               ; never changed -> the static seed stands
        lda CL24_VAL,x
        and TMP
        sta TMP                 ; 0 = touchable, else untouchable
        lda IDX
        lsr
        lsr
        lsr
        tax
        lda IDX
        and #$07
        tay
        lda cl24_bits,y
        ldy TMP
        bne @hide
        eor #$FF
        and UNTOUCH_BASE,x
        jmp @store
@hide:  ora UNTOUCH_BASE,x
@store: sta UNTOUCH_BASE,x
@next:  inc IDX
        clc
        lda IP_LO
        adc #11                 ; RoomObject record size
        sta IP_LO
        bcc @scan
        inc IP_HI
        bne @scan               ; always
@done:  rts
