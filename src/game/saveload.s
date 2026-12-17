; SCUMM64 save/load core — serialize/deserialize the save vector to disk
; ============================================================
; ASM port of the VICE-verified C implementation
; (game/saveload.c — deleted; this file is the only implementation).
; Ported because the cc65 build cost 1,420 B of MAIN;
; regression harness: tools/emulator/test_saveload_e2e.py.
;
; Serializes the persistent-state vector (docs/plan_save_load_and_cart_
; handoff.md, "On-disk savegame format" v2) to one sequential file per
; slot, MI64.SAV<n> on IEC device 8.
;
; The region table below MUST stay in lockstep with SAVE_VECTOR in
; tools/checks/check_mem_collisions.py (which build-fails if the engine-side
; regions move) and REGIONS in tools/emulator/progress_snapshot.py (whose
; export/import subcommands read and write this exact file format).
;
; Load is TWO-PASS: pass 1 streams the whole file validating header +
; checksum without writing anything; only a fully-valid file is re-read
; in pass 2 straight into the live regions (no gather buffer).  A
; bad/missing/truncated file therefore never corrupts the running game.
; After pass 2 the scene rebuild is handed to the engine the same way
; tools/emulator/progress_snapshot.py cmd_restore does it: spawn coords + the
; pending-room mailbox.
;
; IEC access uses ONLY the KERNAL's NON-vectored primitives
; (LISTEN/SECOND/CIOUT/UNLSN, TALK/TKSA/ACPTR/UNTLK).  The high-level
; file API (OPEN/CHKIN/CHROUT/..., $FFC0-$FFD2) jumps through the
; indirect vector table at $031A-$0333, which SCUMM64 overwrites with the
; gscript refill routine and the inert IRQ stub.
;
; HAZARD ($02A1): LISTEN/TALK begin with the KERNAL's RS-232 bus-idle
; wait at $F0A4, which spins until $02A1 (RS-232 ENABL mirror) reads 0.
; SCUMM64's keep-cart trampoline occupies $0292-$02AA, so $02A1 holds a
; nonzero code byte — without the guard below the KERNAL hangs at $F0AF
; forever (found live).  guard_on/guard_off zero/restore it around disk
; ops; ROM calls (the only trampoline users) never run inside one.
;
; PETSCII: all filename/protocol bytes are explicit hex values — cc65's
; c64 charmap maps uppercase char literals to SHIFTED PETSCII, which the
; drive's filename/mode parser rejects (found live).  The same applies
; to any future edit of this table.
;
; Runtime preconditions (hold during normal gameplay): cart OFF; callers
; run from MAIN RAM only, never from inside a ROM call.  Since the
; high-RAM reclaim (docs/archive/plan_highram_reclaim.md) MAIN play runs with
; KERNAL banked OUT ($01 = $35); guard_on maps KERNAL in ($36) for the
; IEC window and guard_off restores $35.  A raster IRQ delivered inside
; the window takes the KERNAL entry path ($FFFE ROM → $FF48 → $0314 →
; snd_irq_kernal_entry) — both entries are live, see snd/snd_irq.s.
;
; Engine-generic: no game-specific script/room/object/var ids here.
; The script-facing var-mailbox addresses (SAVELOAD_REQ_ADDR/RES_ADDR)
; come from the generated game_limits.inc — game.json picks the Var[]
; ids per game; 0 disables the feature and compiles the checks out.
;
; Request encodings (both the _save_request byte-mailbox and the
; script-facing Var[] mailbox; mirrors real SCUMM v4 saveLoadGame):
;   $80|slot  save
;   $40|slot  load — full: after a valid file is poked in, spawn coords
;             + the pending-room mailbox re-enter the SAVED room
;   $60|slot  load, STATE-ONLY (bit5 modifier): poke state, but leave
;             room/spawn alone — the requesting script drives the next
;             loadRoom itself.  This is the cart-2 hand-off entry: the
;             saved room lives on the OTHER cart, so re-entering it
;             would fail; the boot script instead chains the game's own
;             part-transition script, which loadRooms on this cart.
;   $C0|slot  probe: header-only existence/validity check (real v4's
;             "test if save exists" command).  The seam save VERIFIES
;             its write with this: KERNAL IEC save_write reports success
;             from the transfer status alone and does not confirm the
;             file actually persisted (no-disk / unformatted / write-
;             protected / full-disk all can slip through), and the seam
;             save is the one save the player cannot redo — so re-read
;             the header before committing to the terminal screen.
;             Dispatched before the $80 test (bit 7 is set in $C0 too).
;   $20|slot  delete: scratch the slot's file (SAVE_DELETE games only,
;             game.json limits.save_delete).  A hub cart consumes its
;             travel save once loaded, so the next power-on is a new game.
;   $10 / $11 boot menu (SAVE_BOOT_MENU games only, limits.boot_menu):
;             open the F5 menu in boot mode, load row only ($11 adds a
;             "New game" entry).  No result here: pause_menu.c answers
;             in the res var when the menu closes, SAVE_OK after a full
;             load or SAVE_NEW_GAME, so the requester never runs on
;             without a game.  docs/plans/plan_mi2_hub_carts.md section 9.
;
; Cart id (GAME_CART_ID games only, limits.save_cart_id): the header flags
; byte carries the writing cart in its high nibble (0 = not recorded, as
; in every file written before 2026-11-19).  A FULL load of another cart's
; file answers ERR_OTHER_CART; a file with no cart loads only if its room
; is on this cart.  State-only loads skip the check: they are the trip
; from one cart to another.
; Anything else is answered with ERR_FORMAT (a hung requester is worse
; than a loud error).  Results go to _save_result always, and to the
; res var when the request came through the var mailbox.

.export _save_write             ; u8 __fastcall__ save_write(u8 slot)
.export _save_read              ; u8 __fastcall__ save_read(u8 slot)
.export _save_probe             ; u8 __fastcall__ save_probe(u8 slot)
.export _save_poll              ; void save_poll(void)
.export _save_request           ; mailbox: $80|slot=save, $40|slot=load
.export _save_result            ; last outcome (SAVE_* code)
.export _save_probe_room        ; room id from last successful probe
.export _inv_reload_pending      ; 1 = a load poked state; main_loop.s rebuilds inv[]

