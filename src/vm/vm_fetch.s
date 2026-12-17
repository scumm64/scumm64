; vm_fetch.s — bytecode fetch, variable access, eval stack and the opcode
; bodies that live in the VM bank (Bank 17).

.include "../snd/snd_state.inc"     ; SND_PUMP_VEC/CTR/PERIOD (music pump)
.include "game_limits.inc"    ; PACKED_BIT_BASE, GAME_TEXT_POSITION — generated from game.json
.include "ego_bound.inc"        ; EGO_*: the actor the ego object represents
.include "vm_local_frames.inc" ; LF_BASE/LF_MAP, LOCAL_FRAME_BYTES (Local[7+])

.export _vm_fetch_byte
.export _vm_init_script_base
.export _vm_clear_globals
.export _vm_clear_state
.export _vm_read_global
.export _vm_write_global
.export _vm_read_local
.export _vm_write_local
.export _vm_clear_locals
.export _vm_init_impl
.export _vm_eval_push
.export _vm_eval_pop
.export _vm_binop_read
.export _vm_binop_write
.export _vm_fetch_byte_param
.export _vm_fetch_word_param
.export _test_bytecode
.export _vm_inc_pc
.export _vm_op_cursor
.export _vm_pc_advance
.export _vm_op_loadstr_lit
.export _vm_op_ldbitvar_v
.export _vm_op_stbitvar_v
.export _vm_op_str_getchar
.export _vm_op_str_setchar
.export _vm_op_dialogue_add_dyn
.export _vm_op_print_dyn_var
.export _vm_op_mod
.export _vm_op_mul
.export _vm_op_div
.export _vm_cache_opcode
.export _vm_op_band
.export _vm_op_bor
.export _vm_op_ldg_indexed
.export _vm_op_stg_indexed
.export _vm_op_lda_indexed
.export _vm_op_sta_indexed
.export _vm_op_verb_off
.export _vm_op_clear_text

; Memory locations (must match romcall.h and vm_rom.c)
SCRIPT_BASE_LO = $CF72
SCRIPT_BASE_HI = $CF73
VM_PC_LO       = $CF4E
VM_PC_HI       = $CF4F

; Global access parameters (used by vm_read_global/vm_write_global)
VM_GLOBAL_IDX    = $CF5A     ; Global index (0-255)
VM_GLOBAL_VAL_LO = $CF5B     ; Value low byte
VM_GLOBAL_VAL_HI = $CF5C     ; Value high byte
GLOBALS_BASE     = $CC20     ; Start of globals array (256 x 16-bit = 512 bytes, $CC20-$CE1F)

; Local variable storage:
;   Local[0..3]: 8 B per slot; slots 0-3 at $023A, slots 4-7 at $407C
;   Local[4..6]: 6 B per slot at LOCAL_HH_BASE + slot*6 (48 B)
;   Local[7..MAX_LOCAL]: a per-slot frame taken by OP_LOCALS
;   (vm_local_frames.inc)
LOCAL_BASE       = $023A     ; Start of local variable storage (slots 0-3)
LOCAL_HI_BASE    = $407C     ; Start of local variable storage (slots 4-7)
LOCAL_HH_BASE    = $182E     ; Local[4..6], 48 bytes, all 8 slots ($182E-$185D;
                             ; outside the bundle copier's $0C20-$141F sweep)
ACTIVE_SLOT      = $CF4D     ; Current active slot index (0-7)
SLOTS_HI_BASE    = $4060     ; Slots 4-7 structure base (MAIN VMSTATE, vm_main_state.s)

; Variable parameter fetching (SCUMM v5 encoding)
VM_FETCH_OFFSET  = $CF5D     ; Current fetch offset (1-based, after opcode)
VM_OPCODE        = $CF5E     ; Current opcode byte (for checking var bits)
VM_PARAM_MASK    = $CF5F     ; Bit mask for current param (0x80, 0x40, 0x20)

; Eval stack parameters (used by vm_eval_push/vm_eval_pop)
EVAL_STACK_BASE  = $40AC     ; Start of eval stack
STACK_PTR        = $CF30     ; Stack pointer (0-7, points to next free slot)

SCRIPT_ID_TABLE       = $1688  ; 16 bytes, slot 0-15
VM_CACHED_OP_ADDR     = $CFE9

; Fixed ZP pointer, not cc65's.  Not $FB: the ROM call trampoline owns it.
ZP_PTR_LO      = $F7
ZP_PTR_HI      = $F8

.segment "CODE"

; void vm_init_script_base(void)
; Points SCRIPT_BASE at the boot-time STOP sentinel below.
_vm_init_script_base:
        lda #<_test_bytecode
        sta SCRIPT_BASE_LO
        lda #>_test_bytecode
        sta SCRIPT_BASE_HI
        rts

; void vm_cache_opcode(void)
; Loads byte at (script_base + vm_pc + 0) and stores to VM_CACHED_OP.
; Called once at top of vm_step_impl to avoid redundant FETCH_BYTE(0) calls.
VM_CACHED_OP = $CFE9
_vm_cache_opcode:
        lda #0
        jsr _vm_fetch_byte
        sta VM_CACHED_OP
        ; `make OPTRACE=1`: per-opcode VICE trace (slot/script/opcode ->
        ; $3F83/$3F84/$3F87) for tools/emulator/trace_opcodes.mon, which reads the PC
        ; from VM_PC_LO/HI.
.ifdef OPTRACE
        ldx ACTIVE_SLOT
        stx $3F83               ; slot
        lda SCRIPT_ID_TABLE,x   ; script id
        sta $3F84
        lda VM_CACHED_OP
        sta $3F87               ; opcode (trigger for VICE trace)
.endif
        ;; SID music pump: the VM tick is a long SEI'd stretch (often more
        ;; than a frame) and the VIC IRQ latch is only one deep, so music
        ;; frames were lost inside it.  Pump every SND_PUMP_PERIOD opcodes;
        ;; the fetch runs at trampoline level ($01=$37, I=1, EF shadows
        ;; live), which is snd_main_pump's contract.  Through SND_PUMP_VEC
        ;; because the pump links into MAIN, not this bank.
        dec SND_PUMP_CTR
        bne @no_pump
        lda #SND_PUMP_PERIOD
        sta SND_PUMP_CTR
        jsr @pump
@no_pump:
        ldx #0                  ; cc65 ABI
        rts
@pump:
        jmp (SND_PUMP_VEC)

; u8 __fastcall__ vm_fetch_byte(u8 offset)
; Input: A = offset (via __fastcall__)
; Output: A = byte read
; Clobbers: X, Y
_vm_fetch_byte:
        ; Save offset to X
        tax

        ; Compute address = script_base + vm_pc
        ; Step 1: Add low bytes
        clc
        lda SCRIPT_BASE_LO
        adc VM_PC_LO
        sta ZP_PTR_LO

        ; Step 2: Add high bytes with carry
        lda SCRIPT_BASE_HI
        adc VM_PC_HI
        sta ZP_PTR_HI

        ; Step 3: Add offset (in X) to ptr, handle carry
        clc
        txa                     ; Get offset back
        adc ZP_PTR_LO
        sta ZP_PTR_LO
        bcc @no_carry
        inc ZP_PTR_HI
@no_carry:
        ; Read byte using indirect addressing
        ldy #0
        lda (ZP_PTR_LO),y
        ldx #0          ; cc65 ABI: u8 return must have X=0 (high byte)
        rts

; void vm_clear_globals(void)
; Clears $CC20-$CE1F (512 bytes = 256 globals x 2) to zero,
; then clears indexed variable arrays at $1DB0-$1DEF (64 bytes).
_vm_clear_globals:
        lda #<GLOBALS_BASE
        sta ZP_PTR_LO
        lda #>GLOBALS_BASE
        sta ZP_PTR_HI
        lda #0
        ldy #0
        ldx #2              ; 2 full pages = 512 bytes
@page:
        sta (ZP_PTR_LO),y
        iny
        bne @page
        inc ZP_PTR_HI
        dex
        bne @page
        ; Clear indexed variable arrays: $1DB0-$1DEF (64 bytes)
        lda #<$1DB0
        sta ZP_PTR_LO
        lda #>$1DB0
        sta ZP_PTR_HI
        lda #0
        ldy #0
@idx_clear:
        sta (ZP_PTR_LO),y
        iny
        cpy #64             ; 4 arrays x 16 bytes
        bne @idx_clear
        rts

; void vm_clear_state(void)
; Clears $CF20-$CF5F (64 bytes), $4060-$40BB (92 bytes) to zero
_vm_clear_state:
        ; Clear $CF20-$CF5F (slots 0-3 slot structures + STACK_PTR + scratch)
        lda #$20
        sta ZP_PTR_LO
        lda #$CF
        sta ZP_PTR_HI
        lda #0
        ldy #0
@loop2:
        sta (ZP_PTR_LO),y
        iny
        cpy #64
        bne @loop2
        ; Clear $4060-$40BB (slots 4-7 data + eval stack, MAIN VMSTATE).
        lda #<SLOTS_HI_BASE
        sta ZP_PTR_LO
        lda #>SLOTS_HI_BASE
        sta ZP_PTR_HI
        lda #0
        ldy #0
@loop3:
        sta (ZP_PTR_LO),y
        iny
        cpy #92                 ; 76 (slot data) + 16 (eval stack)
        bne @loop3

        ; Clear $1540-$1577 (slots 8-15 metadata, 56 B) and $1688-$1697
        ; (SCRIPT_ID_TABLE, 16 B).  Fixed addresses, so crt0 does not zero
        ; them, and C64 power-on RAM is not zeros: a stray $FF STATE byte
        ; reads as BUSY and loses that slot for the session.
        lda #$40
        sta ZP_PTR_LO
        lda #$15
        sta ZP_PTR_HI           ; ptr = $1540
        lda #0
        ldy #0
@loop4:
        sta (ZP_PTR_LO),y
        iny
        cpy #56                 ; 8 slots x 7 bytes
        bne @loop4

        lda #$88
        sta ZP_PTR_LO
        lda #$16
        sta ZP_PTR_HI           ; ptr = $1688
        lda #0
        ldy #0
@loop5:
        sta (ZP_PTR_LO),y
        iny
        cpy #16                 ; SCRIPT_ID_TABLE[0..15]
        bne @loop5
        rts

; =============================================================================
; Global variable access - replaces unrolled C code for massive space savings
; Uses fixed memory locations for parameters (no cc65 runtime involvement)
; =============================================================================

; void vm_read_global(void)
; Input: VM_GLOBAL_IDX = global index (0-255)
; Output: VM_GLOBAL_VAL_LO/HI = 16-bit value
_vm_read_global:
        ; Compute address = GLOBALS_BASE + idx * 2
        ; Must handle idx > 127 where asl overflows 8 bits
        lda VM_GLOBAL_IDX
        asl a                   ; A = (idx*2) & $FF, C = overflow (idx >= 128)
        pha                     ; save low byte of idx*2
        lda #0
        adc #>GLOBALS_BASE      ; high byte = BASE_HI + carry from asl
        sta ZP_PTR_HI
        pla                     ; restore low byte of idx*2
        clc
        adc #<GLOBALS_BASE      ; add BASE_LO
        sta ZP_PTR_LO
        bcc @rd
        inc ZP_PTR_HI           ; propagate carry from low addition
@rd:    ; Read 16-bit value
        ldy #0
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_LO
        iny
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_HI
        rts

; void vm_write_global(void)
; Input: VM_GLOBAL_IDX = global index (0-255)
;        VM_GLOBAL_VAL_LO/HI = 16-bit value to write
_vm_write_global:
        ; Compute address = GLOBALS_BASE + idx * 2
        lda VM_GLOBAL_IDX
        asl a                   ; A = (idx*2) & $FF, C = overflow
        pha
        lda #0
        adc #>GLOBALS_BASE
        sta ZP_PTR_HI
        pla
        clc
        adc #<GLOBALS_BASE
        sta ZP_PTR_LO
        bcc @wr
        inc ZP_PTR_HI
@wr:    ; Write 16-bit value
        ldy #0
        lda VM_GLOBAL_VAL_LO
        sta (ZP_PTR_LO),y
        iny
        lda VM_GLOBAL_VAL_HI
        sta (ZP_PTR_LO),y
        rts

; =============================================================================
; Local variable access - per-slot local storage
; Uses same parameter registers as globals (VM_GLOBAL_IDX, VM_GLOBAL_VAL)
; Low-half (IDX 0-3):  Address = local_base[ACTIVE_SLOT] + IDX * 2
; High-half (IDX 4-6): Address = high_local_base[ACTIVE_SLOT] + (IDX-4) * 2
; Frame (IDX 7..MAX_LOCAL): the slot's OP_LOCALS frame + (IDX-7) * 2
;   (vm_local_frames.inc).  No frame, or IDX past the frame: reads 0, the
;   write is dropped — never a neighbour's storage.
; =============================================================================

; local_ptr — ZP_PTR + Y = address of Local[VM_GLOBAL_IDX] of ACTIVE_SLOT.
; C=1: no storage.  Clobbers A, X.
local_ptr:
        ldx ACTIVE_SLOT
        lda VM_GLOBAL_IDX
        cmp #7
        bcs @frame
        cmp #4
        bcs @high
        asl a                   ; low half: idx * 2 (C=0)
        tay
        lda local_base_lo,x
        sta ZP_PTR_LO
        lda local_base_hi,x
        sta ZP_PTR_HI
        rts                     ; C=0
@high:  sbc #4                  ; C=1: idx - 4
        asl a                   ; * 2 (C=0)
        tay
        lda high_local_base_lo,x
        sta ZP_PTR_LO
        lda high_local_base_hi,x
        sta ZP_PTR_HI
        rts                     ; C=0
@frame: sbc #7                  ; C=1: idx - 7
        asl a                   ; * 2 (idx <= 255 -> C may be set: checked below)
        tay
        bcs @none
        cpy #LOCAL_FRAME_BYTES
        bcs @none               ; past the frame
        lda LF_MAP,x
        beq @none_c             ; no frame (C=0 here): set C
        sta ZP_PTR_LO
        lda #>LF_BASE
        sta ZP_PTR_HI
        clc
        rts
@none_c:
        sec
@none:  rts

; void vm_read_local(void)
; Input: VM_GLOBAL_IDX = local index (0..MAX_LOCAL)
; Output: VM_GLOBAL_VAL_LO/HI = 16-bit value (0 when there is no storage)
_vm_read_local:
        jsr local_ptr
        lda #0
        bcs @zero
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_LO
        iny
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_HI
        rts
@zero:  sta VM_GLOBAL_VAL_LO
        sta VM_GLOBAL_VAL_HI
        rts

; void vm_write_local(void)
; Input: VM_GLOBAL_IDX = local index (0..MAX_LOCAL)
;        VM_GLOBAL_VAL_LO/HI = 16-bit value to write (dropped without storage)
_vm_write_local:
        jsr local_ptr
        bcs @drop
        lda VM_GLOBAL_VAL_LO
        sta (ZP_PTR_LO),y
        iny
        lda VM_GLOBAL_VAL_HI
        sta (ZP_PTR_LO),y
