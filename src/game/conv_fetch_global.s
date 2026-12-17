; conv_fetch_global.s — fetch_dialogue_message's global-script path (Bank 18).
;
; Hand-asm port of game/conv_rom.c conv_fetch_global_impl, to save Bank 18
; space; the C version's comments are kept below where they explain a
; decision.
;
; Reads the message-table base from DLG_SOURCE_* (fixed RAM, visible cart-on)
; and the 16-bit message id from PARAM_E (lo) + MSGID_HI_FETCH (hi; 0 for
; every script except SC_056, whose >255 references set it via OP_MSGHI /
; the dialogue handoff).
; Batch-copies the ASCIIZ string from the global-script ROM bank into
; MSG_BUFFER and returns nothing (the MAIN wrapper returns the fixed
; MSG_BUFFER pointer).
;
; ROM reads go through the $0380 refill wrapper (romcall_asm.s
; refill_from_ram_data): it reads the source pointer from ($F7) and the bank
; from $F9, copies 32 bytes to GSCRIPT_BUF ($1C00), and re-selects this
; bank's ROM before returning, so this code stays mapped across the loop.
; The MAIN wrapper rom_conv_fetch_global re-stamps the refill before the
; dispatch — no callback into MAIN is needed.  The refill preserves X.
;
; Message-table layout (tools/convert/scumm2mi64, global script emit):
;   count       1 byte, or 0x00 + count(LE16) for a wide table (SC_056)
;   offsets     count x LE16, relative to the string area
;   strings     ASCIIZ
;
; Zero page: cc65's ptr1/ptr2/tmp1-tmp3 — the C body used the same runtime
; cells, and no MAIN C state is live across a ROM call.

.export _conv_fetch_global_impl
.importzp ptr1, ptr2, tmp1, tmp2, tmp3

PARAM_E               = $CF0A        ; msg_id lo (romcall.h ROM_PARAM_E)
MSGID_HI_FETCH        = $CB42        ; msg_id hi (romcall.h)
DLG_SOURCE_BANK       = $1DA8        ; romcall.h
DLG_SOURCE_MSG_TBL_LO = $1DA9
DLG_SOURCE_MSG_TBL_HI = $1DAA
GSCRIPT_BUF           = $1C00        ; romcall.h, 32-byte refill window
GSCRIPT_BUF_SIZE      = 32
MSG_BUFFER            = $CE20        ; romcall.h
MSG_BUFFER_SIZE       = 164
REFILL_FROM_RAM       = $0380        ; refill_from_ram (romcall_asm.s)

SRC_LO                = $F7          ; refill source pointer ($F7/$F8)
SRC_HI                = $F8
SRC_BANK              = $F9          ; refill source bank

; ptr2    = tbl (ROM address of the message table: DLG_SOURCE_MSG_TBL + $8000)
; tmp1    = hdr_len (1 or 3)
; tmp2/3  = num_msgs, then num_msgs*2
; ptr1    = msg_id*2, then the string offset
; X       = buf_pos

.segment "CODE"

_conv_fetch_global_impl:
        lda     DLG_SOURCE_BANK
        sta     SRC_BANK
        lda     DLG_SOURCE_MSG_TBL_LO
        sta     ptr2
        sta     SRC_LO
        lda     DLG_SOURCE_MSG_TBL_HI
        clc
        adc     #$80                    ; + $8000 ROM base
        sta     ptr2+1
        sta     SRC_HI
        jsr     REFILL_FROM_RAM                ; batch 1: the table header

        ; Parse the count.  A leading 0x00 byte is the wide-table sentinel:
        ; the real count is the next 2 bytes (LE) and the header is 3 bytes.
        ; Any other leading byte is a normal 1-byte count.
        lda     GSCRIPT_BUF
        bne     @narrow
        lda     GSCRIPT_BUF+1
        sta     tmp2
        lda     GSCRIPT_BUF+2
        sta     tmp3
        lda     #3
        bne     @have_hdr               ; always
@narrow:
        sta     tmp2
        lda     #0
        sta     tmp3
        lda     #1
@have_hdr:
        sta     tmp1

        ; Guard: msg_id >= num_msgs (16-bit unsigned) -> empty string.
        lda     MSGID_HI_FETCH
        cmp     tmp3
        bcc     @in_range
        bne     @empty                  ; mid_hi > nm_hi
        lda     PARAM_E
        cmp     tmp2
        bcc     @in_range