.import _current_room           ; game.c (u8)
.import _actor_x                ; game.c (int — lo/hi)
.import _actor_y                ; game.c (int — only lo byte saved)

.importzp ptr1                  ; cc65 scratch, caller-saved; KERNAL
                                ; serial never touches $02-$1C

.include "ego_bound.inc"        ; GAME_EGO_DYNAMIC, EGO_SAVE_END
.if GAME_EGO_DYNAMIC
.import ego_save_out, ego_save_in ; game/ego_bind.s
.import _apos_reset             ; game/actor_pos.s
.endif
.include "game_limits.inc"      ; SAVELOAD_REQ_ADDR / SAVELOAD_RES_ADDR
.if OBJBITS_BYTES
.import _rom_objbits_exit       ; rom/romcall_asm.s -> Bank 18 (EXT2 -> bits)
.endif
.if NAME_TABLE_BYTES
.export _names_keep              ; 1 = the pending room change is a load's (keep renames)
.endif
.if GAME_CART_ID
.import _lookup_room_bank       ; game/obj_class.s (LOWCODE)
.endif
.if SAVE_BOOT_MENU
.import _pm_boot_open           ; game/pause_menu.c (HICODE)
.endif

.if GAME_LIMB_COMP
.import _lc_keep                ; game/lc_draw.s
.endif

; ---- KERNAL non-vectored IEC entry points ----
KLISTEN = $FFB1                 ; A = device
KSECOND = $FF93                 ; A = secondary addr (after LISTEN)
KCIOUT  = $FFA8                 ; A = byte to send
KUNLSN  = $FFAE
KTALK   = $FFB4                 ; A = device
KTKSA   = $FF96                 ; A = secondary addr (after TALK)
KACPTR  = $FFA5                 ; returns byte in A
KUNTLK  = $FFAB

ST      = $90                   ; KERNAL serial status
RS232EN = $02A1                 ; RS-232 ENABL mirror (see HAZARD above)

IEC_DEV  = 8
SA_OPEN  = $F2                  ; $F0 | channel 2
SA_DATA  = $62                  ; $60 | channel 2
SA_CLOSE = $E2                  ; $E0 | channel 2
SA_CMD   = $6F                  ; $60 | 15: always-open command channel

.if OBJBITS_BYTES
SAV_VERSION  = 10 + (OBJSTORE_BYTES > 0) + NAME_TABLE_SAVED + GAME_EGO_DYNAMIC  ; v10 (2026-11-03): adds the whole-game
                                ; object-state bitset (game/objbits.s,
                                ; OBJBITS_ADDR in HIRAM, staged through
                                ; OBJBITS_STAGE because the KERNAL covers
                                ; HIRAM inside the IEC window).  SCUMM keeps
                                ; every object's state game-wide: room 11's
                                ; sunk ship, room 12's open head.  v5-v9 files
                                ; still load; the bits load as zeros.  A game
                                ; without the bitset stays at v9.  v11 = v10 +
                                ; the saved setObjectName table, last (Zak,
                                ; 2026-11-24: bitset AND names; MI1 has no
                                ; saved names and stays v10).
.else
SAV_VERSION  = 9 + GAME_VAR_REGIONS + (OBJSTORE_BYTES > 0) + NAME_TABLE_SAVED + GAME_EGO_DYNAMIC  ; game with RAM globals (global_map.json): one version per region
.endif
                                ; v9 (2026-10-22): adds the per-actor class
                                ; state (VM_ACTOR_CLASS $414D, 16 B:
                                ; NeverClip / forceClip / ignoreBoxes).
                                ; Scripts plant
                                ; an actor's classes once, often in an
                                ; earlier room.  v5-v8 files still load; the
                                ; table loads as zeros (no classes).
                                ; v8 (2026-10-20): adds the per-actor talk
                                ; colours (ACTOR_TALK_COLOR_BASE $02C4, 16 B,
                                ; ScummVM Actor::_talkColor).  Never saved
                                ; before, so a load or a cart seam turned every
                                ; NPC set up in an earlier room white, which is
                                ; Guybrush's colour.  v5-v7 files still load;
                                ; the colours keep their values.
                                ; v7 (2026-10-15): adds the slot-0 text
                                ; position default (TEXT_SLOT_DEF $1BF9, 5 B).
                                ; v5/v6 files
                                ; still load; the default keeps its value.
                                ; v6 (2026-09-16): adds actor_room[16] ($CEE6),
                                ; ScummVM Actor::_room.  It was NEVER saved, so
                                ; every load forgot which room each NPC was in
                                ; — and nothing restores it: the map rooms only
                                ; restart the monkey-follow script 43 behind a
                                ; `getActorRoom(2) == VAR_ROOM` gate, which can
                                ; never pass once the table reads 0.  Losing the
                                ; monkey makes the giant monkey head
                                ; unopenable for the rest of the game (LS_205
                                ; never runs, so LS_202 never sets obj 147).
                                ; v5 files STILL LOAD (one region fewer on
                                ; disk, actor_room left as the room loader set
                                ; it) — see NREGEFF below.
SAV_VERSION_MIN = 5             ; oldest on-disk version this build accepts
                                ; v5 (2026-07-26, object-model migration):
                                ; obj_state is now one unified 2-B/slot table
                                ; ($1DF4+472) — the split obj_state_ext region
                                ; ($CB44+54) is GONE and the obj_state region
                                ; grew 120 → 472 B.  Header still carries the
                                ; 13th SAVE_MAP_HASH byte (obj_state id-space
                                ; fingerprint; game_limits.inc); a save whose
                                ; hash != this build's is rejected ERR_FORMAT.
                                ; The v3 legacy branch was DROPPED here — only
                                ; the exact current version + matching hash
                                ; loads (pre-migration saves are incompatible:
                                ; different region layout).
SAV_HDR_SIZE = 12               ; base header (magic..sum); v5 reads +1 more
.if OBJBITS_BYTES
N_REGIONS    = 9 + (OBJSTORE_BYTES > 0) + GAME_VAR_REGIONS + NAME_TABLE_SAVED + GAME_EGO_DYNAMIC
.else
N_REGIONS    = 8 + GAME_VAR_REGIONS + (OBJSTORE_BYTES > 0) + NAME_TABLE_SAVED + GAME_EGO_DYNAMIC
.endif
EXT2_CNT     = $0BEF            ; EXT2 count (conv_set_state.s)