@drop:  rts

; void vm_clear_locals(void)
; Clears all native local storage and the Local[7+] frame map at boot:
;   $023A-$0259  Local[0..3] slots 0-3      $407C-$409B  Local[0..3] slots 4-7
;   $182E-$185D  Local[4..6] slots 0-7      $1578-$15E7  Local[0..6] slots 8-15
;   LF_MAP       slot -> frame map (frames themselves are zeroed by OP_LOCALS)
_vm_clear_locals:
        ldx #4
@blk:   lda clr_lo,x
        sta ZP_PTR_LO
        lda clr_hi,x
        sta ZP_PTR_HI
        ldy clr_len,x
        lda #0
@z:     dey
        sta (ZP_PTR_LO),y
        bne @z
        dex
        bpl @blk
        rts
clr_lo:  .byte <LOCAL_BASE, <LOCAL_HI_BASE, <LOCAL_HH_BASE, $78, <LF_MAP
clr_hi:  .byte >LOCAL_BASE, >LOCAL_HI_BASE, >LOCAL_HH_BASE, $15, >LF_MAP
clr_len: .byte 32, 32, 48, 112, 16

; =============================================================================
; void vm_init_impl(void)  -- VM_FUNC_INIT (0): clear and seed all VM state.
; ($1D00-$1D0F holds the Bank-17->18 call stub: never write it.)
; =============================================================================
_vm_init_impl:
.if GAME_STRING_STORE
        lda #0
        sta GAME_STR_STORE_ADDR ; string store "used" = 0 (VMSTATE is not zerobss'd)
.endif
        jsr _vm_clear_globals
        jsr _vm_clear_state
        jsr _vm_clear_locals

        ; Per-actor _room table: cleared once, here, and persistent after, as
        ; ScummVM's Actor::_room (a per-room reset lost room 020's monkey).
        ; Boot garbage here makes OP_FOLLOWCAM fire a spurious startScene.
        lda #0
        ldx #15
@arclr: sta ACTOR_ROOM_TABLE,x
        sta VM_ACTOR_CLASS,x    ; per-actor class state: same lifetime
        dex
        bpl @arclr

        lda #0
        ldx #7
@gso:   sta $0265,x             ; per-slot gscript ROM offsets ($0265-$026C)
        dex
        bpl @gso

        ldx #11
@comm:  sta $CF60,x             ; comm area $CF60-$CF6B ($CF6A refilled below)
        dex
        bpl @comm

        sta $CFF8               ; CMP_RESULT
        sta $CFFE
        sta $CFFF
        sta $CFD5               ; NO_YIELD_GUARD
        sta $CFE3               ; ROOM_SCRIPT_BANK
        sta $CFE4               ; ROOM_SCRIPT_ROM_OFF_LO
        sta $CFE5               ; ROOM_SCRIPT_ROM_OFF_HI
        sta $1DAF               ; NEST_DEPTH

        ; Zero verb_table[] $1460-$1538 via ptr $1400 + Y (A is still 0)
        sta ZP_PTR_LO           ; zp ptr lo = 0
        ldy #$14
        sty ZP_PTR_HI           ; ptr = $1400
        ldy #$60
@vz1:   sta (ZP_PTR_LO),y       ; zero $1460-$14FF
        iny
        bne @vz1
        inc ZP_PTR_HI           ; advance to $15xx
@vz2:   sta (ZP_PTR_LO),y       ; zero $1500-$1538 (Y wrapped to 0)
        iny
        cpy #$39
        bcc @vz2

        lda #$FF
        sta $CF6A               ; VM_PENDING_MSG "no message" sentinel
        lda #14
        sta $1537               ; VERB_UI_HI_COLOR
        lda #8
        sta $1538               ; VERB_UI_DIM_COLOR
.if GAME_TEXT_POSITION
        ; Slot-0 text position default (romcall.h TEXT_SLOT_DEF): SCUMM64's
        ; classic layout (x 160, y 8, center|overhead -> screen-centred,
        ; row 1) until a script sets one.  Boot only: a load overwrites it
        ; from a v7 save and leaves it alone for an older one.
        ldx #4
@tsd:   lda ts_boot_default,x
        sta TEXT_SLOT_DEF,x
        dex
        bpl @tsd
.endif

        ; Boot RAM seed: runs of (addr, len, value), see boot_seed below.
        ldx #0
@seed:  lda boot_seed,x
        sta ZP_PTR_LO
        lda boot_seed+1,x
        sta ZP_PTR_HI
        ldy boot_seed+2,x       ; len 1..255, 0 = 256
        lda boot_seed+3,x       ; value
@sfill: dey
        sta (ZP_PTR_LO),y
        bne @sfill
        txa
        clc
        adc #4
        tax
        cpx #BOOT_SEED_SIZE
        bne @seed

.if GAME_OBJ_BOOT_SEED_COUNT
        ; Objects the original starts in a nonzero state (game_limits.inc,
        ; from DOBJ): obj_init() zeroed obj_state[], so set theirs here.
        ; Own table: boot_seed's X walker is full.  MI2 room 60's plank.
        ldx #0
@obs:   lda obj_boot_seed,x
        sta ZP_PTR_LO
        lda obj_boot_seed+1,x
        sta ZP_PTR_HI
        lda obj_boot_seed+2,x
        ldy #0
        sta (ZP_PTR_LO),y
        inx
        inx
        inx
        cpx #GAME_OBJ_BOOT_SEED_COUNT * 3
        bne @obs
.endif

        jmp _vm_init_script_base ; tail call (sets script base, rts)
.if GAME_OBJ_BOOT_SEED_COUNT
obj_boot_seed: GAME_OBJ_BOOT_SEEDS
.endif
.if GAME_TEXT_POSITION
TEXT_SLOT_DEF = $1BF9
ts_boot_default: .byte 160, 0, 8, 0, 3
.endif

; Boot RAM seed for vm_init_impl: .word addr / .byte len, value.  Low RAM
; powers up as junk (a 64-byte $00/$FF pattern), so every mailbox and table
; here must be armed explicitly.  Names are the romcall.h macros.
.macro SEED addr, len, val
        .word addr
        .byte len, val
.endmacro
; Any length: one 256-byte entry (len byte 0) per whole page, then the tail.
.macro SEED_BIG addr, total, val
        .repeat (total) / 256, I
        SEED (addr) + I * 256, 0, val
        .endrep
        .if (total) .mod 256
        SEED (addr) + ((total) / 256) * 256, (total) .mod 256, val
        .endif
