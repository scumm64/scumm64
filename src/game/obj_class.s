; obj_class.s — Untouchable bitmask + C→ASM conversions + cross-room verb helpers

.export _obj_clear_all_untouchable
.export _obj_seed_untouchable
.import _obj_state

.include "game_limits.inc"      ; MAX_OBJECTS
.export _process_pending_setstate
.export _wait_raster
.export _pass_gate
.export _cursor_pulse_update
.export _switch_to_bitmap
.import _view_hold             ; game/game.c
.if GAME_TALL
.include "tall.inc"
.import tall_foot
.endif
.export _lookup_room_bank
.export _try_cross_room_verb
.export _asm_verb_dispatch_core
.export _set_sprite_pos
.export _actor_get_at
.export _actor_obj_lookup
.export _aol_obj_id, _aol_walk_x, _aol_walk_y, _aol_presence
.export _actor_obj_map_count, _actor_obj_map_data
.export _check_skip_input
.export _write_startobj_args

.import _obj_set_state_val
.import _obj_get_initial_room
.import _rom_vm_start_script
.import _current_room
.import _view_bgcolor
.import pushax, popax, popa, pusha

UNTOUCH_BASE = $CEC4
XROOM_SRC = $1D1D               ; cross-room msg source latch (relocated from
                                ; $0C1F 2026-07-06: old home was inside the
                                ; rom_copier view sweep $0B40-$1C3F, which
                                ; left a view byte there and lost dialogue text;
                                ; keep in sync with rom/romcall.h + room_msg.s)
VM_PENDING_SETSTATE = $02F0
VM_SETSTATE_OBJ_LO = $02F1
VM_SETSTATE_OBJ_HI = $02F2
VM_SETSTATE_VALUE = $02F3

.rodata
bit_masks: .byte $01,$02,$04,$08,$10,$20,$40,$80

.code

; The untouchable mask at $CEC4 is indexed by the object's INDEX in
; current_room_objects, NOT by obj_id low byte: several rooms have object
; pairs whose ids collide in the low byte (foyer 630/886, 631/887, ...) and
; >255 ids would fold onto unrelated ids.  Seeded from static class-24 data
; on every room entry (obj_seed_untouchable below), mutated synchronously by
; the OP_SETSTATE $FE/$FF sentinels (vm_fetch.s _vm_op_setstate -> Bank 18
; conv_untouch.s), read by obj_get_at.s.

; ---- obj_clear_all_untouchable() ----
_obj_clear_all_untouchable:
        lda #0
        sta XROOM_SRC           ; clear cross-room msg source (reuses A=0)
        ldx #0
@clu:   sta UNTOUCH_BASE,x
        inx
        cpx #32
        bne @clu
        rts

; ---- process_pending_setstate() ----
; The $FE/$FF untouchable sentinels never arrive here — the VM applies
; them synchronously (vm_fetch.s _vm_op_setstate → Bank 18 conv_untouch.s)
; AND clears this mailbox flag, because the sentinel op overwrites the
; shared staging bytes $02F1-$02F3: with the flag left armed by an earlier
; <$FE setState in the same run, this drain applied $FE/$FF as a LITERAL
; state (the deserted-bar sleeping-pirate scroll ghost / invisible-mug
; bug — see the @ss_untouch comment in vm_fetch.s).
_process_pending_setstate:
        lda VM_PENDING_SETSTATE
        beq @psd
        lda VM_SETSTATE_OBJ_LO
        ldx VM_SETSTATE_OBJ_HI
        jsr pushax
        lda VM_SETSTATE_VALUE
        ldx #0
        jsr _obj_set_state_val
        lda #0
        sta VM_PENDING_SETSTATE
@psd:   rts

; ---- wait_raster(u8 line) — __fastcall__ ----
_wait_raster:
@wrr:   cmp $D012
        bne @wrr
        rts

; ---- pass_gate() ----
; The main loop's frame gate.  It used to wait for raster 251 at the
; END of every pass and then for line 50 (line 306 on PAL, which reads as 50)
; at the top: every pass started in the vertical blank, at the cost of the
; time from wherever the pass ended to line 251 -- ~13k cycles, 8% of a
; walking pass, measured 2026-11-10.  Nothing at the start of a pass is
; raster-timed any more (fine scroll is always 0; sprites and the column
; shift run later, at whatever line the beam is on), so the only property
; worth keeping is "at least one frame per pass": SCRIPT_DELAY_STEP advances
; script delays by >= 1 tick per pass, so two passes in one frame would run
; the game's scripted timing fast.  Gate: a new 50 Hz CIA tick since the
; last pass began (TB, as frame_clock.s), and the beam in the border
; (line >= 251, or < 50), so a pass still starts off the visible screen.
_pass_gate:
@pgt:   lda $DC06               ; CIA1 TB lo: counts 50 Hz ticks (frame_clock)
        cmp pg_tick
        beq @pgt                ; same tick as the last pass: wait
@pgb:   lda $D011
        bmi @pgok               ; lines 256-311 (PAL bottom border/vblank)
        lda $D012
        cmp #251
        bcs @pgok               ; 251-255
        cmp #50
        bcs @pgb                ; 50-250: the visible screen, keep waiting
@pgok:  lda $DC06
        sta pg_tick
        rts
pg_tick: .byte 0

; ---- cursor_pulse_update() ----
PULSE_TIMER = $3F88
PULSE_PHASE = $3F89

_cursor_pulse_update:
.if GAME_XNPC
        lda VM_XN_ACTOR+1       ; sprite 0 draws an NPC (npc_extra.s)
        bne @cpd
.endif
        inc PULSE_TIMER
        lda PULSE_TIMER
        cmp #8
        bcc @cpd
        lda #0
        sta PULSE_TIMER
        inc PULSE_PHASE
        lda PULSE_PHASE
        and #$03                ; wrap 4→0 (saves 2 bytes vs cmp+branch+lda+sta)
        sta PULSE_PHASE
        tax
        lda @cpc,x
        sta $D027
@cpd:   rts
@cpc:   .byte 1,15,11,15