; Result codes — keep in sync with game/saveload.h
ERR_NODEV  = 1
ERR_EMPTY  = 2
ERR_FORMAT = 3
ERR_SHORT  = 4
ERR_CRC    = 5
ERR_WRITE  = 6
ERR_BUSY   = 7
ERR_OTHER_CART = 8              ; full load of another cart's save (GAME_CART_ID)

; ---- engine mailboxes (rom/romcall.h) ----
VM_PENDING_ROOM           = $CF60
VM_SPAWN_X_LO             = $CF61
VM_SPAWN_X_HI             = $CF62
VM_SPAWN_Y_LO             = $CF63
VM_SPAWN_Y_HI             = $CF64
VM_LDROOM_PRESERVE_ACTORS = $CEFA
VM_CUTSCENE_ACTIVE        = $CFA5

; ---- scratch: time-shares the mask-copier scratch zone ($C9C8-$CB1F).
; Safe: only live inside a single blocking disk op, which never overlaps
; a scroll or mask load, and no save-vector region intersects it.
; Tracked in check_mem_collisions.py ("saveload scratch").
HDR    = $C9C8                  ; 12 B: file header
FNAME  = $C9D4                  ; 13 B: "MI64.SAV<n>,S,<R|W>"
RSAVE  = $C9E1                  ; $02A1 stash
SLOT   = $C9E2                  ; current slot digit value (0..9)
MODE   = $C9E3                  ; $52 'R' / $57 'W'
SUM_LO = $C9E4                  ; 16-bit additive checksum
SUM_HI = $C9E5
CNT_LO = $C9E6                  ; 16-bit region byte countdown
CNT_HI = $C9E7
REGIDX = $C9E8                  ; region table index (0..N_REGIONS)
BIDX   = $C9E9                  ; small byte-loop index (fname/header)
ERRTMP = $C9EA                  ; result stash across guard_off/end_read
REQTMP = $C9EB                  ; save_poll request stash
VERTMP = $C9EC                  ; header version from begin_read (3 or 4)
NREGEFF = $C9ED                 ; effective region count for the current op
LOADMODE = $C9EE                ; $20 = state-only load (request bit5).
; Per-cart object ids (game_limits.inc GAME_STABLE_OBJECTS; see the
; state-only load below): obj_state base and the cart-local tail length.
OBJ_STATE_BASE = $1DF4          ; obj_state region (save-vector table below)
OBJ_LOCAL_LEN  = (MAX_OBJECTS - GAME_STABLE_OBJECTS) * 2
                                ; Explicitly (re)set on EVERY read entry —
                                ; scratch zone, so never trust a stale value.
VARMB  = $C9EF                  ; request source: 1 = var mailbox (result
                                ; also goes to the res var), 0 = byte mailbox