.endmacro
boot_seed:
        SEED $1DAD,   2, 0      ; VM_SLOT_FREEZE_PROOF_MASK, VM_CUTSCENE_OWNER (lo)
        SEED $1698,   1, 0      ; VM_SLOT_FREEZE_PROOF_MASK_HI
        SEED $0332,   1, 0      ; VM_BLANK_SCREEN
        SEED $1D20, 128, 0      ; class-24 store empty
        SEED $FFC3,  16 + 16 * GAME_ACTOR_PALETTE, 0 ; ACTOR_COSTUME[16] (+ ACTOR_SPRCOL[16] at $FFD3;
                                ;   under the KERNAL: a reset keeps them)
        SEED $1B00,  32, 0      ; CUTSCENE_PTR[16] lo/hi — junk here = ESC warps to a junk PC
        SEED $CEF8,   4, 0      ; VM_PENDING_WALKOBJ, VM_LDROOM_PRESERVE_ACTORS/_SAVED_EGO_ROOM
        SEED $DF11,   1, 0      ; VM_CUTSCENE_OWNER_HI
        SEED $CF95,   1, 0      ; VM_PENDING_PICKUP
        SEED $CF9B,   4, 0      ; VM_FINDOBJ_X (16-bit), _Y, _RESULT
        SEED $DF7A,   1, 0      ; PUTACT_QUEUE_COUNT (EF cart RAM)
        SEED $02F0,   1, 0      ; VM_PENDING_SETSTATE
        SEED $02F4,   7, 0      ; VM_GETSTATE_OBJ/RESULT, VM_GETACTOR_QUERY/ID/RESULT
        SEED $19BF,   3, 0      ; VM_PENDING_SETOBJNAME, getDist result, VM_SENTENCE_START_CMD
        SEED $19C3,   5, 0      ; SENT_MBX verb/obj1/obj2 (doSentence args)
        SEED $CFE7,   1, 0      ; VM_PENDING_SENTENCE — junk = phantom SC_002 at boot
        SEED $CFBE,   1, 0      ; VM_GETVERB_RESULT
        SEED $025A,   5, 0      ; camera target x, panning, min x
        SEED $025F,   1, $FF    ; camera max x lo  (max_x = 511: no constraint)
        SEED $0260,   2, 1      ; camera max x hi, VM_CAMERA_FOLLOW (follow ego)
        SEED $0262,   3, 0      ; VM_PENDING_SETCAMERA, setcamera x
        SEED $CFFC,   1, 0      ; FIRST_ROOM_INIT_DONE (first-load gate)
        SEED $CFA5,  13, 0      ; cutscene/override/skip, startobj, talkcolor, stop_walk
        SEED $02C4,  16, 1      ; actor talk colours: all white
        SEED $02D4,   2, 0      ; VM_CUTSCENE_OUTER_ARG, VM_MSG_ACTOR
        SEED $CF8D,   3, 0      ; VM_DIALOGUE_CMD / CHOICE_ID / MSG_ID
        SEED $CB42,   2, 0      ; MSGID_HI_FETCH, DLG_MSGID_HI_BITS
        SEED $0301,   3, 0      ; VM_SETOBJNAME obj lo/hi, msg
        SEED $0C08,  10, 0      ; npc1/2 target x/y, npc1/2 walking
        SEED $CFF7,   1, $FF    ; VM_GETDIST_OWNER: no pending owner slot
        SEED $1539,   1, $FF    ; VM_SETSCREEN_REQ: no pending request
        SEED $0284,   1, 18     ; HELPER_ROWS default (18-row wide scroll)
        SEED_BIG $2000 + 8*720, 2240, 0         ; bitmap rows 18-24 (UI area)
        SEED_BIG $0400 + 720,   280, 0          ; screen RAM rows 18-24
        SEED_BIG $D800, 1000, 0                 ; colour RAM (I/O is mapped here)
        SEED $0800 + 320, 128, 0  ; NPC2 sprite pair (no graphics assigned yet)
        SEED $1DF7,  10, 0      ; MUG_DYN_CLASS overlay (after obj_init's obj_state fill)
        SEED $1970,  48, 0      ; PERSIST_VAL (persistent ext-state overlay)
        SEED $0BEF,   2, 0      ; EXT2 count + ovf
.if OBJBITS_BYTES
        SEED OBJBITS_ADDR, OBJBITS_BYTES, 0 ; object-state bitset (HIRAM, outside BSS: zerobss misses it)
.endif
.if OBJSTORE_BYTES
        SEED OBJSTORE_ADDR, OBJSTORE_BYTES, 0   ; RAM under the KERNAL survives a reset
.endif
        SEED $FF80,  32, 0      ; ACTOR_ELEV_LO/HI[16] (HIRAM: a warm reset keeps it)
        ; Per-actor chore state (romcall.h ACTOR_TALK_*/ACTOR_CHORE*): under the
        ; KERNAL below cc65 BSS, so neither power-on nor zerobss sets it.
        SEED $FA00,  16, GAME_TALK_START_DEFAULT ; ACTOR_TALK_START[16]
        SEED $FA10,  16, GAME_TALK_STOP_DEFAULT  ; ACTOR_TALK_STOP[16]
        SEED $FA20,  16, $FF    ; ACTOR_CHORE[16] = ACTOR_CHORE_NONE
        SEED $FA30,  16, 0      ; ACTOR_CHORE_SER[16]
        SEED $FA40,  16, $FF    ; ACTOR_FACING[16] = ACTOR_FACING_NONE
        SEED $1FCD,   1, 0      ; CHORE_SERIAL
.if GAME_VERB_LABEL_COUNT
        SEED $FFBF,   4, 0      ; VERB_DIRTY (high RAM: never cleared at power-on)
        SEED_BIG VERB_LABELS_ADDR, GAME_VERB_LABEL_COUNT * 16, 0  ; verb label store
.endif
BOOT_SEED_SIZE = * - boot_seed
.assert BOOT_SEED_SIZE < 256, error, "boot_seed: the walker indexes it with X — split it"

; =============================================================================
; Eval stack access - replaces unrolled C stack push/pop code
; =============================================================================

; void vm_eval_push(void)
; Push VM_GLOBAL_VAL to eval stack
; stack[STACK_PTR] = VAL; STACK_PTR++
_vm_eval_push:
        ; Compute address = EVAL_STACK_BASE + STACK_PTR * 2
        lda STACK_PTR
        asl a                   ; STACK_PTR * 2
        clc
        adc #<EVAL_STACK_BASE
        sta ZP_PTR_LO
        lda #>EVAL_STACK_BASE
        adc #0                  ; add carry
        sta ZP_PTR_HI
        ; Write value to stack slot
        ldy #0
        lda VM_GLOBAL_VAL_LO
        sta (ZP_PTR_LO),y
        iny
        lda VM_GLOBAL_VAL_HI
        sta (ZP_PTR_LO),y
        ; Increment STACK_PTR (no overflow check - keep it fast)
        inc STACK_PTR
        rts

; void vm_eval_pop(void)
; Pop eval stack to VM_GLOBAL_VAL
; STACK_PTR--; VAL = stack[STACK_PTR]
_vm_eval_pop:
        ; Underflow returns 0: a wrapped read past the stack feeds garbage
        ; to MOD/DIV, whose loops then hang on huge dividends.
        lda STACK_PTR
        bne @sp_ok
        lda #0
        sta VM_GLOBAL_VAL_LO
        sta VM_GLOBAL_VAL_HI
        rts
@sp_ok:
        ; Decrement STACK_PTR first
        dec STACK_PTR
        ; Compute address = EVAL_STACK_BASE + STACK_PTR * 2
        lda STACK_PTR
        asl a                   ; STACK_PTR * 2
        clc
        adc #<EVAL_STACK_BASE
        sta ZP_PTR_LO
        lda #>EVAL_STACK_BASE
        adc #0                  ; add carry
        sta ZP_PTR_HI
        ; Read value from stack slot
        ldy #0
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_LO
        iny
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_HI
        rts

; =============================================================================
; Binary operator helpers - generic stack access for arbitrary SP
; =============================================================================

; void vm_binop_read(void)
; Reads the two operands for a binary operation at arbitrary stack depth.
; Call AFTER STACK_PTR has been decremented by the binary op handler.
; Output: $CF54/$CF55 = a (value at stack[STACK_PTR])   = top operand
;         $CF5B/$CF5C = b (value at stack[STACK_PTR-1]) = below operand
_vm_binop_read:
        ; Read stack[STACK_PTR] -> a ($CF54/$CF55)
        lda STACK_PTR
        asl a                   ; * 2 for 16-bit entries
        clc
        adc #<EVAL_STACK_BASE
        sta ZP_PTR_LO
        lda #>EVAL_STACK_BASE
        adc #0
        sta ZP_PTR_HI
        ldy #0
        lda (ZP_PTR_LO),y
        sta $CF54               ; a_lo
        iny
        lda (ZP_PTR_LO),y
        sta $CF55               ; a_hi
        ; Read stack[STACK_PTR-1] -> b ($CF5B/$CF5C)
        ; Address = ZP_PTR - 2 (previous 16-bit slot)
        lda ZP_PTR_LO
        sec
        sbc #2
        sta ZP_PTR_LO
        lda ZP_PTR_HI
        sbc #0
        sta ZP_PTR_HI
        ldy #0
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_LO    ; b_lo
        iny
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_HI    ; b_hi
        rts

; void vm_binop_write(void)
; Writes result from VM_GLOBAL_VAL ($CF5B/$CF5C) back to stack[STACK_PTR-1].
; Call AFTER vm_binop_read and computing the result in VM_GLOBAL_VAL_LO/HI.
_vm_binop_write:
        ; Compute address of stack[STACK_PTR-1]
        lda STACK_PTR
        sec
        sbc #1
        asl a                   ; * 2 for 16-bit entries
        clc
        adc #<EVAL_STACK_BASE
        sta ZP_PTR_LO
        lda #>EVAL_STACK_BASE
        adc #0
        sta ZP_PTR_HI
        ldy #0
        lda VM_GLOBAL_VAL_LO
        sta (ZP_PTR_LO),y
        iny
        lda VM_GLOBAL_VAL_HI
        sta (ZP_PTR_LO),y
        rts

; =============================================================================
; SCUMM v5 parameter fetch: opcode bits 7/6/5 mark a parameter as a variable
; reference.  Caller sets VM_OPCODE and VM_FETCH_OFFSET (1 = after the
; opcode), calls with the bit mask, reads VM_GLOBAL_VAL_LO/HI; the offset
; advances.  A variable reference is a 16-bit index read as Global[lo]
; (the hi byte's local/indirect flags are not supported).
; =============================================================================

; Helper: Compute address = script_base + vm_pc + offset
; Input: offset in A
; Output: ZP_PTR_LO/HI = address
; Clobbers: X, Y
compute_fetch_addr:
        tax                     ; Save offset to X
        clc
        lda SCRIPT_BASE_LO
        adc VM_PC_LO
        sta ZP_PTR_LO
        lda SCRIPT_BASE_HI
        adc VM_PC_HI
        sta ZP_PTR_HI
        clc
        txa
        adc ZP_PTR_LO
        sta ZP_PTR_LO
        bcc @done
        inc ZP_PTR_HI
@done:
        rts

; void __fastcall__ vm_fetch_byte_param(u8 mask)
; Fetch a byte parameter, checking if it's a variable reference.
; Input: A = bit mask to check (0x80, 0x40, or 0x20)
; Output: VM_GLOBAL_VAL_LO/HI = 16-bit value (zero-extended for immediate byte)
; Side effect: VM_FETCH_OFFSET advanced by 1 (immediate) or 2 (variable)
_vm_fetch_byte_param:
        sta VM_PARAM_MASK       ; Save mask
        ; Check if opcode bit indicates variable
        and VM_OPCODE
        beq @immediate_byte
        ; Variable reference: read 16-bit var index, fetch from globals
        lda VM_FETCH_OFFSET
        jsr compute_fetch_addr
        ldy #0
        lda (ZP_PTR_LO),y       ; Low byte of var index
        sta VM_GLOBAL_IDX
        lda VM_FETCH_OFFSET
        clc
        adc #2
        sta VM_FETCH_OFFSET
        jmp _vm_read_global     ; Tail call - sets VM_GLOBAL_VAL and returns

@immediate_byte:
        ; Immediate byte: read 1 byte, zero-extend
        lda VM_FETCH_OFFSET
        jsr compute_fetch_addr
        ldy #0
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_LO
        lda #0
        sta VM_GLOBAL_VAL_HI
        ; Advance offset by 1
        inc VM_FETCH_OFFSET
        rts

; void __fastcall__ vm_fetch_word_param(u8 mask)
; Fetch a word parameter, checking if it's a variable reference.
; Input: A = bit mask to check (0x80, 0x40, or 0x20)
; Output: VM_GLOBAL_VAL_LO/HI = 16-bit value
; Side effect: VM_FETCH_OFFSET advanced by 2 (both cases)
_vm_fetch_word_param:
        sta VM_PARAM_MASK       ; Save mask
        ; Check if opcode bit indicates variable
        and VM_OPCODE
        beq @immediate_word
        ; Variable reference: read 16-bit var index, fetch from globals
        lda VM_FETCH_OFFSET
        jsr compute_fetch_addr
        ldy #0
        lda (ZP_PTR_LO),y       ; Low byte of var index
        sta VM_GLOBAL_IDX
        lda VM_FETCH_OFFSET
        clc
        adc #2
        sta VM_FETCH_OFFSET
        jmp _vm_read_global     ; Tail call - sets VM_GLOBAL_VAL and returns

@immediate_word:
        ; Immediate word: read 2 bytes
        lda VM_FETCH_OFFSET
        jsr compute_fetch_addr
        ldy #0
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_LO
        iny
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_HI
        ; Advance offset by 2
        lda VM_FETCH_OFFSET
        clc
        adc #2
        sta VM_FETCH_OFFSET
        rts

.segment "RODATA"

; Per-slot local base tables, all 16 slots (vm_slot_helpers.s).  Local[0..3]:
; 8 B per slot ($023A / $407C / $1578 for slots 0-3 / 4-7 / 8-15), in
; lockstep with vd_local_base (verb_dispatch.s) and wsa_local_base
; (obj_class.s).  Local[4..6]: 6 B per slot.
.import local_base_lo, local_base_hi
.import high_local_base_lo, high_local_base_hi

; =============================================================================
; Boot-time script base sentinel
; =============================================================================
; vm_init points SCRIPT_BASE here so the VM never dispatches from address 0
; before the first slot sets its own.
_test_bytecode:
        .byte $A0               ; STOP (SCUMM 0xA0)


; ============================================================
; vm_byte_cmp - Compare TEMP_RESULT_LO vs TEMP_RESULT_HI
; Sets CMP_RESULT ($CFF8): 1 if LO > HI, 0 if EQ, $FF if LO < HI
; Avoids cc65 runtime calls for > < comparisons in ROM.
; ============================================================
CMP_RESULT      = $CFF8

.export _vm_byte_cmp
_vm_byte_cmp:
        lda $CF53       ; TEMP_RESULT_HI
        cmp $CF52       ; TEMP_RESULT_LO
        beq @equal
        bcs @lo_less    ; carry set: HI >= LO; already != so HI > LO
        ; carry clear: HI < LO => LO > HI
        lda #1
        sta CMP_RESULT
        ldx #0
        rts
@lo_less:
        lda #$FF
        sta CMP_RESULT
        ldx #0
        rts
@equal:
        lda #0
        sta CMP_RESULT
        ldx #0
        rts

VM_OPCODE_COUNT = $CFE1
VM_YIELD_FLAG   = $CF58
YIELD_YIELD     = 1

; Shared: compute ZP_PTR = script_base + vm_pc (used by asm opcode handlers)
setup_fetch_ptr:
        clc
        lda SCRIPT_BASE_LO
        adc VM_PC_LO
        sta ZP_PTR_LO
        lda SCRIPT_BASE_HI
        adc VM_PC_HI
        sta ZP_PTR_HI
        rts

; Shared: advance PC by A bytes
advance_pc:
        clc
        adc VM_PC_LO
        sta VM_PC_LO
        bcc :+
        inc VM_PC_HI
:       rts

.import _vm_putact_enqueue
.import _vm_stop_script

VM_YIELD_FLAG_ADDR = $CF58
YIELD_YIELD_VAL    = 1
PUTACT_ACTOR       = $CF56
ACTOR_ROOM_TABLE   = $CEE6     ; romcall.h ACTOR_ROOM_TABLE: per-actor _room
STOP_SCRIPT_ID     = $CFE0

; ---------------------------------------------------------------------------
; OP_SETSTATE (0x07: obj_lo obj_hi state, 4 bytes) and
; OP_SETSTATE_VAR (0x48: state, 2 bytes; obj_id popped from eval stack).
; ---------------------------------------------------------------------------
.export _vm_op_setstate
VM_PENDING_SETSTATE = $02F0
VM_SETSTATE_OBJ_LO  = $02F1
VM_SETSTATE_OBJ_HI  = $02F2
VM_SETSTATE_VALUE   = $02F3
_vm_op_setstate:
        lda VM_CACHED_OP
        cmp #$48
        beq @ss_var
        ; literal form: obj_lo obj_hi state at PC+1..3 -> $02F1..$02F3
        jsr setup_fetch_ptr
        ldy #3
@ss_cp: lda (ZP_PTR_LO),y
        sta VM_PENDING_SETSTATE,y
        dey
        bne @ss_cp
        lda #4
        bne @ss_common          ; always (A nonzero)
@ss_var:
        ; var form: obj_id from eval stack, state at PC+1
        jsr _vm_eval_pop        ; obj_id → VM_GLOBAL_VAL_LO/HI
        lda VM_GLOBAL_VAL_LO
        sta VM_SETSTATE_OBJ_LO
        lda VM_GLOBAL_VAL_HI
        sta VM_SETSTATE_OBJ_HI
        jsr setup_fetch_ptr
        ldy #1
        lda (ZP_PTR_LO),y
        sta VM_SETSTATE_VALUE
        lda #2
@ss_common:
        pha                     ; save PC advance count
        ; Applied synchronously in Bank 18, because a single-slot mailbox
        ; keeps only the last of several back-to-back setStates in one run.
        ; State < $FE: CONV_FUNC_SET_STATE, and also arm the mailbox so the
        ; game loop's reveal blit fires (its re-apply is idempotent).
        ; $FE/$FF are the converter's class-24 sentinels (set/clear
        ; untouchable): CONV_FUNC_SET_UNTOUCH, which disarms the mailbox so
        ; the drain never applies a sentinel as a state.  Through $1D00,
        ; which keeps the cart on ($0200 would turn it off).
        ldx #$59                ; CONV_FUNC_SET_STATE
        lda VM_SETSTATE_VALUE
        cmp #$FE
        bcs @ss_sent
        lda #1
        sta VM_PENDING_SETSTATE
        bne :+                  ; always (A=1)
@ss_sent:
        ldx #$54                ; CONV_FUNC_SET_UNTOUCH
:       stx $CF07
        jsr $1D00
        pla
        jmp advance_pc

; ---------------------------------------------------------------------------
; OP_ACTOR_CLASS ($9C c, 2 bytes; actor popped from the eval stack).
; Bank 17 only fetches the operands; the body
; (vm/conv_actor_class.s) runs in Bank 18 through the $1D00 trampoline, which
; preserves Y and C.  c = $7F: the class byte is on the stack too, above the
; actor (setClass(a, [Local[n]])).  The body returns C=1 for a classOfIs
; query, with the answer in VM_GLOBAL_VAL_LO/HI to push.
; ---------------------------------------------------------------------------
.export _vm_op_actor_class
VM_ACTOR_CLASS = $414D          ; romcall.h (VMSTATE); vm_init clears it
_vm_op_actor_class:
        jsr setup_fetch_ptr
        ldy #1
        lda (ZP_PTR_LO),y
        cmp #$7F
        bne :+
        jsr _vm_eval_pop        ; var form: the class value
        lda VM_GLOBAL_VAL_LO
:       pha                     ; class byte
        jsr _vm_eval_pop        ; actor -> VM_GLOBAL_VAL_LO/HI
        pla
        tay                     ; Y = class byte, through the trampoline
        lda #$60                ; CONV_FUNC_ACTOR_CLASS
        sta $CF07
        jsr $1D00
        bcc :+
        jsr _vm_eval_push       ; classOfIs answer
:       lda #2
        jmp advance_pc

; ---------------------------------------------------------------------------
; _vm_pickup_state_sync — o4_pickupObject's putState(obj,1), applied at the
; PICKUP opcode so a script's later setState on the same object wins (v4
; items run `pickupObject(n); setState(me,0)`).  Body: conv_set_state.s
; _conv_pickup_state_impl; the obj_pickup drain does owner+inventory only.
; ---------------------------------------------------------------------------
.export _vm_pickup_state_sync
_vm_pickup_state_sync:
        lda #$5E                ; CONV_FUNC_PICKUP_STATE
        sta $CF07
        jmp $1D00               ; Bank-18 sync apply (cart stays on)

; OP_SETBOXFLAGS handler (3 bytes: op box_id flags)
.export _vm_set_box_flags
BOX_FLAGS = $186E       ; 64 B ($186E-$18AD); see gfx/walkbox_asm.s
BOX_FLAGS_SIZE = 64       ; = MAX_WALKBOXES (gfx/walkbox_asm.s); room 39 has 61 boxes
_vm_set_box_flags:
        jsr setup_fetch_ptr
        ldy #1
        lda (ZP_PTR_LO),y      ; box_id
        cmp #BOX_FLAGS_SIZE     ; bounds check — buffer overflow corrupts name_helper
        bcs @skip
        tax
        iny
        lda (ZP_PTR_LO),y      ; flags
        sta BOX_FLAGS,x
@skip:  lda #3
        jmp advance_pc

; ---------------------------------------------------------------------------
; OP_PUTACTINROOM family, one handler; the opcode decides the encoding:
;   0x5F  lit actor, lit room   (3 bytes)
;   0xDF  var actor, lit room   (4 bytes)   actor = Global[byte1]
;   0x78  lit actor, var room   (4 bytes)   room  = Global[byte2]
;   0x79  var actor, var room   (5 bytes)
; A var operand is a 2-byte var index (hi byte ignored), read as Global[lo].
;
; actor_room[aid] (ACTOR_ROOM_TABLE, aid 1..15) is the per-actor _room that
; OP_FOLLOWCAM tests.  Bit 7 on PUTACT_ACTOR is the queue's room-assignment
; flag.  Scratch: room_id is parked in its enqueue slot $02ED and the advance
; size in $02EF; _vm_read_global preserves X and leaves $02ED-$02EF alone.
; ---------------------------------------------------------------------------
.export _vm_handle_putactinroom
.export _vm_handle_putactinroom_v
.export _vm_handle_putactinroom_lv
.export _vm_handle_putactinroom_vv
_vm_handle_putactinroom:
_vm_handle_putactinroom_v:
_vm_handle_putactinroom_lv:
_vm_handle_putactinroom_vv:
        jsr setup_fetch_ptr
        ldy #0
        lda (ZP_PTR_LO),y       ; opcode
        ; room operand offset: 2 (lit actor) or 3 (var actor: 0xDF / 0x79)
        ldx #2
        cmp #$DF
        beq @avar
        cmp #$79
        bne @room