; ---- switch_to_bitmap() ----
_switch_to_bitmap:
        lda $DD00
        and #$FC
        ora #$03
        sta $DD00               ; VIC bank 0
        lda #$3B                ; bitmap mode, screen on...
        ldx _view_hold
        beq :+
        lda #$2B                ; ...unless held off (game_change_room.s C.6)
:       sta $D011
        lda #$18
        sta $D016               ; multicolor mode
        sta $D018               ; screen $0400, bitmap $2000 (also $18)
        lda _view_bgcolor
        sta $D021               ; background color
        rts

; ---- lookup_room_bank(u8 room_id) — __fastcall__ ----
; Room table is in Bank 25 ROML (name bank). Header byte 6 = table offset.
;
; CRITICAL: must live in LOWCODE ($4000-$9FFF). See cc65-gotchas.md Gotcha 17.
.segment "LOWCODE"

_lookup_room_bank:
        sta $3F80               ; save room_id for comparison
        php                     ; preserve caller's I flag (naked-CLI audit
        sei                     ;   rule: never CLI in a helper a
        lda $01                 ;   SEI'd caller can nest; $80BB pattern)
        pha                     ; save $01
        lda #$37
        sta $01                 ; LORAM=1 (required for ROML visibility)
        lda #25
        sta $DE00               ; Bank 25
        lda #$07
        sta $DE02               ; 16K mode (ROML+ROMH visible)
        ; Read 16-bit room table address from header bytes 6-7.
        ; build_name_bank.py pre-encodes header[7] = (offset_hi | $80) so
        ; the consumer can use $8007 directly without an `ora #$80` step.
        ; Pre-2026-05-23 this read only $8006 and assumed offset < 256;
        ; once the names section grew past one page the high byte at $8007
        ; became nonzero and the asm scanned garbage at $80<lo>.
        lda $8006
        sta $FB
        lda $8007
        sta $FC                 ; ($FB/$FC) = ROM table addr (pre-encoded)
        ldy #0
@lrs:   lda ($FB),y
        beq @lrn
        cmp $3F80
        beq @lrf
        ; Advance by 8
        clc
        lda $FB
        adc #8
        sta $FB
        bcc @lrs
        inc $FC
        bne @lrs
@lrf:
.if GAME_CART_ID
        iny                     ; → offset 1: view bank, left in $FD for
        lda ($FB),y             ;   saveload.s's cart check (0 = not a room:
        sta $FD                 ;   an orphan-script row filed under its
        iny                     ;   donor room's id, build_crt.py)
.else
        iny
        iny                     ; → offset 2: bundle_bank
.endif
        lda ($FB),y
        sta $3F81
        iny
        iny
        iny
        iny                     ; → offset 6: flags
        lda ($FB),y
        sta $3F82
        lda #$04
        sta $DE02               ; cart off
        pla
        sta $01                 ; restore $01
        plp                     ; restore caller's I flag (was cli)
        ldx #0
        lda #1
        rts
@lrn:   lda #$04
        sta $DE02               ; cart off
        pla
        sta $01                 ; restore $01
        plp                     ; restore caller's I flag (was cli)
ret_zero:                       ; shared "return 0" (used by lookup_room_bank and try_cross_room_verb)
        lda #0
        ldx #0
        rts