; Header ego-state staging (high-RAM step 2): _current_room/_actor_x/
; _actor_y are C DATA at $E000 — KERNAL-shadowed inside the guard window
; — so _save_write snapshots them here BEFORE guard_on and do_write
; streams the copies.  $C9F0-$C9F3 extends the saveload scratch zone
; (same mask-copier time-share as the rest of $C9C8+).
EGO_ROOM = $C9F0
EGO_X_LO = $C9F1
EGO_X_HI = $C9F2
EGO_Y_LO = $C9F3
; Object-state bitset staging (game/objbits.s; SAV_VERSION 10): the save
; region reads it, a load writes it and save_read_common copies it to
; OBJBITS_ADDR.  Same mask-copier time-share as the rest of $C9C8+ (live only
; inside one disk op), ending well below $CB20.
OBJBITS_STAGE = $C9F4
OBJSTORE_STAGE = OBJBITS_STAGE + OBJBITS_BYTES
.if OBJBITS_BYTES
.assert OBJBITS_STAGE + OBJBITS_BYTES <= $CB20, error, "objbits stage overruns the mask scratch"
.endif
; The object store (game/objstore.s) sits in HIRAM too and stages the same way.
; A game has one or the other.
.if NAME_TABLE_SAVED
; With the bitset the table is version 11 (10 + NAME_TABLE_SAVED): it is the
; last region and in MAIN, so it needs no stage (Zak).
.import name_table              ; game/name_override.s, in MAIN (LOWCODE)
.endif
.if OBJSTORE_BYTES
; With the bitset too (Zak's hub carts) the store stages right
; after the bits; without it OBJSTORE_STAGE = OBJBITS_STAGE, as before (MI2).
.assert OBJSTORE_STAGE + OBJSTORE_BYTES <= $CB20, error, "object store overruns the mask scratch"
  .if OBJSTORE_N
.import objstore_out, objstore_in
  .endif
.endif

.data

_save_request:    .byte 0
_save_result:     .byte $FF     ; SAVE_IDLE
_save_probe_room: .byte 0
_inv_reload_pending: .byte 0    ; set by do_read, consumed by main_loop.s
.if NAME_TABLE_BYTES
_names_keep:     .byte 0        ; set by a FULL load: game.c's next room change keeps setObjectName renames
.endif

; These tables are read INSIDE the KERNAL window (guard_on..guard_off,
; $01=$36) — they must stay in always-visible RAM.  RODATA moved to
; $E000 (KERNAL-shadowed at $36) in high-RAM step 2, so they live in
; LOWCODE ($4000-$7FFF, RAM in every $01 state) instead.
.segment "LOWCODE"

; Save-vector bulk regions (guard-enforced; see file header comment):
;   vars $CC20+512, bitvars $1D20+128, obj_state $1DF4+472,
;   persist_val $1970+48 (the persistent ext-state overlay — romcall.h
;   PERSIST_VAL_BASE / gfx/conv_persist.s).  Object-model migration
;   2026-07-26: the split obj_state_ext region ($CB44+54) was removed and
;   the obj_state region grew 120 → 472 B (unified 2-B/slot table).
;   v6 (2026-09-16) appends actor_room[16] ($CEE6) — ScummVM Actor::_room.
;   Entries 0/1 (the current-room mirror and the ego) are rewritten by the
;   room load that follows a restore, so only the NPC entries 2..15 actually
;   carry over; that is the half that was being lost.
;   v7 (2026-10-15) appends the slot-0 text position default
;   (TEXT_SLOT_DEF, romcall.h).
;   v8 (2026-10-20) appends actor_talk_color[16] (ACTOR_TALK_COLOR_BASE).
;   v9 (2026-10-22) appends actor_class[16] (VM_ACTOR_CLASS, VMSTATE).
TEXT_SLOT_DEF = $1BF9
ACTOR_TALK_COLOR_BASE = $02C4
VM_ACTOR_CLASS = $414D
;   v10 (2026-11-03) appends the object-state bitset (game/objbits.s) —
;   from its staging copy: the bits themselves are in HIRAM, which reads as
;   KERNAL ROM inside the IEC window.
region_lo: .byte $20, $20, $F4, $70, $E6, <TEXT_SLOT_DEF, <ACTOR_TALK_COLOR_BASE, <VM_ACTOR_CLASS
.if OBJBITS_BYTES
           .byte <OBJBITS_STAGE
.endif
.if OBJSTORE_BYTES
           .byte <OBJSTORE_STAGE
.endif
.if GAME_VAR_REGIONS > 0
           .byte <GAME_VAR_REG0_ADDR
.endif
.if GAME_VAR_REGIONS > 1
           .byte <GAME_VAR_REG1_ADDR
.endif
.if GAME_VAR_REGIONS > 2
           .byte <GAME_VAR_REG2_ADDR
.endif
.if GAME_VAR_REGIONS > 3
           .byte <GAME_VAR_REG3_ADDR
.endif
.if NAME_TABLE_SAVED                ; last: an older file loads without it
           .byte <name_table
.endif
.if GAME_EGO_DYNAMIC                ; last: the dynamic ego's block
           .byte <VM_EGO_BOUND
.endif
region_hi: .byte $CC, $1D, $1D, $19, $CE, >TEXT_SLOT_DEF, >ACTOR_TALK_COLOR_BASE, >VM_ACTOR_CLASS
.if OBJBITS_BYTES
           .byte >OBJBITS_STAGE
.endif
.if OBJSTORE_BYTES
           .byte >OBJSTORE_STAGE
.endif
.if GAME_VAR_REGIONS > 0
           .byte >GAME_VAR_REG0_ADDR
.endif
.if GAME_VAR_REGIONS > 1
           .byte >GAME_VAR_REG1_ADDR
.endif
.if GAME_VAR_REGIONS > 2
           .byte >GAME_VAR_REG2_ADDR
.endif
.if GAME_VAR_REGIONS > 3
           .byte >GAME_VAR_REG3_ADDR
.endif
.if NAME_TABLE_SAVED                ; last: an older file loads without it
           .byte >name_table
.endif
.if GAME_EGO_DYNAMIC
           .byte >VM_EGO_BOUND
.endif
reglen_lo: .byte <512, <128, <472, <48, <16, <5, <16, <16
.if OBJBITS_BYTES
           .byte <OBJBITS_BYTES
.endif
.if OBJSTORE_BYTES
           .byte <OBJSTORE_BYTES
.endif
.if GAME_VAR_REGIONS > 0
           .byte <GAME_VAR_REG0_BYTES
.endif
.if GAME_VAR_REGIONS > 1
           .byte <GAME_VAR_REG1_BYTES
.endif
.if GAME_VAR_REGIONS > 2
           .byte <GAME_VAR_REG2_BYTES
.endif
.if GAME_VAR_REGIONS > 3
           .byte <GAME_VAR_REG3_BYTES
.endif
.if NAME_TABLE_SAVED                ; last: an older file loads without it
           .byte <(NAME_TABLE_BYTES + 1)
.endif
.if GAME_EGO_DYNAMIC
           .byte <(EGO_SAVE_END - VM_EGO_BOUND)
.endif
reglen_hi: .byte >512, >128, >472, >48, >16, >5, >16, >16
.if OBJBITS_BYTES
           .byte >OBJBITS_BYTES
.endif
.if OBJSTORE_BYTES
           .byte >OBJSTORE_BYTES
.endif
.if GAME_VAR_REGIONS > 0
           .byte >GAME_VAR_REG0_BYTES
.endif
.if GAME_VAR_REGIONS > 1
           .byte >GAME_VAR_REG1_BYTES
.endif
.if GAME_VAR_REGIONS > 2
           .byte >GAME_VAR_REG2_BYTES
.endif
.if GAME_VAR_REGIONS > 3
           .byte >GAME_VAR_REG3_BYTES
.endif
.if NAME_TABLE_SAVED                ; last: an older file loads without it
           .byte >(NAME_TABLE_BYTES + 1)
.endif
.if GAME_EGO_DYNAMIC
           .byte >(EGO_SAVE_END - VM_EGO_BOUND)
.endif

; "MI64.SAV" in PETSCII
sav_name:  .byte $4D, $49, $36, $34, $2E, $53, $41, $56

.code

; ============================================================
; $02A1 guard (see HAZARD in the file header)
; ============================================================
guard_on:
        ; Map KERNAL in for the IEC window: MAIN play steady state is
        ; $01=$35 (KERNAL out — docs/archive/plan_highram_reclaim.md) but every
        ; KLISTEN/KTALK primitive below lives in KERNAL ROM.  Restore is
        ; hardcoded in guard_off ($35, the one MAIN steady state) — save/
        ; load only ever runs from MAIN, never inside a ROM call ($37).
        ; RESTORE-NMI during the window stays harmless: KERNAL NMI vectors
        ; through $0318, parked at $EA86 (bare RTI) by boot + roomload.
        lda #$36
        sta $01
        lda RS232EN
        sta RSAVE
        lda #0
        sta RS232EN
        rts

guard_off:
        ; Re-arm CIA1 Timer B as the music frame clock (snd_irq_install:
        ; latch $FFFF, CRB $51 = count TA underflows, load + start).  The
        ; KERNAL's serial byte I/O (ISOUR $ED99, ACPTR $EE27) reprograms
        ; TB as a 1 ms one-shot ($19 -> $DC0F) whenever a real drive
        ; answers; TB then sits still, snd_tick sees elapsed == 0 forever
        ; and music freezes for good.  MI2's iMUSE intro waits on the
        ; song's beat/trigger, so on hardware with a drive (SX-64's
        ; built-in 1541) the boot travel-save probe hung the game.  Never
        ; seen in VICE: no drive, or trapped KERNAL IEC, skips that code.
        lda #$FF
        sta $DC06
        sta $DC07
        lda #$51
        sta $DC0F
        lda RSAVE
        sta RS232EN
        lda #$35                ; back to KERNAL-out steady state
        sta $01
        rts