@avar:  ldx #3
@room:
        ; resolve room into $02ED; room is var for 0x78 / 0x79
        cmp #$78
        beq @rvar
        cmp #$79
        beq @rvar
        ; lit room: room_id = byte[room_off]; size = room_off + 1
        txa
        tay
        lda (ZP_PTR_LO),y       ; room_id (literal)
        sta $02ED
        inx                     ; size = room_off + 1
        bne @sizesave           ; always (room_off >= 2)
@rvar:
        ; var room: room_id = Global[byte[room_off]]; size = room_off + 2
        txa
        tay
        lda (ZP_PTR_LO),y       ; room var index lo
        sta VM_GLOBAL_IDX
        jsr _vm_read_global     ; VM_GLOBAL_VAL_LO = room_id; X preserved; clobbers ZP_PTR
        lda VM_GLOBAL_VAL_LO
        sta $02ED
        inx
        inx                     ; size = room_off + 2
        jsr setup_fetch_ptr     ; reload ZP_PTR for the actor read below
@sizesave:
        stx $02EF               ; park advance size
        ; resolve actor_id into A; actor is var for 0xDF / 0x79
        ldy #0
        lda (ZP_PTR_LO),y       ; opcode (re-read; ZP_PTR valid)
        cmp #$DF
        beq @avar2
        cmp #$79
        beq @avar2
        ldy #1
        lda (ZP_PTR_LO),y       ; actor_id (literal)
        jmp @mirror
@avar2:
        ldy #1
        lda (ZP_PTR_LO),y       ; actor var index lo
        sta VM_GLOBAL_IDX
        jsr _vm_read_global     ; VM_GLOBAL_VAL_LO = actor_id
        lda VM_GLOBAL_VAL_LO
@mirror:
        ; A = actor_id. Mirror actor_room[aid] = room_id if aid!=0 and aid<16.
        tax                     ; X = actor_id
        beq @nomirror           ; aid==0 → skip mirror
        cpx #16
        bcs @nomirror           ; aid>=16 → skip mirror
        lda $02ED               ; room_id
        sta ACTOR_ROOM_TABLE,x  ; actor_room[aid] = room_id
@nomirror:
        txa                     ; actor_id
        ora #$80                ; room-assignment queue flag
        sta PUTACT_ACTOR
        ; room_id already at $02ED (x_lo); zero x_mid/x_hi after saving size.
        lda $02EF               ; advance size
        pha                     ; preserve across enqueue
        lda #0
        sta $02EE
        sta $02EF
        jsr _vm_putact_enqueue  ; A = 0 enqueued, 1 = queue full
        cmp #0                  ; explicit test — do not rely on the Z the
        beq @pq_ok              ;   helper happens to return with
        ; Queue full: leave the PC alone and yield, so the game loop drains
        ; and this opcode re-executes next tick.  Re-entry is idempotent —
        ; the actor_room mirror above rewrites the same value.
        pla                     ; drop the advance size, we are not advancing
        lda #YIELD_YIELD_VAL
        sta VM_YIELD_FLAG_ADDR
        rts
@pq_ok:
        ; No yield on success: SCUMM runs a script to its next breakHere,
        ; and an actor-setup burst split across dispatches can be frozen
        ; half-done by another slot's cutscene (room 51's LS_204).
        pla                     ; advance size
        jmp advance_pc

; OP_STOP_SCRIPT handler (2 bytes: op script_id)
.export _vm_handle_stop_script
_vm_handle_stop_script:
        jsr setup_fetch_ptr
        ldy #1
        lda (ZP_PTR_LO),y      ; script_id (target to stop)
        sta STOP_SCRIPT_ID
        jsr _vm_stop_script
        lda #2
        jmp advance_pc

; NO_YIELD_GUARD: armed by OP_STG writing Global[0].  There is no opcode-count
; yield: as in SCUMM, a script runs to an explicit yield point (breakHere,
; WAIT*, room load), since scripts assume no other script interleaves with
; a loop over a shared scratch var.
NO_YIELD_GUARD = $CFD5

; void vm_inc_pc(void)
; Increment 16-bit VM program counter.
_vm_inc_pc:
        inc VM_PC_LO
        bne :+
        inc VM_PC_HI
:       rts

; void vm_op_cursor(void)
; Cursor-visibility opcodes on the cursor refcount (GS_CURSORSTATE_ADDR,
; game.json global_space.cursor_state); handle_input shows the cursor iff the
; signed value is > 0.  Hard ops set 1/0; soft ops inc/dec with no clamp, as
; ScummVM's int8 _cursor.state.
VM_VAR_CURSORSTATE = GS_CURSORSTATE_ADDR
_vm_op_cursor:
        lda VM_CACHED_OP
        cmp #$67                ; CURSOR_ON (CursorShow)
        bne @not_on
        lda #1
        sta VM_VAR_CURSORSTATE
        jmp _vm_inc_pc
@not_on:
        cmp #$68                ; CURSOR_OFF (CursorHide)
        bne @not_off
        lda #0
        sta VM_VAR_CURSORSTATE
        jmp _vm_inc_pc
@not_off:
        cmp #$87                ; CURSOR_SOFT_ON
        bne @soft_off
        inc VM_VAR_CURSORSTATE
        jmp _vm_inc_pc
@soft_off:                      ; $88 = CURSOR_SOFT_OFF
        dec VM_VAR_CURSORSTATE
        jmp _vm_inc_pc

; void __fastcall__ vm_pc_advance(u8 n)
; VM_PC += n (16-bit, carry propagated to PC_HI).
; Input: A = n
; Clobbers: A
_vm_pc_advance:
        clc
        adc VM_PC_LO
        sta VM_PC_LO
        bcc :+
        inc VM_PC_HI
:       rts

; Bit-variable scratch (OP_LDBITVAR_V / OP_STBITVAR_V).
TEMP_SCRATCH = $CF54            ; scratch byte
TEMP_BITNUM  = $CF55            ; bit number (adjusted to 0-7)

; ============================================================
; void vm_op_loadstr_lit(void)
; OP_LOADSTR_LIT (0x7B): SCUMM string_ops sub-op 1 (loadString).
; Bytecode: 0x7B slot len payload[len]
;
; Expands the payload (template escapes included) into the one
; STRING_LOAD_BUF shared by all slots, last load wins: SCUMM scripts consume
; a loaded string at once.  The converter (ls.py) prints the distinct-slot
; set so a game that breaks this is noticed.  Output is capped at 95 bytes
; plus NUL; the PC advances by the raw len.  On a GAME_STRING_STORE game a
; nonzero slot is also kept in the string store.
;
; Scratch: $CF54 raw len, $CF55 escape kind, $CF56 payload index
; ============================================================
LOADSTR_RAW_LEN     = $CF54
LOADSTR_CLAMPED_LEN = $CF55
LOADSTR_IDX         = $CF56

STRING_LOAD_LEN_ADDR = $16A9
STRING_LOAD_BUF_ADDR = $16AA

; Template escapes in the payload (tools/convert/scumm2mi64/opcodes.py MSG_TPL_*),
; each followed by a SCUMM64 global index.
MSG_TPL_GETVERB = $02           ; reserved
MSG_TPL_GETNAME = $03           ; name of the object in Var[g]
MSG_TPL_GETINT  = $04           ; reserved
MSG_TPL_GETSTRING = $05         ; contents of SCUMM string slot n (string store)
MSG_TPL_LAST    = $05
MSG_BUFFER_ADDR     = $CE20         ; romcall.h MSG_BUFFER: room_msg.s get_room_message's copy
OBJ_NAME_BUFFER     = $03C0         ; romcall.h OBJ_NAME_BUFFER: svc_objname stage + result
MAINCALL_IDX_STARTOBJ = 7       ; romcall_asm.s: vector 7, multiplexed by Y
.import maincall_sync           ; vm/vm_slot_helpers.s

GSCRIPT_ACTIVE_FLAG = $026F     ; nonzero ⇒ current slot is streaming, use refill

.import _gscript_check_refill

; A streaming (global) script runs from a 32-byte window (GSCRIPT_BUF,
; refilled before each opcode), shorter than a loadString payload, so the
; payload is read a byte at a time with a refill check between bytes (a
; no-op for room scripts).

_vm_op_loadstr_lit:
        jsr loadstr_rename_wait
        bcc :+
        rts                     ; a rename is pending: retry next tick
:
        ; Read slot at PC+1.  Every load lands in STRING_LOAD_BUF; on a
        ; GAME_STRING_STORE game a non-zero slot is also kept in the string
        ; store (the converter writes 0 for slots outside it).
        lda #1
        jsr _vm_fetch_byte
.if GAME_STRING_STORE
        pha                     ; the slot, for str_store_put at the end
.endif

        ; Read raw len at PC+2: the number of PAYLOAD bytes (escapes and
        ; their operands included), so it alone advances the PC.
        lda #2
        jsr _vm_fetch_byte
        sta LOADSTR_RAW_LEN

        ; Past the header (op + slot + len).
        lda #3
        jsr _vm_pc_advance

        ; Copy the payload one byte at a time (refilling the streaming
        ; buffer as needed), expanding template escapes; the OUTPUT index is
        ; STRING_LOAD_LEN itself, capped at 95 (trailing NUL).
        lda #0
        sta LOADSTR_IDX
        sta STRING_LOAD_LEN_ADDR
loadstr_body:                   ; OP_LOADSTR_MSG joins here (RAW_LEN = 0)
@copy_loop:
        jsr loadstr_at_end
        bcc :+
        jmp @copy_done
:       jsr loadstr_next        ; A = next payload byte, PC advanced
        cmp #MSG_TPL_GETVERB
        bcc @lit
        cmp #MSG_TPL_LAST+1
        bcc @esc
@lit:   jsr loadstr_put
        jmp @copy_loop
@esc:
        ; ---- template escape ----
        ; $03 g = the name of the object in SCUMM64 Var[g]; $02 / $04 are
        ; reserved (getVerb / getInt, no converted site yet): operand eaten.
        sta LOADSTR_CLAMPED_LEN ; escape kind
        jsr loadstr_at_end
        bcc :+
        jmp @copy_done          ; truncated escape: stop
:       jsr loadstr_next        ; A = global index (string slot for $05)
        ldx LOADSTR_CLAMPED_LEN
.if GAME_STRING_STORE
        cpx #MSG_TPL_GETSTRING
        bne @not_str
        jsr str_store_append    ; the slot's text (none: nothing, SCUMM's "")
        jmp @copy_loop
@not_str:
.endif
        cpx #MSG_TPL_GETNAME
        bne @copy_loop
        asl a                   ; Var[g] at $CC20 + 2g (g < 256)
        tax
        bcs @hi_page
        lda $CC20,x
        ldy $CC21,x
        jmp @staged
@hi_page:
        lda $CD20,x
        ldy $CD21,x
@staged:
        sta OBJ_NAME_BUFFER         ; obj id -> svc_objname (MAINCALL 7, Y = 5)
        sty OBJ_NAME_BUFFER+1
        lda LOADSTR_IDX         ; MAIN may use $CF54-$CF56: keep them
        pha
        lda LOADSTR_RAW_LEN
        pha
        ldy #5
        ldx #MAINCALL_IDX_STARTOBJ * 2
        jsr maincall_sync
        pla
        sta LOADSTR_RAW_LEN
        pla
        sta LOADSTR_IDX
        ldy #0
@name:  lda OBJ_NAME_BUFFER,y   ; NUL-terminated, <= 31 chars
        bne :+
        jmp @copy_loop
:
        ; The name buffer holds the font's PETSCII-shifted text (lower case
        ; at $41-$5A, capitals at $C1-$DA); STRING_LOAD_BUF is ASCII, which
        ; the consumers shift themselves (dlg_petscii) -- shifting a name
        ; twice made "pearly-white bra" PEARLY-WHITE BRA.  Back to ASCII.
        ; '_' is SCUMM's '@' name padding, which ScummVM never draws.
        cmp #'_'
        beq @nskip
        cmp #$41
        bcc @nput
        cmp #$5B
        bcs :+
        ora #$20                ; $41-$5A: lower case
        bne @nput               ; always
:       cmp #$C1
        bcc @nput
        cmp #$DB
        bcs @nput
        and #$7F                ; $C1-$DA: capitals
@nput:  jsr loadstr_put
@nskip: iny
        bne @name               ; always (Y <= 31)
@copy_done:
        ; NUL terminator at STRING_LOAD_BUF[len]; the PC already sits after
        ; the payload (every byte was read through loadstr_next).
        ldx STRING_LOAD_LEN_ADDR
        lda #0
        sta STRING_LOAD_BUF_ADDR,x
.if GAME_STRING_STORE
        pla                     ; the slot
        beq :+
        jmp str_store_put       ; keep STRING_LOAD_BUF as that slot
:
.endif
        rts

; A = the next payload byte; PC and LOADSTR_IDX advanced past it.  The
; refill check keeps a streaming script's window ahead of the read.
; Clobbers X.
loadstr_next:
        lda LOADSTR_RAW_LEN
        bne @pc
        ldx LOADSTR_IDX         ; OP_LOADSTR_MSG: the fetched room message
        inc LOADSTR_IDX
        lda MSG_BUFFER_ADDR,x
        rts
@pc:    lda GSCRIPT_ACTIVE_FLAG
        beq :+
        lda ACTIVE_SLOT
        jsr _gscript_check_refill
:       lda #0
        jsr _vm_fetch_byte
        pha
        jsr _vm_inc_pc
        inc LOADSTR_IDX
        pla
        rts

; C = 1 when the payload is used up: LOADSTR_IDX reached RAW_LEN, or, for
; OP_LOADSTR_MSG (RAW_LEN = 0), the message's NUL.  Clobbers A, X.
loadstr_at_end:
        lda LOADSTR_RAW_LEN
        beq @msg
        lda LOADSTR_IDX
        cmp LOADSTR_RAW_LEN
        rts
@msg:   ldx LOADSTR_IDX
        lda MSG_BUFFER_ADDR,x
        cmp #1                  ; C = 1 unless the byte is the NUL
        bcc @end
        clc
        rts
@end:   sec
        rts

; ============================================================
; OP_LOADSTR_MSG ($BD): BD msg -- room message `msg` (OP_MSGHI prefix for
; >= 256) as a template: MAIN fetches it into MSG_BUFFER (MAINCALL 7, Y = 6:
; obj_class.s svc_roommsg -> get_room_message), then the LOADSTR_LIT body
; expands it into STRING_LOAD_BUF, reading the buffer up to its NUL.  A
; template print costs 2 bytes this way (MI2's bones song repeats its two
; lines 48 times).
; ============================================================
.export _vm_op_loadstr_msg
_vm_op_loadstr_msg:
        jsr loadstr_rename_wait
        bcc :+
        rts                     ; a rename is pending: retry next tick
