; rom_get_object_name — look up an object's display name in the ROM name bank.
; Hand-written 6502, converted from the cc65 C body in rom/romcall.c to reclaim
; MAIN space.  The C version compiled to 875 bytes: it is deliberately built
; with `#pragma optimize(off)` (so loop state survives the name_copy() calls,
; which clobber cc65's regbank), which forces every local onto the software
; stack — hence the bloat.
;
; C prototype (now a plain extern):
;   const char* rom_get_object_name(u16 obj_id, u8 room_id);
;   cc65 ABI: room_id (rightmost u8) in A; obj_id (u16) on the cc65 stack
;   (jsr popax -> A=lo, X=hi).  Returns char* in A/X (NULL = $0000).
;
; Reads the name bank in three name_copy() passes into the fixed $0340 scratch
; buffer (shared sprite-mask temp area — same buffer the C used, written then
; read atomically, never concurrent with the walker).  Loop state is kept in
; cc65 scratch zeropage (tmp1-4 / ptr1); name_copy's own scratch is $0270-$0274
; and $22-$25 (outside cc65's $02-$1B zeropage), so it never disturbs our state.
; The $1420 name helper leaves the cart OFF ($DE02=$04) on return — fine here
; because this code runs from always-visible MAIN RAM (this is why the routine
; must stay in MAIN, not a cart bank that name_copy would unmap).
;
; Buffer layout (mirrors rom/romcall.c #defines):
;   NAME_DATA_BUF = $0340 (128 B)   OBJ_NAME_BUF = $03C0 (31 B + NUL)
;
; Name bank format: "NM64", ver, room_count, rsvd[2]; room index @ +8
; (room_id, obj_count, data_offset:u16, rsvd:u16) ×N; per-room object index
; (obj_id:u16, str_off:u16) ×count; then the PETSCII string pool.

.export _rom_get_object_name
.import popax, pushax, _name_copy
.importzp tmp1, tmp2, tmp3, tmp4, ptr1, ptr2

OBJ_NAME_MAX  = 31      ; string copy length (count, not an address)

; State:
;   tmp1 = room_id      tmp2 = obj_id lo    tmp3 = obj_id hi
;   tmp4 = obj_count    ptr1/ptr1+1 = data_offset (16-bit)

.segment "CODE"

_rom_get_object_name:
        sta     tmp1            ; room_id (rightmost arg, in A)
        jsr     popax           ; obj_id: A=lo, X=hi
        sta     tmp2
        stx     tmp3

        ; ---- name_copy(0, NAME_DATA_BUF, 128): header + room index ----
        lda     #0
        ldx     #0
        jsr     pushax          ; rom_offset = 0
        lda     #$40
        ldx     #$03
        jsr     pushax          ; dest = $0340
        lda     #128
        jsr     _name_copy

        ; ---- validate magic "NM64" = $4E $4D $36 $34 ----
        lda     $0340
        cmp     #$4E
        bne     @fail
        lda     $0341
        cmp     #$4D
        bne     @fail
        lda     $0342
        cmp     #$36
        bne     @fail
        lda     $0343
        cmp     #$34
        bne     @fail

        ; ---- search room index (entries stride 6 in ROM, from offset 8) ----
        ; The $0340 buffer only holds 128 B = header(8) + 20 entries, but the
        ; name bank can have MANY more rooms (27 with the object-model migration's
        ; per-item seeding — room 58's yellow-petal name sits at index 21).  So
        ; walk the room index in ROM in chunks of 21 entries (21*6 = 126 <= 128),
        ; re-copying each window into $0340 and scanning it, until room_count is
        ; exhausted.  The header is already validated; overwriting it is fine.
        ; State during the search:  tmp4 = rooms remaining ; ptr1 = ROM offset of
        ; the current chunk ; ptr2 = this chunk's entry count.  (obj_count/ptr1
        ; get their real meaning back at @roomfound.)
        lda     $0345           ; room_count (read BEFORE the chunk copies clobber $0340)
        beq     @fail
        sta     tmp4            ; rem = room_count
        lda     #8              ; ROM offset of the first room entry
        sta     ptr1
        lda     #0
        sta     ptr1+1
@chunk:
        lda     tmp4
        beq     @fail           ; all rooms scanned, not found
        cmp     #21
        bcc     @cn             ; rem < 21 -> whole remainder is the chunk
        lda     #21
@cn:    sta     ptr2            ; chunk_n = min(rem, 21)
        ; name_copy(ptr1, $0340, chunk_n*6): this window of the room index
        lda     ptr1
        ldx     ptr1+1
        jsr     pushax          ; rom_offset = current chunk
        lda     #$40
        ldx     #$03
        jsr     pushax          ; dest = $0340
        lda     ptr2            ; chunk_n
        asl     a               ; 2n  (n<=21 -> 2n<=42, no wrap)
        sta     ptr2+1          ; stash 2n (ptr2+1 is free during the search)
        asl     a               ; 4n
        clc
        adc     ptr2+1          ; 6n
        jsr     _name_copy
        ; scan this chunk (chunk_n entries, stride 6)
        ldx     #0
        ldy     ptr2            ; chunk_n -> down-counter
@roomloop:
        lda     $0340,x         ; this entry's room_id
        cmp     tmp1
        beq     @roomfound
        txa
        clc
        adc     #6
        tax
        dey
        bne     @roomloop
        ; chunk exhausted with no match -> advance to the next window
        lda     tmp4
        sec
        sbc     ptr2            ; rem -= chunk_n
        sta     tmp4
        lda     ptr2            ; ROM offset += chunk_n*6
        asl     a
        sta     ptr2+1
        asl     a
        clc
        adc     ptr2+1          ; 6n
        clc
        adc     ptr1
        sta     ptr1
        bcc     @chunk
        inc     ptr1+1
        jmp     @chunk

@fail:
        lda     #0
        tax
        rts

@roomfound:
        lda     $0341,x   ; obj_count
        sta     tmp4
        beq     @fail
        lda     $0342,x   ; data_offset lo
        sta     ptr1
        lda     $0343,x   ; data_offset hi
        sta     ptr1+1

        ; clamp obj_count to 32 (32*4 = 128 = buffer size)
        lda     tmp4
        cmp     #33
        bcc     @ccok
        lda     #32
        sta     tmp4
@ccok:

        ; ---- name_copy(data_offset, NAME_DATA_BUF, obj_count*4): obj index ----
        lda     ptr1
        ldx     ptr1+1
        jsr     pushax          ; rom_offset = data_offset
        lda     #$40
        ldx     #$03
        jsr     pushax          ; dest = $0340
        lda     tmp4
        asl     a
        asl     a               ; *4 (<=128, fits u8)
        jsr     _name_copy

        ; ---- search object index (entries at idx=0, stride 4) ----
        ldy     tmp4            ; obj_count -> down-counter
        ldx     #0              ; byte index
@objloop:
        lda     $0340,x
        cmp     tmp2
        bne     @objnext
        lda     $0341,x
        cmp     tmp3
        beq     @objfound
@objnext:
        txa
        clc
        adc     #4
        tax
        dey
        bne     @objloop
        beq     @fail           ; exhausted (Y==0)

@objfound:
        ; abs_off = data_offset + str_offset (str_offset = buf[idx+2,3])
        lda     $0342,x
        clc
        adc     ptr1
        pha                     ; abs_off lo
        lda     $0343,x
        adc     ptr1+1          ; abs_off hi
        tax
        pla                     ; abs_off lo -> A
        jsr     pushax          ; rom_offset = data_offset + str_offset
        lda     #$C0
        ldx     #$03
        jsr     pushax          ; dest = $03C0
        lda     #OBJ_NAME_MAX
        jsr     _name_copy
        lda     #0
        sta     $03DF   ; NUL-terminate
        lda     #$C0
        ldx     #$03
        rts
