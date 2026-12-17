; room_msg.s — room message fetch cluster (hand-asm port)
; ============================================================
; get_room_message() and its two helpers cross_room_read_message() /
; room_rom_copy(), in asm to save MAIN space.  The cluster was a fat cc65 target: every
; intermediate already lived at fixed scratch addresses (regbank
; clobber paranoia), so the C was mostly PEEK/POKE codegen around
; inline asm.  Behavior is identical with ONE deliberate fix: the
; cross-room step-2/3 address math used the broken single-run carry
; chain (`adc #1 / adc lo / ...` — carry consumed by the next add
; instead of propagating to the high byte) that was already fixed in
; get_room_message; both paths now use proper 16-bit adds via shared
; helpers.  Latent only — cross-room message tables small enough to
; never overflow the low byte in shipped rooms.
;
; What it does (see docs/architecture.md, room bundle format):
;   get_room_message(msg_id) — fetch a room-inline message string:
;     1. XROOM_SRC ($1D1D) nonzero → cross-room override (inventory items examined
;        outside their home room): read the SOURCE room's bundle
;        header from its bank, locate its inline message table, copy
;        the string to MSG_BUFFER.  Falls back to the name bank.
;     2. Streaming room with inline messages (ROOM_MSG_TBL_HI != 0):
;        3 ROM reads via the $1420 name_helper — count byte, 2-byte
;        offset entry, string bytes — into MSG_BUFFER.
;     3. Fallback: name bank (rooms with stripped messages; already
;        PETSCII, so DLG_SOURCE_BANK is cleared to skip conversion).
;
; Message table layout (in bundle, after scripts):
;   [count u8] [str_off u16 x count] [string pool, ASCII, NUL-term]
;   string addr = tbl + 1 + count*2 + str_off
;
; Scratch map (unchanged from the C; inside the checker's
; "Bundle/message scratch" $3F88-$3FA0 entry + room_rom_copy's
; $CEE4-$CEE8 entry):
;   $3F87       num_msgs (survives room_rom_copy)
;   $3F88/$3F89 cross-room msg table address
;   $3F8A       cross-room source bank
;   $3F8B       cross-room source room flags
;   $3F8C       cross-room ROM base hi ($20 ROMH / $00 16KB ROML)
;   $3F8D       msg_id
;   $3F8E       saved room_script_bank across the cross-room override
;   $3F8F       saved cross-room source room id (new slot, was a cc65
;               register variable)
;   $3F9A/$3F9B 16-bit address accumulator
;   $3F9C/$3F9F operand (lo/hi)          — acc_add_op
;   $3F9D/$3F9E string offset (lo/hi)    — acc_add_soff
;   $CEE4/$CEE5 room_rom_copy source offset (lo/hi)
;   $CEE6-$CEE8 room_rom_copy dst/len (dst is always MSG_BUFFER here)

.include "game_limits.inc"
.export _get_room_message

.import _get_room_info          ; game.c (LOWCODE) — result at $3F90
.import _rom_get_room_message   ; rom/romcall_asm.s (room pushed, msg_id in A)
.import _rom_ensure_name_helper ; rom/romcall_asm.s
.import _current_room           ; game.c
.import pusha

; ---- engine fixed addresses (rom/romcall.h) ----
ROOM_SCRIPT_BANK = $CFE3
ROOM_MSG_TBL_LO  = $CFDD
ROOM_MSG_TBL_HI  = $CFDE
DLG_SOURCE_BANK  = $1DA8
MSG_BUFFER       = $CE20
MSG_BUFFER_SIZE  = 164
XROOM_SRC        = $1D1D        ; cross-room msg source (obj_class.s sets;
                                ; relocated from $0C1F 2026-07-06 — old home
                                ; was inside the rom_copier view sweep
                                ; $0B40-$1C3F and got poisoned every LDROOM
                                ; (no dialogue text rendered);
                                ; keep in sync with rom/romcall.h XROOM_SRC)
ROOM_INFO_RESULT = $3F90        ; get_room_info result staging
RI_BUNDLE_BANK   = ROOM_INFO_RESULT + 2
RI_FLAGS         = ROOM_INFO_RESULT + 6
ROOM_FLAG_ROML_BUNDLE = $40