@empty:
        lda     #0
        sta     MSG_BUFFER
        rts

@in_range:
        ; i2 = msg_id * 2 (16-bit)
        lda     PARAM_E
        asl     a
        sta     ptr1
        lda     MSGID_HI_FETCH
        rol     a
        sta     ptr1+1
        ; The offset entry lives at tbl + hdr_len + i2.  It is inside the
        ; header batch only when i2 has no hi byte and hdr_len + i2_lo
        ; neither wraps nor runs past byte 30 (the entry is 2 bytes).
        bne     @far                    ; i2_hi != 0 (flags from rol)
        lda     tmp1
        clc
        adc     ptr1                    ; pos = hdr_len + i2_lo
        bcs     @far                    ; wrapped
        cmp     #GSCRIPT_BUF_SIZE-1
        bcs     @far                    ; pos > 30
        tay
        lda     GSCRIPT_BUF,y
        sta     ptr1
        lda     GSCRIPT_BUF+1,y
        sta     ptr1+1
        jmp     @have_off

@far:   ; Beyond the first batch: refill at the entry's exact position,
        ; src = tbl + hdr_len + i2.
        lda     ptr2
        clc
        adc     tmp1
        sta     SRC_LO
        lda     ptr2+1
        adc     #0
        sta     SRC_HI
        lda     SRC_LO
        clc
        adc     ptr1
        sta     SRC_LO
        lda     SRC_HI
        adc     ptr1+1
        sta     SRC_HI
        jsr     REFILL_FROM_RAM
        lda     GSCRIPT_BUF
        sta     ptr1
        lda     GSCRIPT_BUF+1
        sta     ptr1+1

@have_off:
        ; String ROM address = tbl + hdr_len + num_msgs*2 + str_off
        asl     tmp2                    ; num_msgs*2 (16-bit)
        rol     tmp3
        lda     ptr2
        clc
        adc     tmp1
        sta     SRC_LO
        lda     ptr2+1
        adc     #0
        sta     SRC_HI
        lda     SRC_LO
        clc
        adc     tmp2
        sta     SRC_LO
        lda     SRC_HI
        adc     tmp3
        sta     SRC_HI
        lda     SRC_LO
        clc
        adc     ptr1
        sta     SRC_LO
        lda     SRC_HI
        adc     ptr1+1
        sta     SRC_HI

        ; A script over 16 KB spills its message table into the next EF bank
        ; (build_global_scripts.py): a string past $BFFF is read from bank+1
        ; at -$4000.  The packer keeps the header, the offset table and every
        ; string clear of the boundary, so this is the only place the source
        ; can cross it, and the batches below never do.  SRC_BANK is reloaded
        ; from DLG_SOURCE_BANK on entry, so the step does not leak to the next
        ; fetch.  Max address $8000 + 32 KB - 1: the math above cannot wrap.
        lda     SRC_HI
        cmp     #$C0
        bcc     @same_bank
        sbc     #$40                    ; carry is set
        sta     SRC_HI
        inc     SRC_BANK
@same_bank:

        ; Batch 2+: copy the string, 32 ROM bytes per refill, into
        ; MSG_BUFFER until its terminator or MSG_BUFFER_SIZE-1 bytes.
        ldx     #0                      ; buf_pos
@batch:
        cpx     #MSG_BUFFER_SIZE-1
        bcs     @truncate
        jsr     REFILL_FROM_RAM                ; preserves X
        ldy     #0
@byte:
        cpx     #MSG_BUFFER_SIZE-1
        bcs     @truncate
        lda     GSCRIPT_BUF,y
        sta     MSG_BUFFER,x
        beq     @done                   ; terminator copied
        inx
        iny
        cpy     #GSCRIPT_BUF_SIZE
        bne     @byte
        ; Advance the source by one batch.
        lda     SRC_LO
        clc
        adc     #GSCRIPT_BUF_SIZE
        sta     SRC_LO
        bcc     @batch
        inc     SRC_HI
        jmp     @batch

@truncate:
        lda     #0
        sta     MSG_BUFFER,x
@done:
        rts