:       lda #1
        jsr _vm_fetch_byte
        sta OBJ_NAME_BUFFER     ; msg id -> svc_roommsg
        ldy #6
        ldx #MAINCALL_IDX_STARTOBJ * 2
        jsr maincall_sync       ; MSG_BUFFER = the text ("" if none)
        lda #2
        jsr _vm_pc_advance
.if GAME_STRING_STORE
        lda #0
        pha                     ; slot 0: not kept in the string store
.endif
        lda #0
        sta LOADSTR_RAW_LEN     ; message mode
        sta LOADSTR_IDX
        sta STRING_LOAD_LEN_ADDR
        jmp loadstr_body

; loadstr_rename_wait — C = 1 (and YIELD_YIELD set, PC untouched) while a
; setObjectName is still in the mailbox.  SCUMM renames at once; SCUMM64's
; MAIN applies it after the tick, so a template built now would expand the
; old name (MI2 room 32's card catalog).  It cannot be applied from here:
; the rename's message fetch reuses MSG_BUFFER, which OP_LOADSTR_MSG reads.
VM_PENDING_SETOBJNAME = $19BF   ; romcall.h
loadstr_rename_wait:
        lda VM_PENDING_SETOBJNAME
        clc
        beq :+
        lda #1                  ; YIELD_YIELD
        sta $CF58               ; VM_YIELD_FLAG
        sec
:       rts

; Append A to STRING_LOAD_BUF unless 95 bytes are already there.
; Preserves Y.  Clobbers X.
loadstr_put:
        ldx STRING_LOAD_LEN_ADDR
        cpx #95
        bcs :+
        sta STRING_LOAD_BUF_ADDR,x
        inc STRING_LOAD_LEN_ADDR
:       rts

.if GAME_STRING_STORE
; ============================================================
; String store — SCUMM string slots for a game that declares them
; (patches.json string_slots.store).
; 112 B in MAIN after VMSTATE's globals (vm_main_state.s vm_str_store,
; GAME_STR_STORE_ADDR).
;   +0          used: bytes of entries that follow
;   +1..        entries [slot, len, text[len]], oldest first
; A write replaces the slot's entry; when the new one does not fit, the
; oldest entries go first.  Not in the save vector: MI2's string sites write
; the slot in the room that reads it.
; Scratch: $F9/$FA (synchronous, as conv_class24.s uses them).
; ============================================================
STR_STORE      = GAME_STR_STORE_ADDR
STR_STORE_USED = STR_STORE
STR_STORE_CAP  = 111
SS_SLOT = $F9
SS_NEED = $FA

; A = slot -> C = 1 and X = the entry's offset (STR_STORE+1+X = slot byte),
; C = 0 when the slot has none.  Clobbers A.
str_store_find:
        sta SS_SLOT
        ldx #0
@f:     cpx STR_STORE_USED
        bcs @no
        lda STR_STORE+1,x
        cmp SS_SLOT
        beq @yes
        txa
        clc
        adc STR_STORE+2,x       ; + len
        adc #2                  ; + header
        tax
        bcc @f
@no:    clc
        rts
@yes:   sec
        rts

; A = slot: append its text to STRING_LOAD_BUF (nothing for an empty slot).
str_store_append:
        jsr str_store_find
        bcc @r
        lda STR_STORE+2,x       ; len
        sta SS_NEED
        txa
        tay
@a:     lda SS_NEED
        beq @r
        lda STR_STORE+3,y
        jsr loadstr_put         ; preserves Y
        iny
        dec SS_NEED
        jmp @a
@r:     rts

; Drop the entry at offset X: shift what follows down, used -= its size.
; Clobbers A, X, Y.
str_store_drop:
        lda STR_STORE+2,x
        clc
        adc #2
        sta SS_NEED             ; entry size
        txa
        clc
        adc SS_NEED
        tay                     ; Y = first byte after it
@sh:    cpy STR_STORE_USED
        bcs @done
        lda STR_STORE+1,y
        sta STR_STORE+1,x
        inx
        iny
        bne @sh
@done:  lda STR_STORE_USED
        sec
        sbc SS_NEED
        sta STR_STORE_USED
        rts

; A = slot: keep STRING_LOAD_BUF (STRING_LOAD_LEN bytes) as that slot.
str_store_put:
        pha
        jsr str_store_find
        bcc :+
        jsr str_store_drop      ; the slot's old text
:       pla
        sta SS_SLOT
        lda STRING_LOAD_LEN_ADDR
        cmp #STR_STORE_CAP - 2 + 1
        bcc :+
        lda #STR_STORE_CAP - 2  ; longer than the whole store: keep its head
        sta STRING_LOAD_LEN_ADDR
:
@room:  lda STRING_LOAD_LEN_ADDR
        clc
        adc #2
        adc STR_STORE_USED
        cmp #STR_STORE_CAP + 1
        bcc @fits
        ldx #0                  ; full: drop the oldest entry
        lda SS_SLOT
        pha
        jsr str_store_drop
        pla
        sta SS_SLOT
        jmp @room
@fits:  ldx STR_STORE_USED
        lda SS_SLOT
        sta STR_STORE+1,x
        lda STRING_LOAD_LEN_ADDR
        sta STR_STORE+2,x
        ldy #0
@cp:    cpy STRING_LOAD_LEN_ADDR
        bcs @end
        lda STRING_LOAD_BUF_ADDR,y
        sta STR_STORE+3,x
        inx
        iny
        bne @cp
@end:   lda STR_STORE_USED
        clc
        adc STRING_LOAD_LEN_ADDR
        adc #2
        sta STR_STORE_USED
        rts

; ============================================================
; OP_STR_COPY ($BC): copyString(dst, src) — BC dst src (3 bytes).
; The source goes through STRING_LOAD_BUF (it is the "current load" and
; nothing reads it across a copyString), then into dst.  An empty source
; makes dst empty.
; ============================================================
.export _vm_op_str_copy
_vm_op_str_copy:
        lda #2
        jsr _vm_fetch_byte      ; src
        jsr str_store_find
        lda #0
        bcc @put                ; empty source
        lda STR_STORE+2,x
        sta SS_NEED
        ldy #0
@c:     cpy SS_NEED
        bcs @n
        lda STR_STORE+3,x
        sta STRING_LOAD_BUF_ADDR,y
        inx
        iny
        bne @c
@n:     tya
@put:   sta STRING_LOAD_LEN_ADDR
        tay
        lda #0
        sta STRING_LOAD_BUF_ADDR,y
        lda #1
        jsr _vm_fetch_byte      ; dst
        jsr str_store_put
        lda #3
        jmp _vm_pc_advance
.endif

; ============================================================
; Shared setup for OP_LDBITVAR_V / OP_STBITVAR_V.
;
; Bit storage MUST match emit_bit_read / emit_bit_write in
; tools/convert/scumm2mi64/opcodes.py: a flat bit array from PACKED_BIT_BASE
; (game_limits.inc), byte N/8, bit N%8.
;
; On entry: PC points at the opcode (0x7C or 0x7D); stack top = INDEX.
; On exit:
;   $CF54/$CF55 = byte_offset (from PACKED_BIT_BASE)
;   $CF56 = bit_mask    (1 << (bit_num & 7))
;   index popped.
; ============================================================
BITV_BIT_NUM_LO = $CF54
BITV_BIT_NUM_HI = $CF55
BITV_BIT_MASK   = $CF56

.if GAME_TEXT_POSITION
.import _vm_text_slot_resolve       ; vm_slot_helpers.s
.endif

_vm_bitvar_v_setup:
        lda #1
        jsr _vm_fetch_byte
        sta BITV_BIT_NUM_LO
        lda #2
        jsr _vm_fetch_byte
        sta BITV_BIT_NUM_HI
        jsr _vm_eval_pop            ; index → VM_GLOBAL_VAL
        lda BITV_BIT_NUM_LO
        clc
        adc VM_GLOBAL_VAL_LO
        sta BITV_BIT_NUM_LO
        lda BITV_BIT_NUM_HI
        adc VM_GLOBAL_VAL_HI
        sta BITV_BIT_NUM_HI
        ; Build mask = 1 << (bit_num & 7) — must read bit_num before shifting
        lda BITV_BIT_NUM_LO
        and #$07
        tax
        lda #$01
        cpx #0
        beq @msk_done
@msk_loop:
        asl a
        dex
        bne @msk_loop
@msk_done:
        sta BITV_BIT_MASK
        ; byte_offset = bit_num >> 3
        ldx #3
@shr3:
        lsr BITV_BIT_NUM_HI
        ror BITV_BIT_NUM_LO
        dex
        bne @shr3
        rts

; ============================================================
; OP_LDBITVAR_V (0x7C): pop INDEX, push Bit[bit_base + INDEX].
; Bytecode: 0x7C bit_base_lo bit_base_hi    (3 bytes)
; ============================================================
_vm_op_ldbitvar_v:
        jsr _vm_bitvar_v_setup
        ldx BITV_BIT_NUM_LO         ; byte_offset
.if PACKED_BIT_WIDE
        lda BITV_BIT_NUM_HI         ; offset >= 256: second page (Zak's
        beq :+                      ;   identity bits span Var[0..175])
        lda PACKED_BIT_BASE+$100,x
        jmp :++
:       lda PACKED_BIT_BASE,x
:
.else
        lda PACKED_BIT_BASE,x
.endif
        and BITV_BIT_MASK           ; isolate target bit
        beq @zero
        lda #1
@zero:
        sta VM_GLOBAL_VAL_LO
        lda #0
        sta VM_GLOBAL_VAL_HI
        jsr _vm_eval_push
        lda #3
        jmp _vm_pc_advance          ; tail call

; ============================================================
; OP_STBITVAR_V (0x7D): pop INDEX, pop VALUE, set Bit[bit_base+INDEX].
; Bytecode: 0x7D bit_base_lo bit_base_hi    (3 bytes)
; Stack order [..., VALUE, INDEX] mirrors OP_STA_INDEXED.
; ============================================================
_vm_op_stbitvar_v:
        jsr _vm_bitvar_v_setup
        jsr _vm_eval_pop            ; value → VM_GLOBAL_VAL
.if PACKED_BIT_WIDE
        ; offset >= 256 (identity bits past Var[127]): second page.
        lda BITV_BIT_NUM_HI
        beq @page0
        ldx BITV_BIT_NUM_LO
        lda VM_GLOBAL_VAL_LO
        ora VM_GLOBAL_VAL_HI
        beq @clr1
        lda PACKED_BIT_BASE+$100,x
        ora BITV_BIT_MASK
        sta PACKED_BIT_BASE+$100,x
        lda #3
        jmp _vm_pc_advance
@clr1:  lda BITV_BIT_MASK
        eor #$FF
        and PACKED_BIT_BASE+$100,x
        sta PACKED_BIT_BASE+$100,x
        lda #3
        jmp _vm_pc_advance
@page0:
.endif
        lda VM_GLOBAL_VAL_LO
        ora VM_GLOBAL_VAL_HI
        beq @clear
        ldx BITV_BIT_NUM_LO
        lda PACKED_BIT_BASE,x
        ora BITV_BIT_MASK
        sta PACKED_BIT_BASE,x
        lda #3
        jmp _vm_pc_advance          ; tail call
@clear:
        lda BITV_BIT_MASK
        eor #$FF
        ldx BITV_BIT_NUM_LO
        and PACKED_BIT_BASE,x
        sta PACKED_BIT_BASE,x
        lda #3
        jmp _vm_pc_advance          ; tail call