; ==========================================================================
; void obj_seed_untouchable(void)
;
; Rebuilds the runtime untouchable mask ($CEC4, one bit per
; current_room_objects INDEX) from the static class-24 data in
; class_table.bin (Bank 25 name bank, CL64 section).  Called by
; game_change_room after the bundle is loaded and BEFORE the room's
; entry script runs, so entry-script setClass(…,24) toggles land on top
; of the seeded state — mirroring ScummVM, where class 24 is loaded from
; 000.lfl and findObject skips kObjectClassUntouchable.  Previously the
; mask was only zeroed on room entry, so every initially-untouchable
; object (bar mugs, LeChuck in the alley, ~30 scenery objects per room)
; started clickable.
;
; ROM access mirrors eval_classofis (romcall_asm.s): CL64 offset read
; from Bank 25 ROMH tail ($BFFC/$BFFD), entry at cl64 + (obj_id-1)*4,
; class 24 = bit 23 = byte +2, mask $80.  The name bank is 16KB so all
; entries live in Bank 25 (no per-entry bank reselect needed; same
; reasoning as eval_classofis's all-25 bank table).
;
; DELIBERATELY NOT pool-remapped.  eval_classofis grew a CLASS_POOL_BASE
; remap so classOfIs can see the pool block of class_table.bin;
; this scan did NOT: ids past CLASS_ROWS_COMPACT (the pool ids) are skipped
; explicitly, so pool objects are never seeded untouchable, exactly as before.
; (Until 2026-10-21 the skip was implicit: their reads landed in the name
; bank's zero padding, which a build change turned into $FF and gap-pool space.)
; That is a deliberate hold, not an oversight: 462 objects carry class 24 in
; the DOBJ, and switching them on here would change what is clickable in most
; rooms in the game at once.  Doing it needs its own change and its own
; play-test pass.
;
; Must live in LOWCODE: maps ROML at $8000 while executing (Gotcha 17).
; The object list itself is in low RAM (bundle buffer $0C20+) so it stays
; visible with the cart mapped.
;
; Temps: $22/$23 list ptr, $24 id scratch, $FB/$FC ROM ptr (same pool as
; lookup_room_bank), $3F83 index, $3F84/$3F85 cl64 offset (eval_classofis
; call-local scratch — never live across calls).
; ==========================================================================
SEED_IDX   = $3F83
SEED_CL_LO = $3F84
SEED_CL_HI = $3F85

_obj_seed_untouchable:
        ; Clear the 32-byte mask
        lda #0
        ldx #31
@osu_clr:
        sta UNTOUCH_BASE,x
        dex
        bpl @osu_clr

        ; List ptr = current_room_objects ($CF18); NULL → done
        lda $CF18
        sta $22
        lda $CF19
        sta $23
        ora $22
        bne @osu_go
        rts
@osu_go:
        lda #0
        sta SEED_IDX

        php                     ; preserve caller's I flag (naked-CLI audit)
        sei
        lda $01
        pha
        lda #$37
        sta $01                 ; LORAM+HIRAM for ROM visibility

        lda #25
        sta $DE00               ; name bank
        lda #$07
        sta $DE02               ; 16K mode (need ROMH for $BFFC)
        lda $BFFC
        sta SEED_CL_LO
        lda $BFFD
        sta SEED_CL_HI
        ora SEED_CL_LO
        bne @osu_scan
        jmp @osu_restore        ; offset 0 → no class table embedded

@osu_scan:
        ; Read obj_id (16-bit); end marker = 0
        ldy #0
        lda ($22),y
        sta $24                 ; id lo
        iny
        lda ($22),y             ; id hi
        tax
        ora $24
.if GAME_SEED_POOL_UNTOUCH
        bne :+                  ; the pool branch below stretches the loop
        jmp @osu_restore
:
.else
        beq @osu_restore
.endif

        ; PERSISTENT class-24 override.  ScummVM keeps _classData[] as global
        ; state: putClass mutates it, savegames store it, and it is never
        ; re-derived.  SCUMM64 rebuilt this mask from the static class table on
        ; EVERY room entry, so a one-shot `setClass(obj, 24)` clear (the reveal
        ; that makes an object clickable) was undone the moment you left the
        ; room — the object went permanently unreachable.  Room 40's rope (obj
        ; 582, SCUMM64 184) is the case that blocked the dam puzzle: it ships with
        ; class 24 set, the drained-pond script clears it, and the clear did
        ; not survive the walk back.  See docs/known_limitations.md.
        ;
        ; The override rides in bit 5 of obj_state[id].state, which is already
        ; in the save vector — so it persists across room changes AND saves
        ; with no new RAM and no save-format change.  conv_untouch.s sets it on
        ; a $FF (clear) and clears it on a $FE (set); obj_set_state_val and
        ; conv_set_state.s preserve it (mask $60, not $40).
        cpx #0                  ; X = id hi; >= 256 is room-only, no state slot
        bne @osu_static
        lda $24                 ; id lo
        beq @osu_static         ; id 0
        cmp #MAX_OBJECTS
        bcs @osu_static
        asl a                   ; id*2; C = bit 8
        bcc @osu_ovr_lo
        tay
        lda _obj_state+$100,y
        jmp @osu_ovr_test
@osu_ovr_lo:
        tay
        lda _obj_state,y
@osu_ovr_test:
        and #$20
        bne @osu_next           ; revealed at runtime -> leave the bit clear
@osu_static:
.if GAME_SEED_POOL_UNTOUCH
        ; game.json limits.seed_pool_untouchable (Zak): a pool id seeds from
        ; its own pool row, CLASS_ROWS_COMPACT + (id - CLASS_POOL_BASE), as
        ; ScummVM's _classData starts from the DOBJ for every object.  Zak's
        ; owner mode keeps most objects as pool ids, so without this every
        ; object the original starts untouchable is clickable (room 1's rope
        ; 110: "Down we go!" through the closed floor).  MI1/MI2/Loom keep
        ; the hold below (their flag is 0, so these bytes are not assembled).
        lda $24
        sec
        sbc #<CLASS_POOL_BASE
        tay                     ; Y = lo(id - CLASS_POOL_BASE)
        txa
        sbc #>CLASS_POOL_BASE
        bne @osu_notpool        ; below the pool, or 256+ past its base
        tya
        clc
        adc #<(CLASS_ROWS_COMPACT + 1)
        sta $24                 ; id' = pool row + 1 (the row read is id'-1)
        lda #>(CLASS_ROWS_COMPACT + 1)
        adc #0
        tax
        jmp @osu_row
@osu_notpool:
.endif
        ; Ids past the compact block (the pool ids) have no row this scan
        ; reads: skip them, i.e. never seed them untouchable.  That used to
        ; happen by accident -- their (id-1)*4 landed in the name bank's zero
        ; padding -- until the 2026-10-21 build padded with $FF and handed the padding to
        ; the gap pool: every pool object then came up untouchable (Loom's
        ; room-2 village, 40153, ignored its click).  X = id hi, $24 = id lo.
        cpx #>CLASS_ROWS_COMPACT
        bcc @osu_row            ; hi below: id < 768 < CLASS_ROWS_COMPACT
        bne @osu_next           ; hi above: past the block
        lda $24
        cmp #<(CLASS_ROWS_COMPACT + 1)
        bcs @osu_next           ; id > CLASS_ROWS_COMPACT
@osu_row:

        ; ROM addr = cl64 + (obj_id - 1) * 4
        sec
        lda $24
        sbc #1
        sta $24                 ; lo(id-1)
        txa
        sbc #0                  ; A = hi(id-1)
        asl $24
        rol a
        asl $24
        rol a                   ; A:$24 = (id-1)*4
        tax
        clc
        lda $24
        adc SEED_CL_LO
        sta $FB
        txa
        adc SEED_CL_HI
        and #$3F
        ora #$80
        sta $FC                 ; ROM ptr hi (Bank 25 ROML/ROMH window)

        ; Class byte +2 carries bit 23 (SCUMM class 24) in bit 7
        ldy #2
        lda ($FB),y
        and #$80
        beq @osu_next

        ; Set bit SEED_IDX in the mask
        lda SEED_IDX
        lsr
        lsr
        lsr
        tax
        lda SEED_IDX
        and #$07
        tay
        lda UNTOUCH_BASE,x
        ora seed_bits,y
        sta UNTOUCH_BASE,x

@osu_next:
        inc SEED_IDX
        ; list ptr += 11 (RoomObject record size)
        clc
        lda $22
        adc #11
        sta $22
        bcc :+
        inc $23
:       jmp @osu_scan

@osu_restore:
        lda #$04
        sta $DE02               ; cart off
        pla
        sta $01
        plp                     ; restore caller's I flag (was cli)
        rts

; bit_masks lives in RODATA, which can sit above $8000 — shadowed while the
; cart is mapped.  Keep a private copy here in LOWCODE (always below $8000).
seed_bits: .byte $01,$02,$04,$08,$10,$20,$40,$80

; ---- end of LOWCODE block ----
.segment "CODE"