; ---- name_helper interface (rom/romcall_asm.s) ----
; (same equate names as rom/romcall_asm.s — benign same-name mirrors
; for the alias checker)
NAME_PARAM_ADDR        = $0270  ; src_lo/src_hi/dst_lo/dst_hi/count
NAME_HELPER_BANK_PATCH = $143F  ; helper's bank byte (restore to $19 = 25)
NAME_HELPER_ADDR       = $1420

; ---- scratch (see map above) ----
NUMMSGS  = $3F87
TBL_LO   = $3F88
TBL_HI   = $3F89
SRCBANK  = $3F8A
SRCFLAGS = $3F8B
ROMBASE  = $3F8C
MSGID    = $3F8D
MSGID_HI_FETCH = $CB42        ; msg id hi (romcall.h)
SAVEBANK = $3F8E
XROOM    = $3F8F
ACC_LO   = $3F9A
ACC_HI   = $3F9B
OP_LO    = $3F9C
SOFF_LO  = $3F9D
SOFF_HI  = $3F9E
OP_HI    = $3F9F
RRC_SRC_LO = $CEE4
RRC_SRC_HI = $CEE5

.code

; ============================================================
; room_rom_copy — copy A bytes from the current room bundle's bank
; (ROOM_SCRIPT_BANK) at 16-bit offset (RRC_SRC) to MSG_BUFFER, via the
; RAM-resident name_helper at $1420.  SEI'd like the C version (the
; helper flips banks; nothing may interrupt — all IRQ sources are
; masked anyway).  Restores the helper's bank byte to the name bank
; ($19 = 25) afterwards, as every other name_helper user expects.
; In: RRC_SRC_LO/HI staged by caller, A = byte count.
; ============================================================
rrc:
        php                     ; preserve caller's I flag (naked-CLI audit;
        pha                     ;   pop order: pla count, plp P)
        sei
        jsr _rom_ensure_name_helper
        lda RRC_SRC_LO
        sta NAME_PARAM_ADDR+0
.if GAME_ROOM_MSG_WIDE
        lda RRC_SRC_HI          ; bit 6: the table is in the next bank (build_room)
        and #$3F
.else
        lda RRC_SRC_HI
.endif
        sta NAME_PARAM_ADDR+1
        lda #<MSG_BUFFER
        sta NAME_PARAM_ADDR+2
        lda #>MSG_BUFFER
        sta NAME_PARAM_ADDR+3
        pla
        sta NAME_PARAM_ADDR+4
.if GAME_ROOM_MSG_WIDE
        lda RRC_SRC_HI
        asl a
        asl a                   ; C = bit 6
        lda ROOM_SCRIPT_BANK
        adc #0
.else
        lda ROOM_SCRIPT_BANK
.endif
        sta NAME_HELPER_BANK_PATCH
        jsr NAME_HELPER_ADDR
        plp                     ; restore caller's I flag (was cli)
        lda #$19
        sta NAME_HELPER_BANK_PATCH
        rts

; ============================================================
; 16-bit accumulator helpers (ACC at $3F9A/$3F9B)
; ============================================================
acc_inc:                        ; ACC += 1
        lda ACC_LO
        clc
        adc #1
        sta ACC_LO
        lda ACC_HI
        adc #0
        sta ACC_HI
        rts

acc_add_op:                     ; ACC += (OP_LO, OP_HI)
        lda ACC_LO
        clc
        adc OP_LO
        sta ACC_LO
        lda ACC_HI
        adc OP_HI
        sta ACC_HI
        rts

acc_add_soff:                   ; ACC += (SOFF_LO, SOFF_HI)
        lda ACC_LO
        clc
        adc SOFF_LO
        sta ACC_LO
        lda ACC_HI
        adc SOFF_HI
        sta ACC_HI
        rts

acc_to_src:                     ; RRC_SRC = ACC
        lda ACC_LO
        sta RRC_SRC_LO
        lda ACC_HI
        sta RRC_SRC_HI
        rts

; op = A * 2 (16-bit: OP_HI = carry out)
op_from_a_x2:
        asl a
        sta OP_LO
        lda #0
        adc #0
        sta OP_HI
        rts