; ============================================================
; SCUMM string slot 29 backing store: the game's byte-array slot
; (patches.json string_slots.byte_array_slot; MI1's insult-fight table).
; The converter emits STR_GET/SETCHAR only for that slot.  game.c's
; str29_buf[112], in segment STR29 ($1900, c64_4000.cfg); this bank links
; separately, so the address is an equate: keep it in step with the cfg.
; ============================================================
_str29_buf := $1900

; ============================================================
; OP_STR_GETCHAR (0x7E): pop OFFSET, push str29_buf[OFFSET & $FF].
; Bytecode: 0x7E    (1 byte, no immediate operand)
; SCUMM string_ops sub=4 (getStringChar) on slot 29.
; Push width is 16-bit (hi=0); SCUMM characters are unsigned bytes.
;
; A game with patches.json string_slots.choice (MI2: the bone-dance code,
; string 46) has no byte-array slot; there the op reads that slot instead:
; pop OFFSET, pop SELECTOR (global_space.string_choice, 1..N), push
; table[SELECTOR-1][OFFSET], 0 when either is out of range (no code yet).
; The table is generated from the game's data (game_limits.inc).
; ============================================================
_vm_op_str_getchar:
.if GAME_STR_CHOICE_N
        jsr _vm_eval_pop            ; VM_GLOBAL_VAL = offset
        lda VM_GLOBAL_VAL_HI
        bne :+
        lda VM_GLOBAL_VAL_LO
        cmp #GAME_STR_CHOICE_W
        bcc :++
:       lda #$FF                    ; offset out of range
:       pha
        jsr _vm_eval_pop            ; VM_GLOBAL_VAL = selector
        pla
        tax
        lda VM_GLOBAL_VAL_HI
        bne @none
        ldy VM_GLOBAL_VAL_LO
        beq @none
        cpy #GAME_STR_CHOICE_N + 1
        bcs @none
        cpx #$FF
        beq @none
        txa
@row:   dey                         ; A = offset + (selector-1) * W (< 256)
        beq @at
        adc #GAME_STR_CHOICE_W      ; C = 0: every sum stays below 256
        bcc @row
@at:    tax
        lda str_choice_tab,x
        .byte $2C                   ; BIT abs: skip the lda #0
@none:  lda #0
.else
        jsr _vm_eval_pop            ; VM_GLOBAL_VAL = offset
        ldx VM_GLOBAL_VAL_LO        ; offset low byte indexes the buffer
        lda _str29_buf,x
.endif
        sta VM_GLOBAL_VAL_LO
        lda #0
        sta VM_GLOBAL_VAL_HI
        jsr _vm_eval_push
        jmp _vm_inc_pc              ; tail call

.if GAME_STR_CHOICE_N
str_choice_tab:
        GAME_STR_CHOICE_TABLE
.endif

; ============================================================
; OP_STR_SETCHAR (0x7F): pop OFFSET, pop VALUE, store
; str29_buf[OFFSET & $FF] = VALUE & $FF.
; Bytecode: 0x7F    (1 byte, no immediate operand)
; Stack order [..., VALUE, OFFSET] — offset on top, mirrors STG_INDEXED.
; SCUMM string_ops sub=3 (setStringChar) on slot 29.
; ============================================================
_vm_op_str_setchar:
        jsr _vm_eval_pop            ; VM_GLOBAL_VAL = offset
        ldx VM_GLOBAL_VAL_LO        ; preserve offset in X
        jsr _vm_eval_pop            ; VM_GLOBAL_VAL = value
        lda VM_GLOBAL_VAL_LO
        sta _str29_buf,x
        jmp _vm_inc_pc              ; tail call

; ============================================================
; OP_DIALOGUE_ADD_DYN (0xB4): dynamic-text dialog choice.
; Bytecode: 0xB4 (1 byte).  Pops 16-bit choice_id from eval stack.
;
; While VM_DIALOGUE_CMD still holds an unprocessed command, yield and retry
; (as OP_DIALOGUE_ADD).  Otherwise post CMD 5 with the choice id; game/
; dlg_cmd.s copies STRING_LOAD_BUF into the choice's DLG_DYN_TEXT slot.
; ============================================================
_vm_op_dialogue_add_dyn:
        lda $CF8D                   ; VM_DIALOGUE_CMD
        bne @yield
        jsr _vm_eval_pop            ; choice_id → VM_GLOBAL_VAL
        lda $CF5B                   ; VM_GLOBAL_VAL_LO
        sta $CF8E                   ; VM_DIALOGUE_CHOICE_ID
        lda #5
        sta $CF8D                   ; VM_DIALOGUE_CMD
        jsr _vm_inc_pc              ; advance past 0xB4
@yield:
        lda #1                      ; YIELD_YIELD
        sta $CF58                   ; VM_YIELD_FLAG
        rts

.if GAME_LABEL_VAR_POS
; ============================================================
; vm_print_at_var_pos: OP_PRINT_AT with col $FE (vm_rom.c; game.json dialect
; "label_var_pos").  Pops the label's SCUMM y, then x (pushed x first):
; col = x / 8, row = the NEAREST cell row (y + 4) / 8, clamped to the
; screen.  Nearest, not floor: MI2 room 80's 7 px line pitch floors two
; lines onto one row (40 and 47 -> 5) but rounds them apart (5, 6).
; ============================================================
.export _vm_print_at_var_pos
_vm_print_at_var_pos:
        jsr _vm_eval_pop            ; y (0..199)
        lda VM_GLOBAL_VAL_LO
        clc
        adc #4
        ror a                       ; 9-bit (y + 4) >> 1
        lsr a
        lsr a
        cmp #25
        bcc :+
        lda #24
:       sta $CFFA                   ; VM_PRINT_AT_ROW
        jsr _vm_eval_pop            ; x (0..319)
        lda VM_GLOBAL_VAL_HI
        lsr a
        lda VM_GLOBAL_VAL_LO
        ror a
        lsr a
        lsr a
        cmp #40
        bcc :+
        lda #39
:       sta $CFF9                   ; VM_PRINT_AT_COL
        rts
.endif

; ============================================================
; OP_PRINT_DYN_VAR (0xB7): dynamic-text actor speech.
; Bytecode: 0xB7 (1 byte).  Pops 16-bit actor_id from eval stack.
; Text source: STRING_LOAD_BUF (set by prior OP_LOADSTR_LIT).
; OP_DLG_PRINT_EGO's mailbox sequence for the popped actor.  SAVED_MSG_ID
; $FD tells game/vm_msg_tick.s to print STRING_LOAD_BUF.
; ============================================================
_vm_op_print_dyn_var:
        jsr _vm_eval_pop            ; actor → VM_GLOBAL_VAL_LO
        lda $CF5B                   ; A = actor_id_lo
        sta $02D5                   ; VM_MSG_ACTOR
        lda #$FD                    ; MSG_ID_DYN_STRBUF (sentinel for renderer)
        sta $1DAB                   ; SAVED_MSG_ID
        lda #$FE                    ; VM_PENDING_MSG = $FE (game-loop sentinel)
        sta $CF6A
        lda #2
        sta $CF6B                   ; VM_MSG_TYPE = 2 (actor speech)
        lda #1
        sta $CF92                   ; VM_MSG_ACTIVE
.if GAME_TEXT_POSITION
        jsr _vm_text_slot_resolve   ; anchor + row
.endif
.if GS_TALK_ACTOR_ADDR
        jsr _vm_talk_actor_sync
.endif
        inc $CF4E                   ; VM_PC_LO++
        bne :+
        inc $CF4F                   ; VM_PC_HI++
:       rts

; ============================================================
; void vm_op_mul(void)
; MUL: pop a, b; push b*a, 16 x 16 -> low 16 bits (SCUMM's int16 product —
; the low word is the same signed or unsigned).  Bytecode: 1 byte.
; Shift-add, MSB-first over b.
; ============================================================
; Product accumulates in $CF52/$CF53 (vm_rom.c TEMP_RESULT_LO/HI scratch).
_vm_op_mul:
        lda STACK_PTR
        cmp #2
        bcc @mul_done           ; underflow: skip, PC still advances
        dec STACK_PTR
        jsr _vm_binop_read      ; a -> $CF54/55, b -> VM_GLOBAL_VAL ($CF5B/5C)
        lda #0
        sta $CF52
        sta $CF53
        ldx #16
@mul_loop:
        asl $CF52            ; product <<= 1
        rol $CF53
        asl VM_GLOBAL_VAL_LO    ; next multiplier bit (MSB first) -> C
        rol VM_GLOBAL_VAL_HI
        bcc @mul_skip
        clc
        lda $CF52
        adc $CF54
        sta $CF52
        lda $CF53
        adc $CF55
        sta $CF53
@mul_skip:
        dex
        bne @mul_loop
        lda $CF52
        sta VM_GLOBAL_VAL_LO
        lda $CF53
        sta VM_GLOBAL_VAL_HI
        jsr _vm_binop_write
@mul_done:
        jmp _vm_inc_pc

; ============================================================
; void vm_op_div(void)
; DIV: pop a, b; push b/a as SCUMM int16 division (C semantics: truncate
; toward zero, so -7/2 = -3).  A zero divisor pushes 0 (SCUMM errors out).
; Bytecode: 1 byte.  Restoring shift-subtract on the magnitudes, then the
; sign is reapplied.
; ============================================================
_vm_op_div:
        lda STACK_PTR
        cmp #2
        bcc @div_done           ; underflow: skip, PC still advances
        dec STACK_PTR
        jsr _vm_binop_read      ; a (divisor) -> $CF54/55, b -> VM_GLOBAL_VAL
        lda $CF55
        eor VM_GLOBAL_VAL_HI
        pha                     ; bit 7 = quotient sign
        ldx #0                  ; |divisor|
        lda $CF55
        bpl :+
        jsr @div_neg
:       ldx #VM_GLOBAL_VAL_LO - $CF54   ; |dividend|
        lda VM_GLOBAL_VAL_HI
        bpl :+
        jsr @div_neg
:       lda #0
        sta $CF52               ; remainder ($CF52/$CF53 scratch, as MUL)
        sta $CF53
        ldx #16
@div_loop:
        asl VM_GLOBAL_VAL_LO    ; dividend/quotient <<= 1, MSB into remainder
        rol VM_GLOBAL_VAL_HI
        rol $CF52
        rol $CF53
        lda $CF52
        sec
        sbc $CF54
        tay
        lda $CF53
        sbc $CF55
        bcc @div_skip           ; remainder < divisor
        sta $CF53
        sty $CF52
        inc VM_GLOBAL_VAL_LO    ; quotient bit = 1
@div_skip:
        dex
        bne @div_loop
        lda $CF54               ; divisor 0: the loop left $FFFF; push 0
        ora $CF55
        bne :+
        sta VM_GLOBAL_VAL_LO
        sta VM_GLOBAL_VAL_HI
:       pla
        bpl :+
        ldx #VM_GLOBAL_VAL_LO - $CF54
        jsr @div_neg
:       jsr _vm_binop_write
@div_done:
        jmp _vm_inc_pc
; Negate the 16-bit word at $CF54+X ($CF54 divisor / +7 = VM_GLOBAL_VAL).
@div_neg:
        lda #0
        sec
        sbc $CF54,x
        sta $CF54,x
        lda #0
        sbc $CF55,x
        sta $CF55,x
        rts

; ============================================================
; void vm_op_mod(void)
; MOD: Pop two values from eval stack, push b % a
; Bytecode: 0x1F (1 byte)
; Uses repeated subtraction (fast for small divisors)
; ============================================================
_vm_op_mod:
        ; Need at least 2 items on stack
        lda STACK_PTR
        cmp #2
        bcc @mod_done           ; not enough items, skip

        ; Pop top (divisor) using vm_eval_pop convention
        ; Decrement stack pointer
        dec STACK_PTR

        ; Read divisor (now at STACK_PTR position)
        ; Eval stack is 16-bit entries at EVAL_STACK_BASE + idx*2
        lda STACK_PTR
        asl a                   ; *2
        tax
        lda EVAL_STACK_BASE,x   ; divisor lo
        sta TEMP_SCRATCH        ; save divisor lo
        lda EVAL_STACK_BASE+1,x ; divisor hi
        sta TEMP_BITNUM         ; save divisor hi (reuse temp)

        ; Read dividend (at STACK_PTR-1)
        dec STACK_PTR
        lda STACK_PTR
        asl a
        tax
        lda EVAL_STACK_BASE,x   ; dividend lo
        sta ZP_PTR_LO           ; use ZP as temp for dividend
        lda EVAL_STACK_BASE+1,x ; dividend hi
        sta ZP_PTR_HI

        ; Check divisor == 0 → push 0
        lda TEMP_SCRATCH
        ora TEMP_BITNUM
        beq @mod_push_zero

        ; 16-bit modulo via repeated subtraction
        ; dividend = ZP_PTR_LO/HI, divisor = TEMP_SCRATCH/TEMP_BITNUM
@mod_loop:
        ; Compare dividend >= divisor
        lda ZP_PTR_HI
        cmp TEMP_BITNUM
        bcc @mod_result         ; hi < divisor_hi → done
        bne @mod_subtract       ; hi > divisor_hi → subtract
        ; hi bytes equal, compare lo
        lda ZP_PTR_LO
        cmp TEMP_SCRATCH
        bcc @mod_result         ; lo < divisor_lo → done
@mod_subtract:
        ; dividend -= divisor
        lda ZP_PTR_LO
        sec
        sbc TEMP_SCRATCH
        sta ZP_PTR_LO
        lda ZP_PTR_HI
        sbc TEMP_BITNUM
        sta ZP_PTR_HI
        jmp @mod_loop

@mod_push_zero:
        lda #0
        sta ZP_PTR_LO
        sta ZP_PTR_HI
@mod_result:
        ; Push remainder to eval stack at STACK_PTR
        lda STACK_PTR
        asl a
        tax
        lda ZP_PTR_LO
        sta EVAL_STACK_BASE,x
        lda ZP_PTR_HI
        sta EVAL_STACK_BASE+1,x
        inc STACK_PTR

@mod_done:
        ; Advance PC by 1
        inc VM_PC_LO
        bne :+
        inc VM_PC_HI
:       rts


; ============================================================
; void vm_op_band(void)
; Bitwise AND: pop a,b; push (a & b)
; Bytecode: 0x01 (1 byte)
; ============================================================
_vm_op_band:
        ; Need at least 2 values on stack
        lda STACK_PTR
        cmp #2
        bcc @band_done
        ; Pop top value (b) — STACK_PTR-1
        dec STACK_PTR
        lda STACK_PTR
        asl a
        tax                     ; X = index of b
        ; a is at X-2
        lda EVAL_STACK_BASE-2,x ; a_lo
        and EVAL_STACK_BASE,x   ; & b_lo
        sta EVAL_STACK_BASE-2,x ; result_lo
        lda EVAL_STACK_BASE-1,x ; a_hi
        and EVAL_STACK_BASE+1,x ; & b_hi
        sta EVAL_STACK_BASE-1,x ; result_hi
@band_done:
        inc VM_PC_LO
        bne :+
        inc VM_PC_HI
:       rts

; ============================================================
; void vm_op_bor(void)
; Bitwise OR: pop a,b; push (a | b)
; Bytecode: 0x02 (1 byte)
; ============================================================
_vm_op_bor:
        ; Need at least 2 values on stack
        lda STACK_PTR
        cmp #2
        bcc @bor_done
        ; Pop top value (b) — STACK_PTR-1
        dec STACK_PTR
        lda STACK_PTR
        asl a
        tax                     ; X = index of b
        ; a is at X-2
        lda EVAL_STACK_BASE-2,x ; a_lo
        ora EVAL_STACK_BASE,x   ; | b_lo
        sta EVAL_STACK_BASE-2,x ; result_lo
        lda EVAL_STACK_BASE-1,x ; a_hi
        ora EVAL_STACK_BASE+1,x ; | b_hi
        sta EVAL_STACK_BASE-1,x ; result_hi
@bor_done:
        inc VM_PC_LO
        bne :+
        inc VM_PC_HI
:       rts

; ============================================================
; Indexed variable access opcodes
;
; OP_LDG_INDEXED (0x6D): 2 bytes — opcode, base
;   Pop index from eval stack, push vm_globals[base + index]
;
; OP_STG_INDEXED (0x64): 2 bytes — opcode, base
;   Pop value, pop index, store to vm_globals[base + index]
;
; OP_LDA_INDEXED (0x65): 3 bytes — opcode, addr_lo, addr_hi
;   Pop index from eval stack, push RAM_array[index]
;
; OP_STA_INDEXED (0x66): 3 bytes — opcode, addr_lo, addr_hi
;   Pop value, pop index, store to RAM_array[index]
;
; All arrays are 16-bit entries.  Address = base_addr + index * 2.
; Reuses TEMP_SCRATCH/TEMP_BITNUM ($CF54/$CF55) as scratch.
; ============================================================

; --- OP_LDG_INDEXED: pop index, push globals[base + index] ---
_vm_op_ldg_indexed:
        ; Fetch base byte from bytecode[1]
        lda #1
        jsr _vm_fetch_byte      ; A = base
        sta TEMP_SCRATCH        ; save base

        ; Pop index from eval stack
        jsr _vm_eval_pop        ; VM_GLOBAL_VAL = index

        ; Compute global index = base + index_lo (ignore index_hi, bases < 256)
        lda TEMP_SCRATCH
        clc
        adc VM_GLOBAL_VAL_LO
        sta VM_GLOBAL_IDX       ; global_idx = base + index

        ; Read the global
        jsr _vm_read_global     ; VM_GLOBAL_VAL = globals[idx]

        ; Push result
        jsr _vm_eval_push

        ; Advance PC by 2
        lda VM_PC_LO
        clc
        adc #2
        sta VM_PC_LO
        bcc :+
        inc VM_PC_HI
:       rts

; --- OP_STG_INDEXED: pop index, pop value, store to globals[base + index] ---
; Stack order: [..., VALUE, INDEX] — index on top (pushed last by converter)
_vm_op_stg_indexed:
        ; Fetch base byte from bytecode[1]
        lda #1
        jsr _vm_fetch_byte      ; A = base
        sta TEMP_SCRATCH        ; save base

        ; Pop index from eval stack (top of stack)
        jsr _vm_eval_pop        ; VM_GLOBAL_VAL = index
        lda TEMP_SCRATCH
        clc
        adc VM_GLOBAL_VAL_LO
        sta VM_GLOBAL_IDX       ; global_idx = base + index

        ; Pop value from eval stack
        jsr _vm_eval_pop        ; VM_GLOBAL_VAL = value

        ; Write the global (VM_GLOBAL_IDX already set, VAL in VM_GLOBAL_VAL)
        jsr _vm_write_global

        ; Advance PC by 2
        lda VM_PC_LO
        clc
        adc #2
        sta VM_PC_LO
        bcc :+
        inc VM_PC_HI
:       rts

; --- OP_LDA_INDEXED: pop index, push RAM_array[index] ---
_vm_op_lda_indexed:
        ; Fetch base address from bytecode[1..2]
        lda #1
        jsr _vm_fetch_byte      ; A = addr_lo
        sta TEMP_SCRATCH
        lda #2
        jsr _vm_fetch_byte      ; A = addr_hi
        sta TEMP_BITNUM

        ; Pop index from eval stack
        jsr _vm_eval_pop        ; VM_GLOBAL_VAL = index

        ; Compute address = base_addr + index * 2
        lda VM_GLOBAL_VAL_LO
        asl a                   ; * 2, carry set if >= 128
        clc
        adc TEMP_SCRATCH        ; + addr_lo
        sta ZP_PTR_LO
        lda TEMP_BITNUM         ; addr_hi
        adc #0                  ; + carry
        sta ZP_PTR_HI

        ; Read 16-bit value from (ZP_PTR)
        ldy #0
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_LO
        iny
        lda (ZP_PTR_LO),y
        sta VM_GLOBAL_VAL_HI

        ; Push result
        jsr _vm_eval_push

        ; Advance PC by 3
        lda VM_PC_LO
        clc
        adc #3
        sta VM_PC_LO
        bcc :+
        inc VM_PC_HI
:       rts

; --- OP_STA_INDEXED: pop index, pop value, store to RAM_array[index] ---
; Stack order: [..., VALUE, INDEX] — index on top (pushed last by converter)
; Uses $CF56/$CF57 as extra scratch for value_lo/value_hi
; (safe — not concurrent with PUTACT which also uses these)
STA_VAL_LO = $CF56
STA_VAL_HI = $CF57

_vm_op_sta_indexed:
        ; Fetch base address from bytecode[1..2]
        lda #1
        jsr _vm_fetch_byte      ; A = addr_lo
        sta TEMP_SCRATCH
        lda #2
        jsr _vm_fetch_byte      ; A = addr_hi
        sta TEMP_BITNUM

        ; Pop index from eval stack (top of stack)
        jsr _vm_eval_pop        ; VM_GLOBAL_VAL = index

        ; Address = base + index*2, stashed in $F5/$F6: the next
        ; vm_eval_pop clobbers ZP_PTR.
        lda VM_GLOBAL_VAL_LO
        asl a                   ; * 2
        clc
        adc TEMP_SCRATCH        ; + addr_lo
        sta $F5                 ; stash final addr_lo in ZP scratch $F5
        lda TEMP_BITNUM         ; addr_hi
        adc #0                  ; + carry
        sta $F6                 ; stash final addr_hi in ZP scratch $F6

        ; Pop value from eval stack (clobbers ZP_PTR — harmless now)
        jsr _vm_eval_pop        ; VM_GLOBAL_VAL = value

        ; Restore target address from stash
        lda $F5
        sta ZP_PTR_LO
        lda $F6
        sta ZP_PTR_HI

        ; Write value to (ZP_PTR)
        ldy #0
        lda VM_GLOBAL_VAL_LO
        sta (ZP_PTR_LO),y
        iny
        lda VM_GLOBAL_VAL_HI
        sta (ZP_PTR_LO),y

        ; Advance PC by 3
        lda VM_PC_LO
        clc
        adc #3
        sta VM_PC_LO
        bcc :+
        inc VM_PC_HI
:       rts

; --- OP_VERB_OFF (0x69): pop verb_id and discard it ---
; The converter emits it only for verbs with no slot (dialogue rounds).
; --- OP_CLEAR_TEXT (0x6A): no operand ---
_vm_op_verb_off:
        jsr _vm_eval_pop
        jmp _vm_inc_pc
_vm_op_clear_text:
        ; print(255,[Text(" ")]): a narrator line replacing the one up, so
        ; (ScummVM actorTalk) the speaker's talk ends now.  MSG_ID_CLEAR
        ; ($FC) tells vm_msg_tick.s to end the line.  Only while an actor
        ; talks (VAR_TALK_ACTOR 1..127): otherwise the text up may be the
        ; engine's own fullscreen hover label, which MI1's per-frame SC_024
        ; would erase every frame.
.if GS_TALK_ACTOR_ADDR
        lda GS_TALK_ACTOR_ADDR
        beq @nopost             ; 0: nobody
        bmi @nopost             ; >= $80: the narrator
        lda #$FC
        sta $CF6A               ; VM_PENDING_MSG = MSG_ID_CLEAR
        lda #$FF                ; owned by no slot: the post-opcode router
        sta $19C2               ;   (vm_rom.c) must not turn it into this
                                ;   script's global message $FE/$1DAB=$FC
@nopost:
        ; ...and the talking actor becomes 255 (setTalkingActor).
        lda #$FF
        jsr vm_talk_actor_set
.endif
        jmp _vm_inc_pc

; ============================================================
; VAR_TALK_ACTOR (game.json global_space.talk_actor; GS_TALK_ACTOR_ADDR = 0
; compiles all of this out).  ScummVM actorTalk calls setTalkingActor on
; every slot-0 print: the actor, or 255 for the narrator.  _vm_talk_actor_sync
; copies the speaker a print just posted (VM_MSG_ACTOR) into the var; any
; byte >= $80 (255, or a coloured narrator $E0|c) is the narrator.  The end
; of an actor's line (stopTalk -> 255) is game/vm_msg_tick.s's.
; ============================================================
.if GS_TALK_ACTOR_ADDR
.export _vm_talk_actor_sync
_vm_talk_actor_sync:
        lda $02D5                   ; VM_MSG_ACTOR
vm_talk_actor_set:
        cmp #$80
        bcc :+
        lda #$FF
:       sta GS_TALK_ACTOR_ADDR
        lda #0
        sta GS_TALK_ACTOR_ADDR+1
        rts
.endif

; --- OP_DLG_PRINT_EGO: print the ego's chosen dialogue line (msg id in
; VM_DLG_EGO_MSG_ID) ---
; VM_PENDING_MSG = $FE bypasses vm_rom.c's post-opcode global-script message
; routing, which would repoint DLG_SOURCE_BANK at the dialogue script's bank;
; the option text is in the room's bank set at DIALOGUE_BEGIN.
; No "message pending" guard: as ScummVM actorTalk, the new line replaces
; whatever is up or queued (ambient chatter would otherwise drop it).
VM_DLG_EGO_MSG_ID  = $19BE
VM_PENDING_MSG_ADDR = $CF6A
VM_MSG_TYPE_ADDR    = $CF6B
VM_MSG_ACTOR_ADDR   = $02D5
VM_MSG_ACTIVE_ADDR  = $CF92
SAVED_MSG_ID        = $1DAB
.export _vm_op_dlg_print_ego
_vm_op_dlg_print_ego:
        ; Save msg_id at $1DAB (game loop reads it when VM_PENDING_MSG=0xFE)
        lda VM_DLG_EGO_MSG_ID
        sta SAVED_MSG_ID
        ; Set actor = VAR_EGO (printEgo)