; ---- try_cross_room_verb(u16 obj_id) — __fastcall__ ----
_try_cross_room_verb:
        sta $CF68
        stx $CF69
        jsr _obj_get_initial_room   ; __fastcall__: obj_id already in A:X
        cmp #0                  ; helper ends `ldx #0` (cc65 u8 ABI) → Z reflects
        beq @tcn                ; X, not A; test A explicitly (the obj-model migration regressed
                                ; this — svc_getverb got the cmp, this path missed
                                ; it, silently killing cross-room startObject START
                                ; = "use <inv item> with <scene obj>", e.g. shovel+X)
        cmp _current_room
        beq @tcn
        sta XROOM_SRC           ; set cross-room msg source for get_room_message
        jsr _lookup_room_bank
        beq @tcn_clr
        ; Call VM ROM function 7
        lda #7
        sta $CF07
        lda #17
        sta $FB
        jsr $0200
        lda $CF08
        ; Not-found must CLEAR XROOM_SRC before returning — no cross-room
        ; script is running, so nobody else will. Leaving it latched
        ; poisoned every later get_room_message (empty names/messages,
        ; dead two-object sentences). Masked before 2026-07-06 by the
        ; rom_copier wipe of the old $0C1F latch; persistent since the
        ; $1D1D relocation. SC_023's per-hover startObject(obj,90) probe
        ; hits this path on every inventory hover outside the item's
        ; home room. (@tcn_clr clears the latch and returns 0.)
        beq @tcn_clr            ; handler not found in home room either
        ; Found + slot started.  Mirror the in-room dispatch's VM verb
        ; context setup (see asm_verb_dispatch_core @MATCH FOUND): set
        ; VAR_ME (= Var[22] = $CC4C) to this object so the cross-room
        ; object script can read it.  The in-room path does this; without
        ; it, a cross-room verb handler that uses VAR_ME (e.g. the shovel's
        ; "use X with me" swap idiom in room 30) reads a stale object id —
        ; "use shovel with X" then mis-swapped and printed msg 17 instead
        ; of digging.
        lda $CF68
        sta $CC4C               ; VM_VERB_OBJ_LO  (Var[22] = VAR_ME)
        lda $CF69
        sta $CC4D               ; VM_VERB_OBJ_HI
        lda $CF6B
        sta $CC4E               ; VM_VERB_TGT_LO  (Var[23])
        lda $CF6C
        sta $CC4F               ; VM_VERB_TGT_HI
        lda #1
@tcv_nf:
        ldx #0
        rts
@tcn_clr:
        lda #0
        sta XROOM_SRC           ; clear msg source override
@tcn:   jmp ret_zero

; ==========================================================================
; u8 __fastcall__ asm_verb_dispatch_core(u16 obj_id)
;
; Scans current room's bundle obj_scripts table for (obj_id, verb).
; If found: starts VM script, saves script_offset at $CF54/$CF55, returns 1.
; If not found: tries cross-room verb dispatch (for inventory items).
; Returns 0 if no handler found.
;
; Input: A:X = obj_id (via __fastcall__)
;        $CF6D = verb, $CF6B/$CF6C = target_id (set by C caller)
; Output: A = 1 (handled) or 0 (not found). $CF54/$CF55 = script_offset if found.
; ==========================================================================
BUNDLE_RAM   = $0C20
VM_VERB_OBJ_LO = $CC4C
VM_VERB_OBJ_HI = $CC4D
VM_VERB_TGT_LO = $CC4E
VM_VERB_TGT_HI = $CC4F
SCRIPT_BASE_LO = $CF72
SCRIPT_BASE_HI = $CF73
ROOM_SB_LO     = $CF70
ROOM_SB_HI     = $CF71

_asm_verb_dispatch_core:
        ; Save obj_id
        sta $CF68               ; obj_lo
        stx $CF69               ; obj_hi

        ; 0xFF default-verb fallback bookkeeping. If the exact verb isn't
        ; found, re-scan once for the object's 0xFF (default/catch-all) handler
        ; — SCUMM dispatches the default when no specific verb script exists
        ; (room-48 cable USE: only verb-90 + 0xFF). $3F81 = "fallback attempted",
        ; $3F82 = saved requested verb (restored before cross-room dispatch).
        lda #0
        sta $3F81
        lda $CF6D
        sta $3F82

        ; Check bundle version >= 3
        lda BUNDLE_RAM + 4
        cmp #3
        bcs @ver_ok
        jmp @try_xroom
@ver_ok:
        ; Read obj_scripts_count (header byte 30)
        lda BUNDLE_RAM + 30
        bne @has_scripts
        jmp @try_xroom
@has_scripts:
        sta $3F80               ; count

        ; Read obj_scripts_offset (header bytes 31-32)
        ; Compute entry pointer = BUNDLE_RAM + offset
        clc
        lda BUNDLE_RAM + 31
        adc #<BUNDLE_RAM
        sta $22                 ; entry ptr lo
        lda BUNDLE_RAM + 32
        adc #>BUNDLE_RAM
        sta $23                 ; entry ptr hi

        ; Scan entries: each 5 bytes (obj_lo, obj_hi, verb, off_lo, off_hi)