; ============================================================
; fetch_string — steps 2+3 shared by both paths.
; In: ACC = msg table address, MSGID, NUMMSGS set.
; Reads the 2-byte offset entry, computes the string address
; (tbl + 1 + num*2 + str_off), copies MSG_BUFFER_SIZE bytes and
; null-terminates.  Preserves TBL_LO/TBL_HI as the table address.
; ============================================================
.if GAME_ROOM_MSG_WIDE
.pushseg
.bss
NUMHI:  .res 1
HDRLEN: .res 1
.popseg
; Rooms over 255 messages (limits.room_msg_wide; MI2): the table is 0x00 + count
; (LE16), the wide form global scripts use, and msg ids are 16 bit through
; MSGID_HI_FETCH (OP_MSGHI).  read_count wants the first 3 table bytes in
; MSG_BUFFER: C=1 when the room has no messages.  id_in_range: C=0 when in range.
read_count:
        lda MSG_BUFFER
        bne @narrow
        lda MSG_BUFFER+1
        ora MSG_BUFFER+2
        bne :+
        sec                     ; messages stripped
        rts
:       lda MSG_BUFFER+1
        sta NUMMSGS
        lda MSG_BUFFER+2
        sta NUMHI
        lda #3
        sta HDRLEN
        clc
        rts
@narrow:
        sta NUMMSGS
        lda #0
        sta NUMHI
        lda #1
        sta HDRLEN
        clc
        rts
id_in_range:
        lda MSGID
        cmp NUMMSGS
        lda MSGID_HI_FETCH
        sbc NUMHI               ; C=0: id < count
        rts
fetch_string:
        lda ACC_LO
        sta TBL_LO
        lda ACC_HI
        sta TBL_HI
        lda HDRLEN              ; entry addr = tbl + hdr + msg_id*2
        sta OP_LO
        lda #0
        sta OP_HI
        jsr acc_add_op
        lda MSGID
        asl a
        sta OP_LO
        lda MSGID_HI_FETCH
        rol a
        sta OP_HI
        jsr acc_add_op
        jsr acc_to_src
        lda #2
        jsr rrc
        lda MSG_BUFFER          ; str addr = tbl + hdr + num*2 + str_off
        sta SOFF_LO
        lda MSG_BUFFER+1
        sta SOFF_HI
        lda TBL_LO
        sta ACC_LO
        lda TBL_HI
        sta ACC_HI
        lda HDRLEN
        sta OP_LO
        lda #0
        sta OP_HI
        jsr acc_add_op
        lda NUMMSGS
        asl a
        sta OP_LO
        lda NUMHI
        rol a
        sta OP_HI
        jsr acc_add_op
        jsr acc_add_soff
        jsr acc_to_src
        lda #MSG_BUFFER_SIZE
        jsr rrc
        lda #0
        sta MSG_BUFFER + MSG_BUFFER_SIZE - 1
        sta MSGID_HI_FETCH      ; consumed, as conv_fetch_global's callers do
        rts
.else
fetch_string:
        lda ACC_LO
        sta TBL_LO
        lda ACC_HI
        sta TBL_HI
        ; step 2: entry addr = tbl + 1 + msg_id*2
        jsr acc_inc
        lda MSGID
        jsr op_from_a_x2
        jsr acc_add_op
        jsr acc_to_src
        lda #2
        jsr rrc
        ; step 3: str addr = tbl + 1 + num_msgs*2 + str_off
        lda MSG_BUFFER
        sta SOFF_LO
        lda MSG_BUFFER+1
        sta SOFF_HI
        lda TBL_LO
        sta ACC_LO
        lda TBL_HI
        sta ACC_HI
        jsr acc_inc
        lda NUMMSGS
        jsr op_from_a_x2
        jsr acc_add_op
        jsr acc_add_soff
        jsr acc_to_src
        lda #MSG_BUFFER_SIZE
        jsr rrc
        lda #0
        sta MSG_BUFFER + MSG_BUFFER_SIZE - 1
        rts
.endif

; ============================================================
; cross_room_read_message — read a message from a DIFFERENT room's
; bundle bank (cross-room inventory items).  Uses XROOM / MSGID.
; Returns A/X = MSG_BUFFER or NULL.  Restores ROOM_SCRIPT_BANK.
; NOTE (unchanged from C): orphan bundle ROMH page offset not handled
; (rooms 49/81/96) — their cross-room messages fall through to the
; name bank via the NULL return.
; ============================================================
crm:
        lda XROOM
        jsr _get_room_info
        cmp #0                  ; flags after jsr are the callee's — test explicitly
        bne @found
        cpx #0
        bne @found
        rts                     ; NULL (A=X=0 already)