.if GAME_EGO_DYNAMIC
        lda VAR_EGO_ADDR
.else
        lda #1
.endif
        sta VM_MSG_ACTOR_ADDR
        ; Set VM_PENDING_MSG = 0xFE (bypass global routing, use existing DLG_SOURCE)
        lda #$FE
        sta VM_PENDING_MSG_ADDR
        ; Set msg_type = 2 (actor speech)
        lda #2
        sta VM_MSG_TYPE_ADDR
        ; Set msg_active = 1
        lda #1
        sta VM_MSG_ACTIVE_ADDR
.if GAME_TEXT_POSITION
        jsr _vm_text_slot_resolve   ; anchor + row
.endif
.if GS_TALK_ACTOR_ADDR
        jsr _vm_talk_actor_sync
.endif
        ; Advance PC by 1
        inc VM_PC_LO
        bne :+
        inc VM_PC_HI
:       rts

VM_TALKCOLOR_ACTOR   = $CFAF    ; actorOps target actor (romcall.h)
.import _ega_to_c64             ; vm_rom.c: EGA index -> C64 colour

.if GAME_ACTOR_PALETTE
; -----------------------------------------------------------------------------
; Actor palette (game.json "actor_palette"; romcall.h VM_ACTOR_SPRSRC /
; ACTOR_SPRCOL, docs/known_limitations.md "Actor palette").  A C64 sprite has
; ONE per-actor ink, so of ScummVM's per-actor _palette[] SCUMM64 keeps only the
; remap of the costume's main spr-code EGA colour.
; -----------------------------------------------------------------------------
.export _vm_costume_palette, _vm_actor_palette
VM_ACTOR_SPRSRC      = $413D    ; [16] main colour | $10, 0 = unknown (VMSTATE)
ACTOR_SPRCOL         = $FFD3    ; [16] $80 | C64 colour, 0 = none (under KERNAL)
COSTUME_SPRSRC_COUNT = 128

.segment "CODE"

; vm_costume_palette(A = costume) for the NPC actor VM_TALKCOLOR_ACTOR (< 16,
; checked by the caller).  setActorCostume resets the palette; the costume's
; main colour comes from costume_sprsrc (one nibble per id, even = low).
_vm_costume_palette:
        ldx VM_TALKCOLOR_ACTOR
        pha
        lda #0
        sta ACTOR_SPRCOL,x      ; store-only: this RAM is under the KERNAL
        pla
        beq @none               ; costume 0 (hidden): no colour
        cmp #COSTUME_SPRSRC_COUNT
        bcs @none
        lsr a                   ; C = odd id -> high nibble
        tay
        lda costume_sprsrc+4,y
        bcc @lo
        lsr a
        lsr a
        lsr a
        lsr a
@lo:    and #$0F
        ora #$10                ; 0 stays "unknown"
        .byte $2C               ; BIT abs: skip the lda #0
@none:  lda #0
        sta VM_ACTOR_SPRSRC,x
        rts

; vm_actor_palette: actorOps Palette(slot, colour) — PARAM_1 ($80) / PARAM_2
; ($40) of the sub-op byte select variables, as for STEP_DIST.  Only a remap
; of the actor's main colour shows; anything else is consumed and ignored.
_vm_actor_palette:
        lda #$80
        jsr _vm_fetch_byte_param
        lda VM_GLOBAL_VAL_LO
        clc
        adc #$10                ; slot | $10, as VM_ACTOR_SPRSRC stores it
        pha
        lda #$40
        jsr _vm_fetch_byte_param
        pla
        ldx VM_TALKCOLOR_ACTOR
        cpx #16
        bcs @out
        cmp VM_ACTOR_SPRSRC,x
        bne @out
        lda VM_GLOBAL_VAL_LO
        and #$0F
        tay
        lda _ega_to_c64,y
        ora #$80                ; bit 7 = remapped (ignored by the VIC)
        sta ACTOR_SPRCOL,x
@out:   rts

.segment "RODATA"
; Costume id -> main spr-code EGA colour, nibble-packed behind a tag that
; build_crt.py (COSTUME_SPRSRC_TAG, fill_costume_sprsrc) finds in vm_rom.bin
; and fills from the same spr colour the NPC pool bake used.
costume_sprsrc:
        .byte $C3, $53, $52, $C5
        .res COSTUME_SPRSRC_COUNT / 2, 0
.endif

; -----------------------------------------------------------------------------
; Per-actor talk chores — ScummVM o5_actorOps SO_TALK_ANIMATION (5),
; SO_DEFAULT (8) and SO_ANIMATION_DEFAULT (10); romcall.h ACTOR_TALK_START /
; ACTOR_TALK_STOP.  The tables live
; under the KERNAL: STORE only from here (a read would return KERNAL ROM).
; -----------------------------------------------------------------------------
.export _vm_actor_talkanim, _vm_actor_talk_default
ACTOR_TALK_START = $FA00        ; [16] (romcall.h ACTOR_TALK_START_BASE)
ACTOR_TALK_STOP  = $FA10        ; [16] (romcall.h ACTOR_TALK_STOP_BASE)

.segment "CODE"

; vm_actor_talkanim: actorOps TalkAnimNr(start, stop) for VM_TALKCOLOR_ACTOR.
; PARAM_1 ($80) / PARAM_2 ($40) of the sub-op byte select variables, as for
; STEP_DIST.  Both operands are always consumed; an actor >= 16 stores nothing.
_vm_actor_talkanim:
        lda #$80
        jsr _vm_fetch_byte_param
        lda VM_GLOBAL_VAL_LO
        ldx VM_TALKCOLOR_ACTOR
        cpx #16
        bcs :+
        sta ACTOR_TALK_START,x
:       lda #$40
        jsr _vm_fetch_byte_param
        lda VM_GLOBAL_VAL_LO
        ldx VM_TALKCOLOR_ACTOR
        cpx #16
        bcs :+
        sta ACTOR_TALK_STOP,x
:       rts

; vm_actor_talk_default: initActor(0) and SO_ANIMATION_DEFAULT put the talk
; pair back to the dialect default (game_limits.inc, from game.json
; "scumm_version").  _frame (ACTOR_CHORE) is NOT touched: initActor(0) keeps it.
_vm_actor_talk_default:
        ldx VM_TALKCOLOR_ACTOR
        cpx #16
        bcs :+
        lda #GAME_TALK_START_DEFAULT
        sta ACTOR_TALK_START,x
        lda #GAME_TALK_STOP_DEFAULT
        sta ACTOR_TALK_STOP,x
:       rts

; =============================================================================
; vm_op_actorops — actorOps (SCUMM base $13).
;
; Bytecode: op, actor (byte param, PARAM_1 = op bit $80), sub-op byte, payload.
; Unlike ScummVM, SCUMM64 runs ONE sub-op per opcode: the converter emits one
; ACTOROPS per sub-op and drops the $FF terminator.  The raw sub-op byte goes
; to VM_OPCODE, because ITS bits $80/$40 are v5's PARAM_1/PARAM_2 for the
; payload (ScummVM o5_actorOps re-reads _opcode before each getVarOrDirect*);
; its low 5 bits are the case key (VM_GLOBAL_IDX).
; Payload sizes follow ScummVM's o5_actorOps cases; an unknown key skips 1.
; VM_TALKCOLOR_ACTOR holds the target actor for EVERY sub-op (historical name).
;
; Store-only tables (under the KERNAL, docs: no RMW from ROM-side code):
; ACTOR_ELEV_LO/HI $FF80/$FF90, ACTOR_COSTUME $FFC3, ACTOR_CHORE $FA20.
; =============================================================================
.export _vm_op_actorops
.import _gscript_fill_buffer, _actor_speed_cache_set
.macpack longbranch