@scan:  ldy #0
        lda ($22),y             ; entry obj_lo
        cmp $CF68
        bne @next
        iny
        lda ($22),y             ; entry obj_hi
        cmp $CF69
        bne @next
        iny
        lda ($22),y             ; entry verb
        cmp $CF6D
        bne @next

        ; === MATCH FOUND ===
        ; Read script_offset
        iny
        lda ($22),y             ; off_lo
        sta $CF54               ; save for PICKUP check
        iny
        lda ($22),y             ; off_hi
        sta $CF55

        ; An IN-ROOM verb script's messages resolve against the CURRENT
        ; room — clear any stale cross-room latch.  A cross-room handler
        ; that armed it and then printed has already consumed it (room_msg
        ; consume-once); one that armed it and only BOUNCED (doSentence,
        ; e.g. the mug OC's use-with re-dispatch) left it poisoned, and the
        ; next get_room_message — the corroding-mug setObjectName drain —
        ; fetched from the WRONG room ("mug o' grog" came back as room 28's
        ; "Have you found the treasure yet?").  Twin of @tcn_clr above.
        lda #0
        sta XROOM_SRC

        ; Set VM verb context globals
        lda $CF68
        sta VM_VERB_OBJ_LO
        lda $CF69
        sta VM_VERB_OBJ_HI
        lda $CF6B
        sta VM_VERB_TGT_LO
        lda $CF6C
        sta VM_VERB_TGT_HI

        ; Set vm_script_base = room_scripts_base
        lda ROOM_SB_LO
        sta SCRIPT_BASE_LO
        lda ROOM_SB_HI
        sta SCRIPT_BASE_HI

        ; Call rom_vm_start_script(0, script_offset)
        ; cc65 fastcall: slot is a u8 — push ONE byte (pusha), offset in A/X.
        ; BUG FIXED: this used `pushax` (2 bytes) for the 1-byte
        ; slot; the wrapper pops 1 → leaked 1 cc65-stack byte per in-room
        ; verb dispatch (part of the slow sp leak that froze long sessions).
        lda #0
        jsr pusha               ; push slot=0 (1 byte)
        lda $CF54               ; script_offset lo
        ldx $CF55               ; script_offset hi
        jsr _rom_vm_start_script


        lda #1
        ldx #0
        rts

@next:  ; Advance entry pointer by 5
        clc
        lda $22
        adc #5
        sta $22
        bcc :+
        inc $23
:       dec $3F80               ; count--
        bne @scan

@try_xroom:
        ; Exact verb not found in current room. Re-scan ONCE for the object's
        ; 0xFF default handler before giving up to cross-room dispatch.
        lda $3F81
        bne @xroom_real
        lda #1
        sta $3F81               ; mark fallback attempted (prevents re-loop)
        lda #$FF
        sta $CF6D               ; scan key = default verb
        jmp @ver_ok             ; re-read count + pointer, re-scan
@xroom_real:
        lda $3F82
        sta $CF6D               ; restore requested verb for cross-room dispatch
        ; No match in current room — try cross-room dispatch
        lda $CF68
        ldx $CF69
        jsr _try_cross_room_verb
        ; A = 1 if handled, 0 if not
        ldx #0
        rts

; ==========================================================================
; void set_sprite_pos(u8 sprite, int x, int y)
; Non-fastcall: y in A/X, x via popax, sprite via popa
; Sets VIC sprite position registers + X MSB bit
; ==========================================================================

VIC_SPR_X    = $D000
VIC_SPR_Y    = $D001
VIC_SPR_XMSB = $D010

_set_sprite_pos:
        ; php/sei: $D010 is ONE byte of X-MSBs shared by every sprite, and
        ; this routine read-modify-writes it.  Since Phase 2, cursor_tick
        ; (move_clamp_cursor.s) does the same for sprite 0 from the raster
        ; IRQ, so an interrupt landing between the read and the write here
        ; would be undone — the actor or the cursor would jump 256 px.
        php
        sei
        sta $22                 ; y_lo (sprite Y is 8-bit)
        jsr popax               ; x → A=lo, X=hi
        sta $23                 ; x_lo
        stx $24                 ; x_hi
        jsr popa                ; sprite → A
        asl                     ; sprite * 2
        tay                     ; Y = VIC register offset
        lda $23                 ; x_lo
        sta VIC_SPR_X,y
        lda $22                 ; y_lo
        sta VIC_SPR_Y,y
        ; Compute bit mask for MSB register
        tya
        lsr                     ; recover sprite number
        tax
        lda bit_masks,x
        ldx $24                 ; x_hi
        beq @ssp_clr
        ; x > 255: set MSB bit
        ora VIC_SPR_XMSB
        bne @ssp_wr             ; always taken
@ssp_clr:
        ; x <= 255: clear MSB bit
        eor #$FF
        and VIC_SPR_XMSB
@ssp_wr:
        sta VIC_SPR_XMSB
        plp                     ; restore the caller's I flag (see the SEI)
        rts

; ==========================================================================
; u8 actor_get_at(int gx, int gy)
; Non-fastcall: gy in A/X, gx via popax
; Returns 0 if no actor hit, or (actor_id + 100) if cursor is within
; the NPC sprite hitbox (12 game px wide, 40 px tall above feet).
; Actor clicks take priority over object clicks (checked first).
; ==========================================================================

NPC_SLOT0_ACTOR = $02D8
NPC_SLOT1_ACTOR = $02D9
.import _npc_dy
.import _anim_state, apos_pos
AGA_PLANTED = _anim_state + 1 + 7*8     ; game.c anim_planted[16] (sprite_rom.s)

_actor_get_at:
        sta $22                 ; gy_lo
        stx $23                 ; gy_hi
        jsr popax               ; gx → A=lo, X=hi
        sta $24                 ; gx_lo
        stx $25                 ; gx_hi
        lda $23                 ; check gy_hi
        bne @aga_miss           ; Y > 255 → no actor

        ; === Check NPC slot 0 ===
        lda NPC_SLOT0_ACTOR
        beq @aga_s1
        pha                     ; save actor_id
        ldx #0                  ; NPC data offset
        jsr @aga_hitbox
        pla
        bcc @aga_hit            ; carry clear = hit

@aga_s1:
        ; === Check NPC slot 1 ===
        lda NPC_SLOT1_ACTOR
        beq @aga_miss
        pha
        ldx #4
        jsr @aga_hitbox
        pla
        bcs @aga_miss

@aga_hit:
        ; A = actor_id, return actor_id + 100
        clc
        adc #100
        ldx #0                  ; cc65 u8 return: X must be 0
        rts

@aga_miss:
        ; No sprite slot hit: an actor shown as a planted bitmap gave its slot
        ; up (rule 2), so test those at their remembered position (ScummVM
        ; hit-tests every actor in the room).  A planted figure is wider than
        ; a sprite: 20 game px about x, 48 px above the feet.  MI1 cart 3:
        ; "use root beer on LeChuck" while he stands planted.
        lda _anim_state             ; the flags describe this room only once
        cmp _current_room           ;   the player has tagged it
        bne @aga_none
        ldx #15
@pl:    lda AGA_PLANTED,x
        beq @pn
        jsr apos_pos                ; X kept; C clear: $0235/6 = x, $0237 = y
        bcs @pn
        sec
        lda $0237
        sbc $22                     ; feet - gy in [0..48]
        bcc @pn
        cmp #49
        bcs @pn
        lda $0235                   ; left = x - 10
        sec
        sbc #10
        sta $0235
        bcs :+
        dec $0236
:       sec
        lda $24
        sbc $0235
        tay
        lda $25
        sbc $0236
        bne @pn                     ; gx < left, or far right
        cpy #20
        bcs @pn
        txa
        jmp @aga_hit
@pn:    dex
        cpx #2
        bcs @pl
@aga_none:
        jmp ret_zero

; --- Hitbox check subroutine ---
; Input: X = NPC data offset (0 or 4), $22=gy_lo, $24=gx_lo, $25=gx_hi
; Output: carry clear = hit, carry set = miss
; NPC data at $0C00+X: x_lo, x_hi, y_lo, y_hi
@aga_hitbox:
        ; Y range: (draw_y - gy) in [0..40].  draw_y = npc_y - elevation
        ; (game/npc_dy.s, same stride-4 layout as $0C00): ScummVM hit-tests
        ; the DRAWN figure, so an elevated actor is clicked where it is seen.
        ; Both callers run with $01=$35 (click router; svc via MAINCALL), which
        ; that HIRAM buffer needs.
        lda _npc_dy+1,x         ; draw_y_hi
        bne @hb_miss            ; nonzero → NPC off-screen
        sec
        lda _npc_dy,x           ; draw_y_lo
        sbc $22                 ; - gy_lo
        bcc @hb_miss            ; npc_y < gy (below feet)
.if GAME_TALL
        cpx #4                  ; the slot's shape (tall.inc): slot 0 = X 0
        ldy NPC0_SHAPE
        bcc :+
        ldy NPC1_SHAPE
:       cmp tall_foot,y
.else
        cmp #41
.endif
        bcs @hb_miss            ; diff > 40 (above head)
        ; X range: (gx - npc_x) in [0..11]
        sec
        lda $24                 ; gx_lo
        sbc $0C00,x             ; - npc_x_lo
        tay                     ; diff_lo
        lda $25                 ; gx_hi
        sbc $0C01,x             ; - npc_x_hi
        bcc @hb_miss            ; gx < npc_x
        bne @hb_miss            ; diff_hi != 0
        cpy #12                 ; carry clear = hit, carry set = miss
        rts
@hb_miss:
        sec
        rts

; ==========================================================================
; void __fastcall__ actor_obj_lookup(u8 actor_id)
; Scan actor_obj_map_data for matching actor_id.
; Sets aol_obj_id, aol_walk_x, aol_walk_y, aol_presence.  aol_obj_id=0 and
; aol_presence=0 if not found.
; Table format: [actor_id(u8), obj_id(u16LE), walk_x(u16LE), walk_y(u8)] x N
; actor_id bit 7 = PRESENCE flag (presence-gated bitmap actor — the mapped
; synthetic objimg is revealed/hidden by drain_putact.s on putActorInRoom;
; see drain_putact.s).  Bit 6 = HIDDEN ("hidden": true):
; the actor never takes an NPC sprite slot in this room, so it draws nothing
; (drain_putact.s).  The id compare masks both off; the raw byte lands in
; aol_presence so callers test bit 7 with BMI and bit 6 with BVS after BIT.
; ==========================================================================

_actor_obj_lookup:
        ; A = actor_id (fastcall)
        sta $22                 ; save actor_id
        lda #0
        sta _aol_obj_id
        sta _aol_obj_id+1
        sta _aol_presence
        ldx _actor_obj_map_count
        beq @aol_done
        ldy #0                  ; index into actor_obj_map_data
@aol_loop:
        lda _actor_obj_map_data,y
        and #$3F                ; bits 7/6 = presence/hidden, not the id
        cmp $22
        bne @aol_next
        ; Match — latch the raw actor byte (presence bit), copy 5 result bytes
        lda _actor_obj_map_data,y
        sta _aol_presence
        iny
        lda _actor_obj_map_data,y
        sta _aol_obj_id
        iny
        lda _actor_obj_map_data,y
        sta _aol_obj_id+1
        iny
        lda _actor_obj_map_data,y
        sta _aol_walk_x
        iny
        lda _actor_obj_map_data,y
        sta _aol_walk_x+1
        iny
        lda _actor_obj_map_data,y
        sta _aol_walk_y
        rts
@aol_next:
        tya
        clc
        adc #6
        tay
        dex
        bne @aol_loop
@aol_done:
        rts

; Actor→object lookup results and table data (BSS)
.bss
_aol_obj_id:    .res 2
_aol_walk_x:    .res 2
_aol_walk_y:    .res 1
_aol_presence:  .res 1  ; raw actor byte of the matched entry (bit 7 = presence)
_actor_obj_map_count: .res 1
_actor_obj_map_data:  .res 24  ; MAX_ACTOR_OBJ_MAP(4) * 6 bytes — keep in sync
                                ; with game_change_room.s MAX_ACTOR_OBJ_MAP and
                                ; build_room.py's actor_obj entry cap (which
                                ; fails the build if a room ships more).
                                ; Shrunk 24->18 2026-07-02 to fund the
                                ; ext_state 33rd slot (largest shipped table is
                                ; 3 entries; the loader SKIPS oversized tables,
                                ; and the old 24-B buffer paired with a MAX of
                                ; 5 was itself a 6-byte overrun waiting).
                                ; Grown back 18->24 2026-11-13: MI1 room 85
                                ; ships 4 (three map pirates + the hidden
                                ; SC_131 flight marker, actor 12).