@found:
        lda RI_BUNDLE_BANK
        sta SRCBANK
        lda RI_FLAGS
        sta SRCFLAGS
        ; ROM base hi: $00 for 16KB ROML bundles, $20 for ROMH
        ldx #$00
        and #ROOM_FLAG_ROML_BUNDLE
        bne @gotbase
        ldx #$20
@gotbase:
        stx ROMBASE
        ; temporarily point room_rom_copy at the source bank
        lda ROOM_SCRIPT_BANK
        sta SAVEBANK
        lda SRCBANK
        sta ROOM_SCRIPT_BANK
        ; read bundle header bytes 26-29 (scripts_offset + scripts_size)
        lda #26
        sta RRC_SRC_LO
        lda ROMBASE
        sta RRC_SRC_HI
        lda #4
        jsr rrc
        ; msg_tbl = scripts_offset + scripts_size, hi += ROM base.
        ; The hi-byte add chains the lo add's carry into the base add —
        ; same instruction sequence as the C's inline asm.
        lda MSG_BUFFER
        clc
        adc MSG_BUFFER+2
        sta ACC_LO
        lda MSG_BUFFER+1
        adc MSG_BUFFER+3
        adc ROMBASE
        sta ACC_HI
        ; step 1: message count
        jsr acc_to_src
.if GAME_ROOM_MSG_WIDE
        lda #3
        jsr rrc
        jsr read_count
        bcs @fail               ; messages stripped
        jsr id_in_range
        bcs @fail               ; msg_id >= count
.else
        lda #1
        jsr rrc
        lda MSG_BUFFER
        beq @fail               ; messages stripped
        sta NUMMSGS
        lda MSGID
        cmp NUMMSGS
        bcs @fail               ; msg_id >= count
.endif
        ; ACC still holds the table address (rrc doesn't touch it)
        jsr fetch_string
        ; restore + signal ASCII→PETSCII (bundle messages are ASCII)
        lda SAVEBANK
        sta ROOM_SCRIPT_BANK
        lda SRCBANK
        sta DLG_SOURCE_BANK
        lda #<MSG_BUFFER
        ldx #>MSG_BUFFER
        rts
@fail:
        lda SAVEBANK
        sta ROOM_SCRIPT_BANK
        lda #0
        tax
        rts

; ============================================================
; const char* __fastcall__ get_room_message(u8 msg_id)
; ============================================================
_get_room_message:
        sta MSGID
        lda XROOM_SRC
        beq @stream
        ; ---- cross-room override ----
        sta XROOM
        lda #0
        sta XROOM_SRC           ; consumed — clear
        jsr crm
        cmp #0                  ; explicit — don't trust callee's exit flags
        bne @ret
        cpx #0
        bne @ret
        ; fallback: SOURCE room's name-bank messages
        lda XROOM
        jsr pusha
        lda MSGID
        jsr _rom_get_room_message
        cmp #0
        bne @ret
        cpx #0
        bne @ret
        ; both cross-room paths empty — fall through to streaming
@stream:
        ; ---- streaming room with inline messages ----
        lda ROOM_SCRIPT_BANK
        beq @namebank
        lda ROOM_MSG_TBL_HI
        beq @namebank
        ; step 1: message count
        lda ROOM_MSG_TBL_LO
        sta RRC_SRC_LO
        sta ACC_LO
        lda ROOM_MSG_TBL_HI
        sta RRC_SRC_HI
        sta ACC_HI
.if GAME_ROOM_MSG_WIDE
        lda #3
        jsr rrc
        jsr read_count
        bcs @namebank           ; messages stripped at build time
        jsr id_in_range
        bcc @fetch
.else
        lda #1
        jsr rrc
        lda MSG_BUFFER
        beq @namebank           ; messages stripped at build time
        sta NUMMSGS
        lda MSGID
        cmp NUMMSGS
        bcc @fetch
.endif
        ; out of range: return empty string in MSG_BUFFER
        lda #0
        sta MSG_BUFFER
        beq @retbuf             ; always
@fetch:
        jsr fetch_string
        ; signal ASCII→PETSCII conversion
        lda ROOM_SCRIPT_BANK
        sta DLG_SOURCE_BANK
@retbuf:
        lda #<MSG_BUFFER
        ldx #>MSG_BUFFER
@ret:   rts
@namebank:
        ; ---- name bank fallback (already PETSCII) ----
        lda #0
        sta DLG_SOURCE_BANK     ; skip ASCII→PETSCII pass
        lda _current_room
        jsr pusha
        lda MSGID
        jmp _rom_get_room_message