; ============================================================
; build_fname — FNAME = "MI64.SAV" + digit(SLOT) + ",S," + MODE
; ============================================================
build_fname:
        ldy #7
@copy:  lda sav_name,y
        sta FNAME,y
        dey
        bpl @copy
        lda SLOT
        clc
        adc #$30                ; digit
        sta FNAME+8
        lda #$2C                ; ,
        sta FNAME+9
        sta FNAME+11
        lda #$53                ; S
        sta FNAME+10
        lda MODE
        sta FNAME+12
        rts

; ============================================================
; iec_open — open channel 2 as "FNAME" (MODE preset by caller).
; Returns C=0 ok / C=1 with A=ERR_NODEV.
; Loop indices live in memory: KERNAL X/Y preservation is not relied
; on (and VICE's serial traps emulate the routines in C).
; ============================================================
iec_open:
        jsr build_fname
        lda #0
        sta ST
        lda #IEC_DEV
        jsr KLISTEN
        lda #SA_OPEN
        jsr KSECOND
        lda ST
        and #$80
        beq @send
        jsr KUNLSN
        lda #ERR_NODEV
        sec
        rts
@send:  lda #0
        sta BIDX
@fch:   ldy BIDX
        lda FNAME,y
        jsr KCIOUT
        inc BIDX
        lda BIDX
        cmp #13
        bcc @fch
        jsr KUNLSN
        clc
        rts

; ============================================================
; iec_close / end_read
; ============================================================
iec_close:
        lda #IEC_DEV
        jsr KLISTEN
        lda #SA_CLOSE
        jsr KSECOND
        jmp KUNLSN

end_read:
        jsr KUNTLK
        jmp iec_close

; ============================================================
; iec_scratch — "S0:MI64.SAV<n>" on the command channel; the drive
; serializes the following open against it, no explicit wait needed.
; ============================================================
iec_scratch:
        lda #IEC_DEV
        jsr KLISTEN
        lda #SA_CMD
        jsr KSECOND
        lda #$53                ; S
        jsr KCIOUT
        lda #$30                ; 0
        jsr KCIOUT
        lda #$3A                ; :
        jsr KCIOUT
        lda #0
        sta BIDX
@nch:   ldy BIDX
        lda sav_name,y
        jsr KCIOUT
        inc BIDX
        lda BIDX
        cmp #8
        bcc @nch
        lda SLOT
        clc
        adc #$30
        jsr KCIOUT
        jmp KUNLSN

; ============================================================
; begin_read — open slot for read, TALK it, read + validate the header
; into HDR.  On success (C=0, A=0) the file is left talking, positioned
; at the payload.  On failure C=1, A=error (caller still calls end_read,
; matching the C version's contract).
; ============================================================
begin_read:
        lda #$52                ; R
        sta MODE
        jsr iec_open
        bcc @open_ok            ; (was `bcs @ret`; the v5/v6 region-count
        rts                     ;  branch below pushed @ret out of range.
@open_ok:                       ;  C=1 + A=ERR_NODEV here, same as @ret)
        lda #0
        sta ST
        lda #IEC_DEV
        jsr KTALK
        lda #SA_DATA
        jsr KTKSA
        lda #0
        sta BIDX
@hch:   jsr KACPTR
        ldy BIDX
        sta HDR,y
        lda ST
        and #$02                ; read timeout → no such file
        bne @empty
        inc BIDX
        lda BIDX
        cmp #SAV_HDR_SIZE
        bcc @hch
        lda HDR+0               ; magic "MI64" + version
        cmp #$4D
        bne @fmt
        lda HDR+1
        cmp #$49
        bne @fmt
        lda HDR+2
        cmp #$36
        bne @fmt
        lda HDR+3
        cmp #$34
        bne @fmt
        lda HDR+4
        sta VERTMP
        cmp #SAV_VERSION_MIN    ; SAV_VERSION_MIN..SAV_VERSION: each
        bcc @fmt                ; version since v5 appended one trailing
        cmp #SAV_VERSION+1      ; region (see @ver_ok)
        bcs @fmt
@ver_known:
        ; --- read + verify SAVE_MAP_HASH (the map-hash header byte).  The
        ; stream is positioned right after the 12 base bytes, so the next
        ; KACPTR is the hash; consuming it here leaves both passes' payload
        ; loops correctly positioned. ---
        jsr KACPTR
        sta HDR+12
        lda ST
        and #$02               ; timeout → header truncated before the hash
        bne @fmt
        lda HDR+12
        cmp #SAVE_MAP_HASH
        bne @fmt               ; save built against a different id-space
@ver_ok:
        ; NREGEFF = regions actually present ON DISK for this file's version.
        ; A v5 file stops one region short (no actor_room); the rest of the
        ; reader — including sum_regions — is driven entirely off this count,
        ; so the older layout streams and checksums correctly and actor_room
        ; simply keeps whatever the room loader put there.
        lda VERTMP              ; N_REGIONS - (SAV_VERSION - ver)
        clc
        adc #<(N_REGIONS - SAV_VERSION)  ; (wraps: 8 - 9 = $FF)
        sta NREGEFF
        lda #0
        clc
        rts
@empty: lda #ERR_EMPTY
        sec
        rts
@fmt:   lda #ERR_FORMAT
        sec
@ret:   rts

; ============================================================
; region_setup — load ptr1/CNT from the region table at REGIDX.
; C=1 when all regions done (REGIDX >= NREGEFF).  NREGEFF is
; N_REGIONS for writes (do_write) and per-file-version for reads
; (begin_read): a v2 file carries one region fewer on disk.
; ============================================================
region_setup:
        ldx REGIDX
        cpx NREGEFF
        bcs @done
        lda region_lo,x
        sta ptr1
        lda region_hi,x
        sta ptr1+1
        lda reglen_lo,x
        sta CNT_LO
        lda reglen_hi,x
        sta CNT_HI
        clc
@done:  rts

; ============================================================
; bump — ptr1++, then CNT--.  C=1 when the counter reaches zero
; (i.e. the byte just processed was the region's last).
; bump_cnt — counter only (pass-1 read sums without a pointer).
; ============================================================
bump:
        inc ptr1
        bne bump_cnt
        inc ptr1+1
bump_cnt:
        lda CNT_LO
        bne @dec
        dec CNT_HI
@dec:   dec CNT_LO
        lda CNT_LO
        ora CNT_HI
        beq @zero
        clc
        rts
@zero:  sec
        rts

; ============================================================
; sum_regions — SUM = 16-bit additive checksum of the live regions
; ============================================================
sum_regions:
        lda #0
        sta SUM_LO
        sta SUM_HI
        sta REGIDX
@reg:   jsr region_setup
        bcs @done
@byte:  ldy #0
        lda (ptr1),y
        clc
        adc SUM_LO
        sta SUM_LO
        bcc @nc
        inc SUM_HI
@nc:    jsr bump
        bcc @byte
        inc REGIDX
        bne @reg                ; always (REGIDX <= 4)
@done:  rts

; ============================================================
; u8 __fastcall__ save_write(u8 slot)
; ============================================================
_save_write:
        sta SLOT
.if GAME_EGO_DYNAMIC
        jsr ego_save_out        ; the parked actors' block (ego_bind.s)
.endif
        ; Stage the ego-state header fields while KERNAL is still out —
        ; these symbols live in $E000 DATA (see EGO_* equates above).
        lda _current_room
        sta EGO_ROOM
        lda _actor_x
        sta EGO_X_LO
        lda _actor_x+1
        sta EGO_X_HI
        lda _actor_y
        sta EGO_Y_LO
.if OBJBITS_BYTES
        ; The current room's live states sit in EXT2 until the room is left;
        ; fold them into the bits first, as the room exit does, or a load
        ; brings the room back as it was on entry (Zak: the hostel door,
        ; opened in room 185 and saved there, loaded closed but drawn open).
        ; The exit routine empties EXT2 afterwards: put the
        ; count back so the room plays on untouched (it only rewrites the
        ; count, not the entries).
        lda EXT2_CNT
        pha
        jsr _rom_objbits_exit
        pla
        sta EXT2_CNT
        ldx #OBJBITS_BYTES      ; stage the object-state bits (HIRAM is
@obs:   lda OBJBITS_ADDR-1,x    ;   KERNAL ROM inside the window)
        sta OBJBITS_STAGE-1,x
        dex
        bne @obs
.endif
.if OBJSTORE_BYTES
  .if OBJSTORE_N
        jsr objstore_out        ; this cart's objects -> the store
  .endif
        ldx #OBJSTORE_BYTES     ; stage it (HIRAM is KERNAL ROM in the window)
@oss:   lda OBJSTORE_ADDR-1,x
        sta OBJSTORE_STAGE-1,x
        dex
        bne @oss
.endif
        jsr guard_on
        jsr do_write
        sta ERRTMP
        jsr guard_off
        lda ERRTMP
        ldx #0
        rts

do_write:
        lda #N_REGIONS          ; writes always emit the full current vector
        sta NREGEFF
        jsr sum_regions
        jsr iec_scratch
        lda #$57                ; W
        sta MODE
        jsr iec_open
        bcc @open_ok
        rts                     ; A=ERR_NODEV, nothing open
@open_ok:
        lda #0
        sta ST
        lda #IEC_DEV
        jsr KLISTEN
        lda #SA_DATA
        jsr KSECOND
        lda ST
        and #$80
        beq @stream
        jsr KUNLSN
        jsr iec_close
        lda #ERR_NODEV
        rts
@stream:
        ; ---- 12-byte header ----
        lda #$4D                ; M
        jsr KCIOUT
        lda #$49                ; I
        jsr KCIOUT
        lda #$36                ; 6
        jsr KCIOUT
        lda #$34                ; 4
        jsr KCIOUT
        lda #SAV_VERSION
        jsr KCIOUT
        lda EGO_ROOM            ; staged pre-window (see _save_write) —
        jsr KCIOUT              ; the C symbols are $E000 DATA, shadowed
        lda EGO_X_LO            ; by KERNAL inside the guard window
        jsr KCIOUT
        lda EGO_X_HI
        jsr KCIOUT
        lda EGO_Y_LO
        jsr KCIOUT
        lda #$01 | (GAME_CART_ID << 4)  ; flags: ego pos valid; high nibble
        jsr KCIOUT              ;   = the writing cart (0 = none)
        lda SUM_LO
        jsr KCIOUT
        lda SUM_HI
        jsr KCIOUT
        lda #SAVE_MAP_HASH      ; v4: 13th header byte = id-space fingerprint
        jsr KCIOUT
        ; ---- payload: the N_REGIONS bulk regions ----
        lda #0
        sta REGIDX
@reg:   jsr region_setup
        bcs @flush
@byte:  ldy #0
        lda (ptr1),y
        jsr KCIOUT
        jsr bump
        bcc @byte
        inc REGIDX
        bne @reg                ; always
@flush: jsr KUNLSN
        lda ST
        and #$83                ; nodev / read timeout / write timeout
        beq @ok
        jsr iec_close
        lda #ERR_WRITE
        rts
@ok:    jsr iec_close
        lda #0
        rts

; ============================================================
; u8 __fastcall__ save_read(u8 slot)
; ============================================================
; Direct C API entry (pause menu, tests): always FULL load semantics.
; The state-only variant is reachable only through the request mailboxes
; (save_poll → save_read_common with LOADMODE preset).
_save_read:
        ldx #0
        stx LOADMODE
save_read_common:
        sta SLOT
        jsr guard_on
        jsr do_read
        sta ERRTMP
        jsr guard_off
.if OBJBITS_BYTES
        lda ERRTMP
        bne @obno               ; failed load: nothing was poked
        ldx #OBJBITS_BYTES      ; the stage -> the live bits (KERNAL out now)
@obl:   lda OBJBITS_STAGE-1,x
        sta OBJBITS_ADDR-1,x
        dex
        bne @obl
@obno:
.endif
.if OBJSTORE_BYTES
        lda ERRTMP
        bne @osno               ; failed load: nothing was poked
        ldx #OBJSTORE_BYTES     ; the stage -> the store (KERNAL out now)
@osl:   lda OBJSTORE_STAGE-1,x
        sta OBJSTORE_ADDR-1,x
        dex
        bne @osl
  .if OBJSTORE_N
        jsr objstore_in         ; the store -> this cart's objects
  .endif
@osno:
.endif
.if GAME_EGO_DYNAMIC
        lda ERRTMP
        bne :+
        jsr _apos_reset         ; the old session's slot bindings
        lda VERTMP              ; an older file has no ego block
        cmp #SAV_VERSION
        bne :+
        jsr ego_save_in         ; its stage -> the under-KERNAL tables; bind
:
.endif
        lda ERRTMP
        ldx #0
        rts

do_read:
        ; ---- pass 1: validate everything, write nothing ----
        jsr begin_read
        bcc @sum
        sta ERRTMP              ; keep err across end_read
        jsr end_read
        lda ERRTMP
        rts
@sum:   lda #0
        sta SUM_LO
        sta SUM_HI
        sta REGIDX
@reg1:  jsr region_setup
        bcs @sum_done
@byte1: jsr KACPTR
        clc
        adc SUM_LO
        sta SUM_LO
        bcc @nc1
        inc SUM_HI
@nc1:   lda ST
        and #$02                ; timeout mid-payload → truncated
        bne @short
        jsr bump_cnt
        bcc @byte1
        inc REGIDX
        bne @reg1               ; always
@short: jsr end_read
        lda #ERR_SHORT
        rts
@sum_done:
        jsr end_read
        lda SUM_LO
        cmp HDR+10
        bne @crc
        lda SUM_HI
        cmp HDR+11
        beq @pass2
@crc:   lda #ERR_CRC
        rts
@pass2:
.if GAME_CART_ID
        ; ---- cart check (full loads only; see the file header) ----
        lda LOADMODE
        bne @cart_ok            ; state-only: a trip between carts
        lda HDR+9
        and #$F0
        beq @cart_room          ; written before cart ids: test the room
        cmp #(GAME_CART_ID << 4)
        beq @cart_ok
@cart_no:
        lda #ERR_OTHER_CART
        rts
@cart_room:
        lda HDR+5
        jsr _lookup_room_bank   ; 0 = not on this cart (cart off on return)
        tay
        beq @cart_no
        lda $FD                 ; the row's view bank: 0 = an orphan-script
        beq @cart_no            ;   bundle under that id, not the room
@cart_ok:
.endif
        ; ---- pass 2: stream straight into the live regions ----
        jsr begin_read
        bcc @poke
        sta ERRTMP              ; vanished between passes; state untouched
        jsr end_read
        lda ERRTMP
        rts
@poke:  ldx #15                 ; per-actor class state: a v5-v8 file has
        lda #0                  ;   no such region, and the session's
@acz:   sta VM_ACTOR_CLASS,x    ;   leftovers are not the saved game's;
        dex                     ;   a v9
        bpl @acz                ;   file overwrites the zeros below
        sta EXT2_CNT            ; EXT2 empty: it is the PRE-load room's,
                                ;   and the room change that follows would
                                ;   write it into the loaded bits
.if OBJBITS_BYTES
        ldx #OBJBITS_BYTES      ; zero the bit stage: a pre-v10 file has no
@obz:   sta OBJBITS_STAGE-1,x   ;   bits (save_read_common copies the stage
        dex                     ;   to OBJBITS_ADDR after a good load)
        bne @obz
.endif
        sta REGIDX              ; A = 0
@reg2:  jsr region_setup
        bcs @poke_done
@byte2: jsr KACPTR
        ldy #0
        sta (ptr1),y
        jsr bump
        bcc @byte2
        inc REGIDX
        bne @reg2               ; always
@poke_done:
        jsr end_read
        ; (A persist_val zero-fill used to sit here as a "defensive guard"
        ; for v2 files.  It was provably dead — begin_read has rejected
        ; every version below the one that introduced the region since v3.
        ; A version that lacks a trailing
        ; region simply leaves it as the room loader set it, which is what
        ; NREGEFF already expresses.)
        ; ---- derived-state signal: the poke above replaced obj_state
        ; wholesale, so the engine's inventory[] cache is now stale.
        ; main_loop.s rebuilds it from obj_state when it sees this flag (both
        ; full and state-only loads).  See inv_rebuild().
        lda #1
        sta _inv_reload_pending
        ; ---- per-actor talk chores (romcall.h ACTOR_TALK_START/STOP) are not
        ; in the save vector (they live under the KERNAL, out of reach of the
        ; IEC window), so put them back to the dialect default instead of
        ; keeping whatever the session before the load had set.  Stores only;
        ; ACTOR_CHORE needs nothing — the room change clears it. ----
        ldx #15
@talk_dflt:
        lda #GAME_TALK_START_DEFAULT
        sta $FA00,x             ; ACTOR_TALK_START
        lda #GAME_TALK_STOP_DEFAULT
        sta $FA10,x             ; ACTOR_TALK_STOP
.if GAME_LIMB_COMP
        lda #$FF
        sta _lc_keep,x          ; the compositor's kept chores (lc_draw.s)
.endif
        dex
        bpl @talk_dflt
        ; ---- state-only load ($60|slot): stop here.  State is poked;
        ; the requesting script performs the next loadRoom itself (the
        ; saved room may not exist on this cart — see file header) ----
        lda LOADMODE
        beq @full
.if GAME_STABLE_OBJECTS < MAX_OBJECTS
        ; ---- per-cart object ids (game.json limits.object_ids per_cart;
        ; tools/convert/gen_object_defs_wholegame.py): obj_state slots from
        ; GAME_STABLE_OBJECTS up belong to the cart that WROTE the save
        ; (its own rooms' cart-local objects), so on this cart they are
        ; another object's state.  Clear them; the stable range below
        ; (inventory, cross-room objects) is what the seam carries. ----
        lda #0
        ldx #0
@clr_local:
        sta OBJ_STATE_BASE + GAME_STABLE_OBJECTS * 2,x
        inx
.if OBJ_LOCAL_LEN >= 256
        bne @clr_local          ; first 256 bytes
  .if OBJ_LOCAL_LEN > 256
@clr_local2:
        sta OBJ_STATE_BASE + GAME_STABLE_OBJECTS * 2 + 256,x
        inx
        cpx #(OBJ_LOCAL_LEN - 256)
        bne @clr_local2
  .endif
.else
        cpx #OBJ_LOCAL_LEN
        bne @clr_local
.endif
.endif
        lda #0
        rts
@full:
        ; ---- hand the scene rebuild to the engine (same contract as
        ; progress_snapshot.py cmd_restore): spawn coords (or zeros for
        ; the spawn-table fallback) + pending-room mailbox ----
        lda #0
        sta VM_LDROOM_PRESERVE_ACTORS
        sta VM_SPAWN_X_HI       ; x hi rewritten below if pos valid
        sta VM_SPAWN_Y_HI
        lda HDR+9
        and #$01                ; flags: ego pos valid?
        beq @nopos
        lda HDR+6
        sta VM_SPAWN_X_LO
        lda HDR+7
        sta VM_SPAWN_X_HI
        lda HDR+8
        sta VM_SPAWN_Y_LO
        jmp @room
@nopos: lda #0
        sta VM_SPAWN_X_LO
        sta VM_SPAWN_Y_LO
@room:  lda HDR+5
        sta VM_PENDING_ROOM
        ; ScummVM's load restores _newNames and runs no startScene, so a room
        ; object keeps the name a script gave it (MI2 room 60: a plank in a
        ; hole is renamed "plank").  Our load is a room change, whose rename
        ; nuke would drop it: tell handle_room_change to skip that once.
.if NAME_TABLE_BYTES
        lda #1
        sta _names_keep
.endif
        lda #0
        rts

; ============================================================
; u8 __fastcall__ save_probe(u8 slot)
; Header-only check; on SAVE_OK the room id is in save_probe_room.
; ============================================================
_save_probe:
        sta SLOT
        jsr guard_on
        jsr begin_read
        sta ERRTMP
        jsr end_read
        jsr guard_off
        lda ERRTMP
        bne @ret
        lda HDR+5
        sta _save_probe_room
        lda #0
@ret:   ldx #0
        rts

.if SAVE_DELETE
; ============================================================
; save_delete — A = slot.  Scratches MI64.SAV<n> through iec_scratch,
; the same command a save sends before it writes.  Answers ERR_NODEV when
; nothing is on the bus, otherwise OK: the drive does not report whether a
; file was there, and a missing one is the state the caller wants anyway.
; ============================================================
save_delete:
        sta SLOT
        jsr guard_on
        lda #0
        sta ST
        jsr iec_scratch
        lda ST
        and #$80
        beq @ok
        lda #ERR_NODEV
        .byte $2C               ; BIT abs: skip the lda #0
@ok:    lda #0
        sta ERRTMP
        jsr guard_off
        lda ERRTMP
        rts
.endif

; ============================================================
; void save_poll(void) — called once per frame from the main loop.
; The mailbox lets the UI — and the VICE-monitor test driver — trigger
; disk ops from a known point between VM ticks.
; ============================================================
_save_poll:
        lda _save_request
        beq @chk_var
        ldx #0
        stx VARMB               ; source: byte mailbox
        stx _save_request       ; consume
        jmp @req
@chk_var:
.if SAVELOAD_REQ_ADDR <> 0
        ; Script-facing var mailbox (generated game_limits.inc; the var
        ; ids are per-game data).  Consume both bytes of the Var[] cell.
        lda SAVELOAD_REQ_ADDR
        beq @none
        ldx #1
        stx VARMB               ; source: var mailbox → result to res var
        ldx #0
        stx SAVELOAD_REQ_ADDR
        stx SAVELOAD_REQ_ADDR+1
        jmp @req
.endif
@none:  rts
@req:   sta REQTMP
.if SAVE_TRIP_IN_CUTSCENE
        ; limits.trip_save_in_cutscene (Zak): $90|slot is a TRIP save and
        ; $C0|slot a probe; both run inside a cutscene.  A trip's destination
        ; never resumes the saving cart's cutscene (the resumed script rebuilds
        ; its own), and the teleport seam saves right after SC_165's
        ; departure, whose cutscene outlives the stopped script.  An ordinary
        ; $80 save keeps the ERR_BUSY rule.
        and #$F0
        cmp #$90
        beq @quiet
        and #$C0
        cmp #$C0
        beq @quiet
.endif
        lda VM_CUTSCENE_ACTIVE
        beq @quiet
        lda #ERR_BUSY
        bne post_result         ; always (A nonzero)
@quiet: lda REQTMP
        and #$C0                ; $C0 = probe — test BEFORE the $80 save
        cmp #$C0                ; branch (bit 7 is set in $C0 too)
        bne @not_probe
        lda REQTMP
        and #$0F
        jsr _save_probe
        jmp post_result
@not_probe:
        lda REQTMP
        and #$80
        beq @try_load
        lda REQTMP
        and #$0F
        jsr _save_write
        jmp post_result
@try_load:
        lda REQTMP
        and #$40
.if SAVE_DELETE
        beq @try_del
.elseif SAVE_BOOT_MENU
        beq @try_boot
.else
        beq @bad
.endif
        lda REQTMP
        and #$20                ; bit5 = state-only load modifier
        sta LOADMODE
        lda REQTMP
        and #$0F
        jsr save_read_common
        jmp post_result
.if SAVE_DELETE
@try_del:
        lda REQTMP
        and #$20                ; $20|slot (no load bit) = delete
  .if SAVE_BOOT_MENU
        beq @try_boot
  .else
        beq @bad
  .endif
        lda REQTMP
        and #$0F
        jsr save_delete
        jmp post_result
.endif
.if SAVE_BOOT_MENU
@try_boot:
        lda REQTMP
        and #$10                ; $10 / $11: the boot menu
        beq @bad
        lda REQTMP              ; bit 0 = offer "New game"
        jmp _pm_boot_open       ; pause_menu.c answers when it closes
.endif
@bad:   lda #ERR_FORMAT         ; unrecognized command byte — answer it
                                ; (a silent drop hangs a polling script)
; A = result code.  Always latch into _save_result; when the request
; came through the var mailbox, also deliver it to the res var (hi 0).
post_result:
        sta _save_result
.if SAVELOAD_RES_ADDR <> 0
        ldx VARMB
        beq @no_var
        sta SAVELOAD_RES_ADDR
        lda #0
        sta SAVELOAD_RES_ADDR+1
@no_var:
.endif
        rts