.code

; ==========================================================================
; u8 check_skip_input(void)
; Edge-detects fire button (joystick 2) and '.' key.
; Returns 1 on rising edge, 0 otherwise.
; State vars at $09C9 (skip_fire_prev), $09CA (skip_dot_prev)
; ==========================================================================

SKIP_FIRE_PREV = $09C9
SKIP_DOT_PREV  = $09CA
CIA1_PRA_ADDR  = $DC00
CIA1_PRB_ADDR  = $DC01

_check_skip_input:
        ldx #0                  ; result = 0

        ; --- Fire button (CIA1_PRA bit 4, active low) ---
        lda CIA1_PRA_ADDR
        and #$10
        eor #$10                ; invert: nonzero if pressed
        beq @csi_fnop           ; not pressed → store 0
        ldy SKIP_FIRE_PREV
        bne @csi_fnop           ; was already pressed → no edge
        ldx #1                  ; rising edge → result = 1
@csi_fnop:
        sta SKIP_FIRE_PREV      ; store current state (0 or $10)

        ; --- '.' key (column 4, row 5 in keyboard matrix) ---
        ldy CIA1_PRA_ADDR       ; save PRA
        lda #$EF                ; select column 4 (bit 4 low)
        sta CIA1_PRA_ADDR
        lda CIA1_PRB_ADDR       ; read row
        sty CIA1_PRA_ADDR       ; restore PRA immediately
        and #$20                ; row 5 (bit 5)
        eor #$20                ; invert: nonzero if pressed
        beq @csi_dnop
        ldy SKIP_DOT_PREV
        bne @csi_dnop
        ldx #1