ACTOR_TALK_COLOR_BASE = $02C4   ; [16] romcall.h
AO_ACTOR_CHORE      = $FA20     ; [16] romcall.h ACTOR_CHORE_BASE
AO_ACTOR_COSTUME    = $FFC3     ; [16] romcall.h ACTOR_COSTUME_BASE
AO_ACTOR_ELEV_LO    = $FF80     ; [16] romcall.h ACTOR_ELEV_LO
AO_ACTOR_ELEV_HI    = $FF90     ; [16] romcall.h ACTOR_ELEV_HI
EGO_ELEVATION_LO    = $19AC     ; romcall.h
EGO_ELEVATION_HI    = $19AD
VM_EGO_COSTUME_PENDING = $1FCF  ; romcall.h
ASC_BASE            = $CB46     ; [16] gfx/actor_speed.s (entry 0 = mailbox)
; VM_ACTOR_CLASS ($414D, VMSTATE RAM) is defined above (_vm_op_actor_class).
AO_INIT_CLASS_KEEP  = $99       ; ~(ACLASS_FORCECLIP|IGNOREBOXES|TIER_MASK)
AO_COSTUME_NONE     = $FF       ; romcall.h ACTOR_COSTUME_NONE
AO_CHORE_NONE       = $FF       ; romcall.h ACTOR_CHORE_NONE

.segment "CODE"

_vm_op_actorops:
        lda VM_CACHED_OP_ADDR
        sta VM_OPCODE
        lda #1
        sta VM_FETCH_OFFSET
        lda #$80                ; actor: byte param, PARAM_1
        jsr _vm_fetch_byte_param
        lda VM_GLOBAL_VAL_LO
        sta VM_TALKCOLOR_ACTOR
        lda VM_FETCH_OFFSET     ; raw sub-op byte (keeps its PARAM bits)
        jsr _vm_fetch_byte
        sta VM_OPCODE
        and #$1F
        sta VM_GLOBAL_IDX
        inc VM_FETCH_OFFSET
        jsr ao_dispatch         ; every sub-op handler returns with rts
        lda VM_FETCH_OFFSET     ; PC += fetch offset
        sta VM_PARAM_MASK
        jmp _vm_pc_advance

; A = case key (0..$1F).  RTS-dispatch through ao_tab; keys past the table
; are unknown: 1-byte skip, like the 1-byte sub-ops (DUMMY, SOUND, WALKANIM,
; STANDANIM, INIT_ANIM, WIDTH, ALWAYS_ZCLIP, ANIM_SPEED, SHADOW) — that keeps
; the stream roughly aligned when the converter emits something unknown.
ao_dispatch:
        cmp #AO_TAB_N
        bcs ao_skip1
        tax
        lda ao_tab_hi,x
        pha
        lda ao_tab_lo,x
        pha
ao_none:                        ; (no-payload sub-ops land on this rts)
        rts

ao_skip3:                       ; ANIMATION: 3 bytes, skipped
        inc VM_FETCH_OFFSET
ao_skip2:
        inc VM_FETCH_OFFSET
ao_skip1:
        inc VM_FETCH_OFFSET
        rts

; TALKCOLOR: SCUMM writes EGA palette indices; ega_to_c64 (vm_rom.c) maps
; them onto the C64 palette.  Stored straight into the per-actor table, like
; ScummVM's a->_talkColor (a one-entry mailbox lost all but the frame's last).
; tools/convert/scumm2mi64/opcodes.py EGA_TO_C64 is the build-time twin.
ao_talkcolor:
        lda VM_FETCH_OFFSET
        jsr _vm_fetch_byte
        ldx VM_TALKCOLOR_ACTOR
        cpx #16
        bcs ao_skip1
        and #$0F
        tay
        lda _ega_to_c64,y
        sta ACTOR_TALK_COLOR_BASE,x
        bcc ao_skip1            ; always (C clear from cpx #16)

; NAME: null-terminated, skipped.  A streaming slot's 32-byte window holds
; only PC..PC+31 and the refill threshold leaves ~12 bytes of headroom, so
; refill first to start the window at VM_PC (names up to 27 chars fit).
ao_name:
        lda GSCRIPT_ACTIVE_FLAG
        beq @scan
        lda ACTIVE_SLOT
        jsr _gscript_fill_buffer
@scan:  lda VM_FETCH_OFFSET
        jsr _vm_fetch_byte
        cmp #0                  ; (_vm_fetch_byte returns with ldx #0: Z is X's)
        beq ao_skip1            ; consume the null
        inc VM_FETCH_OFFSET
        bne @scan               ; offset never wraps within a script window

; INIT is ScummVM initActor(0): beyond the talk-chore reset ANIM_DEFAULT
; shares, it zeroes _elevation (ego included), clears _forceClip,
; _ignoreBoxes and the script size tier (not _classData), drops the cached
; walk speed (setActorWalkSpeed(8, 2); entry 0 is the $CB46 render mailbox)
; and resets _talkColor to white.
ao_init:
        jsr _vm_actor_talk_default
        lda VM_TALKCOLOR_ACTOR
        and #$0F
        tax
        lda #0
        sta AO_ACTOR_ELEV_LO,x
        sta AO_ACTOR_ELEV_HI,x
        ; The ego's renderer reads EGO_ELEVATION, not the table.
        EGO_CPX
        bne :+
        sta EGO_ELEVATION_LO
        sta EGO_ELEVATION_HI
:       lda VM_ACTOR_CLASS,x
        and #AO_INIT_CLASS_KEEP
        sta VM_ACTOR_CLASS,x
        txa
        beq @out                ; a == 0
        lda VM_TALKCOLOR_ACTOR
        cmp #16
        bcs @out
        lda #0
        sta ASC_BASE,x
        lda #1                  ; C64 white
        sta ACTOR_TALK_COLOR_BASE,x
@out:   rts

; STEP_DIST(sx, sy): PARAM_1/PARAM_2 of the sub-op byte select variables.
; Passed through unscaled (the walker handles sx's half-pixel semantics, y is
; 1:1 with SCUMM), each floored at 1, and cached per actor so it survives
; slot rebinding (LS_202 sets WalkSpeed before putActorInRoom).  The ego's
; also goes straight to walker slot 0: the pre-walk pair $CFC8/9 when no
; walk is live ($CFCD == 0), else backing[0]+24/25 ($CB9A/B).  NPC slots are
; dynamic: game/npc_walk.s applies theirs at walk start.
ao_stepdist:
        lda #$80
        jsr _vm_fetch_byte_param
        lda VM_GLOBAL_VAL_LO
        bne :+
        lda #1
:       sta $CF54
        lda #$40
        jsr _vm_fetch_byte_param
        lda VM_GLOBAL_VAL_LO
        bne :+
        lda #1
:       sta $CF55
        lda VM_TALKCOLOR_ACTOR
        sta $CFCE
        jsr _actor_speed_cache_set
        lda VM_TALKCOLOR_ACTOR
        EGO_CMP
        bne @out
        lda $CF54
        ldx $CF55
        ldy $CFCD
        bne @live
        sta $CFC8
        stx $CFC9
        rts
@live:  sta $CB9A
        stx $CB9B
@out:   rts

; ELEVATION (ScummVM Actor::_elevation, a draw-time y offset): word param,
; PARAM_1 selects a global (how every animated elevation arrives — room 41's
; seagull recomputes Elevation(Local[1]) each frame).  Every actor's lands in
; ACTOR_ELEV_LO/HI (NPC renderer, hit test, getActorElevation); the ego's also
; in EGO_ELEVATION, which its own renderer reads.
ao_elevation:
        lda #$80
        jsr _vm_fetch_word_param
        lda VM_TALKCOLOR_ACTOR
        and #$0F
        tax
        lda VM_GLOBAL_VAL_LO
        sta AO_ACTOR_ELEV_LO,x
        lda VM_GLOBAL_VAL_HI
        sta AO_ACTOR_ELEV_HI,x
        EGO_CPX
        bne @out
        lda VM_GLOBAL_VAL_LO
        sta EGO_ELEVATION_LO
        lda VM_GLOBAL_VAL_HI
        sta EGO_ELEVATION_HI
@out:   rts

; SCALE (ScummVM Actor::setScale): 2 bytes either way (v4 literal pair, or a
; global index with PARAM_1).  Quantized onto the size-tier ladder in Bank 18
; (vm/conv_actor_scale.s) via the $1D00 trampoline, CONV_FUNC_ACTOR_SCALE.
ao_scale:
        lda #$80
        jsr _vm_fetch_word_param
        lda #$61
        sta $CF07
        jmp $1D00

; COSTUME (setCostume), PARAM_1 selects a variable.  The ego has its own
; mailbox (VM_EGO_COSTUME_PENDING).  Any other actor < 16 goes to the
; per-actor table, placed or not; costume 0 (SCUMM's "not drawn") is stored
; as AO_COSTUME_NONE, since the table's 0 means "never set, AC default".
; setActorCostume restarts the costume at its init frame, so the actor's
; posted chore is dropped.
ao_costume:
        lda #$80
        jsr _vm_fetch_byte_param
        lda VM_GLOBAL_VAL_LO
        bne :+
        lda #AO_COSTUME_NONE    ; costume 0, ego too: the ego's mailbox reads
:       ldx VM_TALKCOLOR_ACTOR  ;   0 as "nothing pending" (MI2's coffin
        EGO_CPX                  ;   close-up, room 19, hides Guybrush so)
        bne @npc
        sta VM_EGO_COSTUME_PENDING
.if GAME_EGO_SILHOUETTE .and (.not GAME_ACTOR_PALETTE)
        ; setActorCostume resets the actor's palette, so the ego's silhouette
        ; ends with any costume set.  Z stays set for `beq @chore` below.
        ldy #0
        sty VM_EGO_SIL
        sty VM_EGO_SIL+1
        sty VM_EGO_SIL+3
.endif
.if GAME_EGO_DYNAMIC
        sta AO_ACTOR_COSTUME,x  ; the hand-over parks it from the table
        jmp @chore
.else
        beq @chore              ; always: Z is still cpx #1's
.endif
@npc:   cpx #16
        bcs @out
.if GAME_ACTOR_PALETTE
        pha
        jsr _vm_costume_palette ; setActorCostume resets the actor's palette
        pla                     ;   ($FF = costume 0: no colour, as before)
        ldx VM_TALKCOLOR_ACTOR
.endif
        sta AO_ACTOR_COSTUME,x
@chore: lda #AO_CHORE_NONE
        sta AO_ACTOR_CHORE,x
@out:   rts

; PALETTE(slot, colour): only a remap of the costume's main colour can show
; on a C64 sprite (vm_actor_palette).  Without game.json actor_palette it is
; a 2-byte skip.  TALKANIM(start, stop): per-actor talk chores.
.if GAME_ACTOR_PALETTE
AO_PALETTE = _vm_actor_palette
.elseif GAME_EGO_SILHOUETTE
AO_PALETTE = ao_ego_palette
.else
AO_PALETTE = ao_skip2
.endif

.if GAME_EGO_SILHOUETTE .and (.not GAME_ACTOR_PALETTE)
; ao_ego_palette: actorOps Palette(slot, colour) in a game with
; "ego_silhouette" (Loom room 65: SC_32 maps entries 0-14 to 8 in the
; shadows, SC_33 restores identity).  Only the ego (actor 1, as ao_costume)
; is tracked: VM_EGO_SIL+0/1 = mask of the listed costume colours mapped to
; VM_EGO_SIL+2.  A write of another colour to a listed slot starts the mask
; over at that colour.  VM_EGO_SIL+3 = $80 | C64 colour once every listed
; colour maps to it (the ego draws as a silhouette, game/sprite_rom.s), else
; 0.  Other actors' Palette ops are consumed and ignored.
VM_EGO_SIL = $4171              ; romcall.h; vm/vm_main_state.s asserts it
ao_ego_palette:
        lda #$80
        jsr _vm_fetch_byte_param
        lda VM_GLOBAL_VAL_LO
        and #$0F
        pha                     ; slot
        lda #$40
        jsr _vm_fetch_byte_param
        pla
        ldx VM_TALKCOLOR_ACTOR
        EGO_CPX
        bne @out                ; not the ego
        tax                     ; X = slot
        and #7
        tay
        lda ao_pow2,y           ; the slot's bit in its mask byte
        ldy #0
        cpx #8
        bcs @hi
        and #<GAME_EGO_SIL_MASK
        bcc @chk                ; always (C clear from cpx)
@hi:    iny                     ; slots 8-15: high byte
        and #>GAME_EGO_SIL_MASK
@chk:   beq @out                ; not a listed colour: no effect
        sta VM_EGO_SIL+3        ; (scratch: rewritten below)
        lda VM_GLOBAL_VAL_LO
        and #$0F
        cmp VM_EGO_SIL+2
        beq :+
        sta VM_EGO_SIL+2        ; another colour: start over at it
        lda #0
        sta VM_EGO_SIL
        sta VM_EGO_SIL+1
:       lda VM_EGO_SIL,y
        ora VM_EGO_SIL+3
        sta VM_EGO_SIL,y
        ldx #0                  ; result: off
        lda VM_EGO_SIL
        cmp #<GAME_EGO_SIL_MASK
        bne @set
        lda VM_EGO_SIL+1
        cmp #>GAME_EGO_SIL_MASK
        bne @set
        ldy VM_EGO_SIL+2
        lda _ega_to_c64,y
        ora #$80
        tax
@set:   stx VM_EGO_SIL+3
@out:   rts
ao_pow2: .byte $01, $02, $04, $08, $10, $20, $40, $80
.endif

; Sub-op key -> handler - 1 (RTS dispatch).  Keys follow ScummVM
; o5_actorOps (vm_rom.c ACTOROPS_*).
.define AO_HANDLERS ao_skip1-1, ao_costume-1, ao_stepdist-1, ao_skip1-1, ao_skip1-1, _vm_actor_talkanim-1, ao_skip1-1, ao_skip3-1, ao_init-1, ao_elevation-1, _vm_actor_talk_default-1, AO_PALETTE-1, ao_talkcolor-1, ao_name-1, ao_skip1-1, ao_skip1-1, ao_skip1-1, ao_scale-1, ao_none-1, ao_skip1-1, ao_none-1, ao_none-1
;  $00 DUMMY  $01 COSTUME  $02 STEP_DIST  $03 SOUND  $04 WALKANIM  $05 TALKANIM
;  $06 STANDANIM  $07 ANIMATION  $08 INIT  $09 ELEVATION  $0A ANIM_DEFAULT
;  $0B PALETTE  $0C TALKCOLOR  $0D NAME  $0E INIT_ANIM  $0F (unknown)
;  $10 WIDTH  $11 SCALE  $12 NEVER_ZCLIP  $13 ALWAYS_ZCLIP  $14 IGNORE_BOXES
;  $15 FOLLOW_BOXES  ($16 ANIM_SPEED, $17 SHADOW and up: past the table, 1)
AO_TAB_N = 22

.segment "RODATA"
ao_tab_lo:  .lobytes AO_HANDLERS
ao_tab_hi:  .hibytes AO_HANDLERS