@csi_dnop:
        sta SKIP_DOT_PREV

        txa                     ; result → A
        ldx #0                  ; cc65 u8 return: X = 0
        rts

; ==========================================================================
; void write_startobj_args(void)
;
; Copies startObject args from comm area ($CFC0-$CFC5) to the newly
; allocated slot's local variables.  Called after asm_verb_dispatch_core
; when VM_STARTOBJ_ARG_COUNT > 0.
;
; LAST_INIT_SLOT ($CFDC) identifies which slot was allocated.
; Local storage: 4 locals × 2 bytes per slot, base from verb_dispatch.s's
; vd_local_base tables (HITAIL RODATA: readable here, MAINCALL runs at
; $01=$35; this file kept its own CODE copy until 2026-10-19).
; ==========================================================================

STARTOBJ_ARG_COUNT = $CFC0
STARTOBJ_ARG_BASE  = $CFC1
LAST_INIT_SLOT_A   = $CFDC
ZP_PTR_LO_A        = $22
ZP_PTR_HI_A        = $23

.import vd_local_base_lo, vd_local_base_hi
_write_startobj_args:
        ldx LAST_INIT_SLOT_A
        lda vd_local_base_lo,x
        sta ZP_PTR_LO_A
        lda vd_local_base_hi,x
        sta ZP_PTR_HI_A
        ; Copy arg[0] to Local[0] (offset 0,1)
        ldy #0
        lda STARTOBJ_ARG_BASE       ; arg[0] lo
        sta (ZP_PTR_LO_A),y
        iny
        lda STARTOBJ_ARG_BASE+1     ; arg[0] hi
        sta (ZP_PTR_LO_A),y
        ; Check for arg[1]
        lda STARTOBJ_ARG_COUNT
        cmp #2
        bcc @wsa_done
        ; Copy arg[1] to Local[1] (offset 2,3)
        iny
        lda STARTOBJ_ARG_BASE+2     ; arg[1] lo
        sta (ZP_PTR_LO_A),y
        iny
        lda STARTOBJ_ARG_BASE+3     ; arg[1] hi
        sta (ZP_PTR_LO_A),y
@wsa_done:
        rts

; ==========================================================================
; svc_startobj — MAINCALL service: start an object's verb script NOW
;
; ScummVM's startObject (runObjectScript) runs the object script nested,
; before the caller's next opcode.  OP_STARTOBJ[_V] (vm_rom.c) stages
; obj/verb/args in the $CFAB-$CFAD / $CFC0-$CFC5 mailbox, MAINCALLs here,
; and on a start runs the new slot nested (vm_startobj_sync,
; vm_slot_helpers.s).
;
; Out: VM_STARTOBJ_DONE = 1 if a slot was started (LAST_INIT_SLOT names it),
;      0 if the object has no handler for the verb (silent, as SCUMM).
; Clobbers SCRIPT_BASE (the dispatch sets it to the room script base); the
; Bank-17 caller saves and restores it around the MAINCALL.
; ==========================================================================
VM_STARTOBJ_DONE = $CFAA        ; romcall.h (was the queued-start flag)
STARTOBJ_OBJ_LO = $CFAB
STARTOBJ_OBJ_HI = $CFAC
STARTOBJ_VERB   = $CFAD
SCRIPT_ID_TABLE   = $1688
SID_INV_OBJECT  = $FF           ; romcall.h VM_SID_INV_OBJECT
.import _obj_is_in_inventory
.export svc_startobj

svc_startobj:
        ; The dispatch's verb/target scratch $CF6B-$CF6D is VM_MSG_TYPE and
        ; ROOM_ENTRY_SCRIPT lo/hi (romcall.h), and this runs INSIDE the VM
        ; tick: a line posted earlier in the tick (type 2, actor speech) lost
        ; its type to SC_023's per-hover startObject(obj,90) and was drawn as
        ; a plain white message at the default row -- room 71's cyan snore
        ; came out white where the ego's lines go, and ego lines jumped rows.
        ; Saved and restored around the dispatch like $CF68/69.
        ldx #2
@so_save:
        lda $CF6B,x
        pha
        dex
        bpl @so_save
        lda STARTOBJ_VERB
        sta $CF6D
        lda #0
        sta VM_STARTOBJ_DONE
        sta $CF6B               ; no target on this path
        sta $CF6C
        ; asm_verb_dispatch_core (and try_cross_room_verb under it) keep the
        ; object id in $CF68/$CF69 -- which are VM_WALK_Y, the walk mailbox's
        ; Y (romcall.h).  The old main-loop drain ran after the walk drain, so
        ; nothing was queued there; this service runs INSIDE the VM tick and
        ; the room change's script passes, where a walkActor queued this tick
        ; or loadRoomWithEgo's staged walk-to (OP_SET_EGO_WALKTO, read back by
        ; handle_room_change after game_change_room) is still waiting.  MI1's
        ; SC_023 does startObject(hover,90) on every hover change, room
        ; changes included, so the walk's Y became the object id (0 on
        ; arrival: the boot walk down the cliff path and every arrival walk
        ; were skipped).  The dispatch only needs the bytes while it runs.
        lda $CF68
        pha
        lda $CF69
        pha
        lda STARTOBJ_OBJ_LO
        ldx STARTOBJ_OBJ_HI
        jsr _asm_verb_dispatch_core
        tay                     ; keep the result across the restores
        pla
        sta $CF69
        pla
        sta $CF68
        ldx #0
@so_rest:
        pla
        sta $CF6B,x
        inx
        cpx #3
        bne @so_rest
        ldx #0                  ; X=0 on return, and BEFORE the test: ldx
        tya                     ;   sets Z too, which made the beq always
        beq @so_rts             ;   taken (no STARTOBJ_DONE, no args)
        inc VM_STARTOBJ_DONE
        ; ScummVM's per-slot `where`, minimally: an object script whose
        ; object is in the ego's INVENTORY survives a room change
        ; (killScriptsAndResources keeps WIO_INVENTORY); a room object's
        ; does not.  Object scripts otherwise carry script_id 0, which
        ; vm_kill_room_slots reads as "kill" (the recipe close-up lost its
        ; own beginOverride to its own loadRoom(84)).  Stamped after the
        ; allocation so vm_find_and_init_slot never sees the sentinel.  The
        ; hi-byte test filters POOL ids, whose low byte can alias a compact
        ; id (40000+100 & $FF = 164).
        lda STARTOBJ_OBJ_HI
        bne @so_args
        lda STARTOBJ_OBJ_LO
        jsr _obj_is_in_inventory
        cmp #0
        beq @so_args
        ldx LAST_INIT_SLOT_A
        lda #SID_INV_OBJECT
        sta SCRIPT_ID_TABLE,x
@so_args:
        lda STARTOBJ_ARG_COUNT
        beq @so_rts
        jmp _write_startobj_args
@so_rts:
        rts

; MAINCALL vector 7 is shared, by Y: Y = 1 starts an object script, Y = 4
; starts the walkActor queued in the VM walk mailbox (npc_walk.s
; drain_pending_walk; OP_WALK finds it holding another actor's walk), and on
; image-verb games Y = 0 binds/draws a verb image (OP_VERB_OPS) and on
; label-font games Y = 2 / 3 render OP_PRINT_GLYPH / OP_DRAW_BOX
; (game/ui_verbimg.s).  Y = 5 is the object name for a message template
; (svc_objname below) -- tested FIRST: on label-font games every Y above 1
; would otherwise fall through to svc_box.
.import _drain_pending_walk
.import _obj_get_name
.export svc_mc7
.if GAME_EGO_DYNAMIC
.import svc_ego_bind            ; game/ego_bind.s
.endif
svc_mc7:
.if GAME_EGO_DYNAMIC
        cpy #7                  ; OP_FOLLOWCAM / loadRoomWithEgo: the hand-over
        bne :+
        jmp svc_ego_bind
:
.endif
        cpy #5
        beq svc_objname
        cpy #6
        beq svc_roommsg
        cpy #4
        bne :+
        jmp _drain_pending_walk
:
.if GAME_HAS_IMAGE_VERBS
.import svc_verbimg
        cpy #1
        beq svc_startobj
        bcs :+
        jmp svc_verbimg
:
.if GAME_HAS_LABEL_FONT
.import svc_glyph, svc_box
        cpy #2
        bne :+
        jmp svc_glyph
:       jmp svc_box
.else
        rts
.endif
.else
        jmp svc_startobj
.endif

; Y = 5: the name of object $03C0/$03C1 (staged by Bank 17's
; _vm_op_loadstr_lit for a $03 template escape)
; as obj_get_name gives it -- override, ROM name bank or room bundle, with its
; own $01 escapes expanded -- left NUL-terminated at $03C0 (OBJ_NAME_BUFFER,
; 31 chars + NUL) whatever buffer it came back in; "" for no name.  The shared
; name buffer is free during a VM opcode (its MAIN users format after the
; tick), as OP_PRINT_GLYPH's staging relies on too.
OBJ_NAME_BUFFER = $03C0
; Y = 6: room message $03C0 (OP_LOADSTR_MSG; MSGID_HI_FETCH already carries
; an OP_MSGHI prefix) left NUL-terminated in MSG_BUFFER, wherever
; get_room_message found it; "" when it found none.
.import _get_room_message
MSG_BUFFER = $CE20              ; romcall.h MSG_BUFFER (164 B)
svc_roommsg:
        lda OBJ_NAME_BUFFER
        jsr _get_room_message   ; A/X = text or NULL
        sta $F7
        stx $F8
        ora $F8
        bne :+
        sta MSG_BUFFER              ; NULL: ""
        rts
:       lda $F7
        cmp #<MSG_BUFFER
        bne @cp
        lda $F8
        cmp #>MSG_BUFFER
        beq @ok
@cp:    ldy #0
@l:     lda ($F7),y
        sta MSG_BUFFER,y
        beq @ok
        iny
        cpy #163
        bne @l
        lda #0
        sta MSG_BUFFER,y
@ok:    rts

svc_objname:
        lda OBJ_NAME_BUFFER
        ldx OBJ_NAME_BUFFER+1
        bne :+
        cmp #0
        bne :+
        tay                     ; object 0 (empty var): ""
        beq @term
:       jsr _obj_get_name       ; A/X = name or NULL
        sta $F7
        stx $F8
        ora $F8
        bne :+
        tay                     ; NULL: Y = 0, terminate at the start
        beq @term
:       lda $F7
        cmp #<OBJ_NAME_BUFFER
        bne @copy
        lda $F8
        cmp #>OBJ_NAME_BUFFER
        beq @done               ; already there
@copy:  ldy #0
@loop:  lda ($F7),y
        sta OBJ_NAME_BUFFER,y
        beq @done
        iny
        cpy #31
        bne @loop
        lda #0                  ; capped at 31: terminate
@term:  sta OBJ_NAME_BUFFER,y       ; A = 0 here on both paths
@done:  rts

