; verb_dispatch.s — Assembly verb script dispatcher + helpers
; In assembly to save MAIN space.
;
; Exports:
;   _check_pending_sentence() - handle VM doSentence flag
;   _verb_dispatch_clear() - clear verb dispatch state
.export _check_pending_sentence
.export _verb_dispatch_clear
.export _vm_all_slots_inactive
.export _vm_is_dlg_slot_active
.export _vm_kill_room_slots
.export _name_expand_escapes
.export _bundle_get_name
; Slot lookup tables shared with game_change_room.s freeze loop.
.export vd_slot_base_lo, vd_slot_base_hi, vd_bit_masks
.export vd_local_base_lo, vd_local_base_hi
.export _vd_bit_masks           ; C name: bit (N mod 8) lookup, replaces 1u << n
_vd_bit_masks = vd_bit_masks

; VM globals: the game's OWN live sentence globals (game.json "sentence_vars"
; -> game_limits.inc GS_SENT_*; MI1 Var[107..109]; 0 = none, and the writes
; in @write_sentence_locals are assembled out).
.include "game_limits.inc"
SENTENCE_VERB   = GS_SENT_VERB_ADDR         ; active verb
SENTENCE_OBJ1_LO = GS_SENT_OBJ1_ADDR        ; active object1 (lo)
SENTENCE_OBJ1_HI = GS_SENT_OBJ1_ADDR+1      ; active object1 (hi)
SENTENCE_OBJ2_LO = GS_SENT_OBJ2_ADDR        ; active object2 (lo)
SENTENCE_OBJ2_HI = GS_SENT_OBJ2_ADDR+1      ; active object2 (hi)
; doSentence args mailbox — clobber-proof snapshot captured at
; OP_DO_SENTENCE(_ARGS) time (see SENT_MBX_* in romcall.h).  Dispatch reads
; args from here, NOT the live Var[107..109] globals, because SC_023 rewrites
; Var[108] every tick (examining an inventory item then answered "I can't
; reach it": the dispatch saw the hovered object, not the clicked one).
SENT_MBX_VERB    = $19C3
SENT_MBX_OBJ1_LO = $19C4
SENT_MBX_OBJ1_HI = $19C5
SENT_MBX_OBJ2_LO = $19C6
SENT_MBX_OBJ2_HI = $19C7
PENDING_SENTENCE = $CFE7        ; Flag: C should run default verb dispatch
VM_CUTSCENE_ACTIVE = $CFA5     ; Cutscene mode flag
VM_OVERRIDE_ACTIVE = $CFA6     ; Override mode flag
DLG_MODE           = $02DA     ; Dialogue mode (0=inactive)

; VM script base addresses
BUNDLE_RAM      = $0C20         ; room bundle RAM buffer (header at +0)
VM_SCRIPT_BASE  = $CF72         ; vm_script_base (lo/hi)
ROOM_SCRIPTS    = $CF70         ; room_scripts_base (lo/hi)

; ROM call params
PARAM_X_LO      = $CF00         ; param_x low byte
PARAM_X_HI      = $CF01         ; param_x high byte
PARAM_A         = $CF04         ; param_a
PARAM_D         = $CF07         ; func_id

; ZP pointers for indirect addressing (shared with vm_fetch.s)
ZP_PTR_LO       = $F7
ZP_PTR_HI       = $F8

; Constants
VM_FUNC_START         = 3       ; VM ROM function: start room script in slot at offset
BANK_VM               = 17      ; VM ROM bank number
TRAMPOLINE_BANK       = $FB     ; ZP location for bank number

.segment "CODE"

; Sentence script deferred-start mailbox.
; RELOCATED 2026-07-25 from $0308: the old "Safe: rom_copier uses $0300-$033B
; transiently during room load only" claim was wrong — install_rom_blob also
; fires for the IEC save/load and view/mask loaders, and the copied blob BYTES
; PERSIST at $0300+ until something overwrites them.  vm_tick_phase1's
; consumer read the blob byte at +8 as a script id every tick and phantom-
; started that global script (see romcall.h VM_SENTENCE_START_CMD).
SENTENCE_START_CMD    = $19C1   ; 0=none, global script#=pending sentence start
LAST_INIT_SLOT        = $CFDC   ; Set by VM ROM after slot allocation

; ============================================================================
; check_pending_sentence(void)
; If VM_PENDING_SENTENCE flag is set, start the sentence script
; (VAR_SENTENCE_SCRIPT, Global[33], pinned to SC_002 at boot) with
; verb/obj1/obj2 as locals.
; ============================================================================
_check_pending_sentence:
.if GAME_SENTENCE_STACK
        ; ScummVM checkAndRunSentenceScript: nothing starts while an unfrozen
        ; sentence script runs (or one is about to); then the top goes.
        lda PENDING_SENTENCE
        ora SENT_STACK_N
        beq @done
        jsr sentence_busy
        bne @done
        lda PENDING_SENTENCE
        bne @armed
        dec SENT_STACK_N        ; pop the top into the mailbox
        lda SENT_STACK_N
        asl a
        asl a
        adc SENT_STACK_N        ; (C = 0: at most 4 * 4)
        tax
        ldy #0
:       lda SENT_STACK,x
        sta SENT_MBX_VERB,y
        inx
        iny
        cpy #5
        bne :-
        lda #1
        sta PENDING_SENTENCE
        bne @armed              ; always
.else
        lda PENDING_SENTENCE
        bne @armed
.endif
        ; @done sits up here rather than at the tail: the LS-table scan added
        ; below put the tail out of branch range of these three guards.
@done:  rts
@armed:

        ; Defer dispatch while a cutscene or a dialogue is active.
        ; Leave PENDING_SENTENCE set so we retry next frame.
        ;
        ; An armed override is deliberately NOT a reason to defer.  In SCUMM
        ; beginOverride only records an ESC resume point; a bare one (no
        ; surrounding cutscene) is the "timed window the player may act in"
        ; idiom — room 025's LS_204 gives ~20 s to offer the cannibals
        ; something, with the verb script staged in VAR_VERB_SCRIPT.  Deferring
        ; here meant the sentence never dispatched and the offering could never
        ; be made.  The UI-visibility half of the same fix is main_loop.s's
        ; scene_active (an override counts only while the script has also
        ; hidden the cursor); a genuinely non-interactive override keeps the
        ; verbs and inventory off screen, so no sentence gets built there.
.if GAME_DO_SENTENCE_CONTINUES = 0
        lda VM_CUTSCENE_ACTIVE
        bne @done
.endif
        ; (A game with dialect "do_sentence_continues" runs a script-queued
        ; sentence inside a cutscene, as ScummVM's checkAndRunSentenceScript
        ; does -- it has no cutscene test.  MI2 room 60's LS_208 queues its
        ; climb pick-up from inside its own cutscene and then waits for the
        ; hole to empty: deferred, the two waited on each other.
        ; Player clicks cannot queue one there: handle_input drops them.)
        lda DLG_MODE
        bne @done

        ; Clear flag
        lda #0
        sta PENDING_SENTENCE

        ; Pre-set Global[20] AND Global[23] = objectA for downstream scripts.
        ; SCUMM's doSentence chains through SC_002 → SC_003 → startObject
        ; which passes args. SCUMM64 short-circuits this; writing both globals
        ; ensures verb handlers see the arg even when SC_002's multiple
        ; startObject paths race and overwrite G[23] with the wrong object.
        ; G[23] is the OC handler convention (oc.py verb script arg).
        ; G[20] is the called script convention (LS_204 reads it).
        ; Source objA from the mailbox snapshot, not the live global — SC_023
        ; may have zeroed Var[108] since the doSentence was queued.
        lda SENT_MBX_OBJ1_LO
        sta $CC48               ; Global[20] lo
        sta $CC4E               ; Global[23] lo
        lda SENT_MBX_OBJ1_HI
        sta $CC49               ; Global[20] hi
        sta $CC4F               ; Global[23] hi

        ; Check VAR_SENTENCE_SCRIPT (Global[33] at $CC62/$CC63).
        ;
        ; Global[33] holds a SCUMM script NUMBER, exactly as ScummVM's
        ; checkAndRunSentenceScript reads it: 1-199 is a global script,
        ; >= 200 is a script local to WHICHEVER ROOM IS CURRENT when the
        ; sentence dispatches.  That last part is the whole point — see the
        ; note above @ls_scan.
        lda $CC63               ; hi byte
        bne @no_sentence_script ; script numbers are 8-bit; anything else is junk
        lda $CC62               ; lo byte
        beq @no_sentence_script ; Global[33] == 0 → no sentence script
        cmp #200
        bcs @room_sentence      ; >= 200 → room-local script
        ; --- Global sentence script path ---
        ; Set deferred sentence start for vm_tick_phase1
        sta SENTENCE_START_CMD  ; script number (lo byte, hi is 0 for globals)
        rts

@room_sentence:
        ; --- Room sentence script path ---
        ; Resolve the script NUMBER against the CURRENT room's LS table, here,
        ; at dispatch time.
        ;
        ; This used to be a build-time bytecode offset carried in the top 15
        ; bits of Global[33] (`offset | 0x8000`, baked by tools/convert/scumm2mi64).
        ; An offset is only meaningful in the room it was baked for, and
        ; Global[33] is a PERSISTENT SCUMM global: room 72's entry script sets
        ; VAR_SENTENCE_SCRIPT = 202, whose offset there is 479, and room 77
        ; then ran offset 479 of ITS OWN bundle — 34 bytes into LS_205's
        ; infinite proximity loop — once per sentence until the slots ran out
        ; and the deck deadlocked.
        ;
        ; Bundle LS table: header[40] = entry count, header[41..42] = table
        ; offset from the bundle base, entries are 3 B {script_num, off_lo,
        ; off_hi}.  Same layout vm_start_local_nested_impl walks for Var[32].
        ldx BUNDLE_RAM + 40     ; ls_count
        beq @no_sentence_script ; room has no local scripts at all
        clc
        lda BUNDLE_RAM + 41
        adc #<BUNDLE_RAM
        sta ZP_PTR_LO
        lda BUNDLE_RAM + 42
        adc #>BUNDLE_RAM
        sta ZP_PTR_HI
@ls_scan:
        ldy #0
        lda (ZP_PTR_LO),y
        cmp $CC62               ; wanted script number
        beq @ls_found
        clc
        lda ZP_PTR_LO
        adc #3
        sta ZP_PTR_LO
        bcc :+
        inc ZP_PTR_HI
:       dex
        bne @ls_scan
        ; Not in this room.  ScummVM would fail to load the resource and run
        ; nothing; dropping the sentence is the same outcome and, unlike the
        ; old code, is not a jump into whatever bytecode happens to live at
        ; that offset.
        rts

@ls_found:
        lda ROOM_SCRIPTS
        sta VM_SCRIPT_BASE
        lda ROOM_SCRIPTS+1
        sta VM_SCRIPT_BASE+1

        ; PARAM_A is the new slot's INIT_SCRIPT_ID (vm_start_impl).  Passing
        ; the real number is what makes the instance killable by
        ; stopScript(VAR_SENTENCE_SCRIPT) and visible to waitForSentence's
        ; is-running poll; the old offset path allocated with id 0, so
        ; neither could ever match it and every dispatch leaked a slot.
        lda $CC62
        sta PARAM_A
        ldy #1
        lda (ZP_PTR_LO),y
        sta PARAM_X_LO          ; offset lo
        iny
        lda (ZP_PTR_LO),y
        sta PARAM_X_HI          ; offset hi
        lda #VM_FUNC_START
        sta PARAM_D
        lda #BANK_VM
        sta TRAMPOLINE_BANK
        jsr $0200               ; ROM trampoline — starts room script

        ; Set locals on the newly started slot
        jmp @write_sentence_locals

@no_sentence_script:
        ; Reached when Global[33] is 0, holds something that is not a valid
        ; script number, or names a room-local script the CURRENT room does
        ; not have.  The sentence is dropped.  (Global[33] is pinned to the
        ; game's sentence script at boot, so the first two should not happen.)
        rts

; Write sentence args (verb, obj1, obj2) to the newly started slot's locals.
; Uses LAST_INIT_SLOT to find which slot was allocated by the VM start function.
@write_sentence_locals:
        ldx LAST_INIT_SLOT
        lda vd_local_base_lo,x
        sta ZP_PTR_LO
        lda vd_local_base_hi,x
        sta ZP_PTR_HI
        ; Args come from the mailbox snapshot (SENT_MBX_*), not the live
        ; Var[107..109] globals — SC_023 may have clobbered Var[108] since the
        ; doSentence was queued.
        ; Local[0] = verb (u8, hi=0)
        lda SENT_MBX_VERB
        ldy #0
        sta (ZP_PTR_LO),y
        iny
        lda #0
        sta (ZP_PTR_LO),y
        ; Local[1] = objectA (u16)
        lda SENT_MBX_OBJ1_LO
        ldy #2
        sta (ZP_PTR_LO),y
        lda SENT_MBX_OBJ1_HI
        iny
        sta (ZP_PTR_LO),y
        ; Local[2] = objectB (u16)
        lda SENT_MBX_OBJ2_LO
        ldy #4
        sta (ZP_PTR_LO),y
        lda SENT_MBX_OBJ2_HI
        iny
        sta (ZP_PTR_LO),y
        ; Reset Var[107..110] to defaults now that they've been captured into
        ; the dispatched slot's locals.  ScummVM does this via SC_011 after
        ; every doSentence; SCUMM64's SC_002 only routes through SC_011 on a
        ; subset of paths ($00FF) — the common $0384 STARTOBJ_V exit jumps
        ; straight to SC_012 (verb-display update) and leaves Var[107..110]
        ; pinned to the verb/object that just dispatched.  Without this
        ; cleanup the next scene-click re-fires the same verb (user-visible
        ; as "open door then walk-to door does nothing" — the second click
        ; sees stale Var[107]=OPEN and re-runs the OPEN handler instead of
        ; WALKTO's LDROOM).  Var[107] reset to Var[111] (post-action default
        ; verb, normally WALKTO=10, mirrors SC_011's STG G[107] = G[111]);
        ; Var[108..110] cleared.  Which globals: game.json "sentence_vars"
        ; (a null slot assembles its write out) — same block as the
        ; global-sentence path in vm_tick_phase1.s.
.if GS_SENT_DEFAULT_VERB_ADDR
        lda GS_SENT_DEFAULT_VERB_ADDR   ; default verb lo
        sta SENTENCE_VERB
        lda GS_SENT_DEFAULT_VERB_ADDR+1 ; default verb hi
        sta SENTENCE_VERB+1
.endif
        lda #0
.if GS_SENT_OBJ1_ADDR
        sta SENTENCE_OBJ1_LO
        sta SENTENCE_OBJ1_HI
        sta SENTENCE_OBJ2_LO
        sta SENTENCE_OBJ2_HI
.endif
.if GS_SENT_AWAITING_ADDR
        sta GS_SENT_AWAITING_ADDR       ; awaiting-second-object flag
        sta GS_SENT_AWAITING_ADDR+1
.endif
.if GS_SENT_REMEMBERED_VERB_ADDR
        sta GS_SENT_REMEMBERED_VERB_ADDR     ; remembered verb
        sta GS_SENT_REMEMBERED_VERB_ADDR+1
.endif
        rts

; ============================================================================
; verb_dispatch_clear(void)
; Clear verb dispatch state. Called during room change and game init.
; Global[24] = 4 (SC_004) and Global[33] = 2 (SC_002) are pinned for the
; whole game — they're seeded once at boot and never reset here.
; ============================================================================
_verb_dispatch_clear:
        lda #0
        sta PENDING_SENTENCE
        sta SENTENCE_START_CMD
.if GAME_SENTENCE_STACK
        sta SENT_STACK_N
.endif
        rts

.if GAME_SENTENCE_STACK
; Z=0: the sentence script (VAR_SENTENCE_SCRIPT, $CC62) is starting or runs
; unfrozen in some slot.
sentence_busy:
        lda SENTENCE_START_CMD
        bne @r
        ldx #15                 ; 16 VM slots
@l:     lda SCRIPT_ID_TABLE,x
        cmp $CC62
        bne @n
        lda vd_slot_base_lo,x
        sta ZP_PTR_LO
        lda vd_slot_base_hi,x
        sta ZP_PTR_HI
        ldy #2                  ; STATE: 0 free, bit 7 frozen
        lda (ZP_PTR_LO),y
        beq @n
        bpl @r                  ; running: A nonzero
@n:     dex
        bpl @l
        lda #0
@r:     rts
.endif

; ============================================================================
; vm_is_dlg_slot_active(void) -> u8
; Returns 1 if the dialogue owner slot (at $1DAB) is still active (state != 0).
; Returns 0 if the slot is inactive or no owner is set ($FF).
; Used by game loop to detect when the dialogue script has ended.
; ============================================================================
DLG_OWNER_SLOT = $1DAC

_vm_is_dlg_slot_active:
        lda DLG_OWNER_SLOT
        cmp #$FF
        beq @dlg_slot_inactive  ; no owner set
        cmp #16
        bcs @dlg_slot_inactive  ; invalid slot index
        tax
        lda vd_slot_base_lo,x
        sta ZP_PTR_LO
        lda vd_slot_base_hi,x
        sta ZP_PTR_HI
        ldy #2                  ; STATE offset
        lda (ZP_PTR_LO),y
        beq @dlg_slot_inactive  ; state == 0 -> INACTIVE
        lda #1
        ldx #0
        rts
@dlg_slot_inactive:
        lda #0
        ldx #0
        rts

; ============================================================================
; vm_all_slots_inactive(void) -> u8
; Returns 1 if all 8 slots have STATE=INACTIVE(0). Returns 0 otherwise.
; Used to clear stuck cutscene/override flags.
; ============================================================================
_vm_all_slots_inactive:
        ldx #0
@ai_loop:
        lda vd_slot_base_lo,x
        sta ZP_PTR_LO
        lda vd_slot_base_hi,x
        sta ZP_PTR_HI
        ldy #2
        lda (ZP_PTR_LO),y      ; STATE
        bne @ai_not_all         ; any non-zero → not all inactive
        inx
        cpx #16
        bne @ai_loop
        lda #1
        ldx #0
        rts
@ai_not_all:
        lda #0
        ldx #0
        rts

; =============================================================================
; vm_kill_room_slots(void)
; Selectively clears VM slots on room change: kills room-local slots, preserves
; global script slots. Matches SCUMM killScriptsAndResources() which preserves
; WIO_GLOBAL scripts.
;
; "Global script" = bytecode lives in a global-script bank (GSCRIPT_FIRST_BANK
; through GSCRIPT_FIRST_BANK + GSCRIPT_NUM_BANKS - 1, currently 34..40). Any
; other non-zero bank is a room bundle (current room or a stale prior room),
; so the slot is room-local — kill it.
;
; This routine deliberately uses BANK (not VM_SLOT_FREEZE_PROOF_MASK) to
; decide kill-vs-preserve.  The mask is correct for freeze-resistance (it
; covers both true globals AND F-flag locals per SCUMM semantics), but
; "freeze-resistant" and "survives-room-change" are distinct concerns.
; SCUMM kills F-flag locals on room change like any other local — only
; globals genuinely persist.  Bank distinguishes them: bank in [34..40]
; = lives in cart's global-script ROM = true global = preserve; anything
; else = room-local = kill.  An old version of this routine relied on
; the mask alone and leaked stale slots across rooms; the bank-based
; check is the durable fix.
; =============================================================================
VM_SLOT_FREEZE_PROOF_MASK    = $1DAD     ; LO: slots 0-7
VM_SLOT_FREEZE_PROOF_MASK_HI = $1698     ; HI: slots 8-15 (F2′ split)
SCRIPT_ID_TABLE     = $1688     ; 16 bytes: script_id per slot.  Relocated
                                ; from $CB10 in F2′ (2026-05-14) — old
                                ; home in $C9C8-$CB1F was in mh_copy20's
                                ; write zone.  See vm_slot_helpers.s.

ROOM_SCRIPT_BANK = $CFE3
GSCRIPT_FIRST_BANK = 34

; Object verb scripts all carry sid 0, so the `beq → kill` above reaped every
; one of them on every room change — including a script that had ARMED AN
; OVERRIDE and was waiting to be clicked away.  That is MI1's closeup idiom:
;
;   cutscene(); loadRoom(84); beginOverride -> restore; poll; endCutscene
;
; used identically by SC_120's map (room 63) and by object 91's recipe (room
; 84).  The map works because SC_120 is a global (sid 120, preserved); the
; recipe strands the player because its owner is an OBJECT script — killed
; here, and the kill below also clears CUTSCENE_PTR, disarming the override,
; so the click has nothing to fire.
;
; ScummVM (script.cpp killScriptsAndResources) kills WIO_ROOM / WIO_FLOBJECT /
; WIO_LOCAL and PRESERVES WIO_INVENTORY.  The recipe is in the ego's
; inventory, which is exactly why the original returns.  SCUMM64 has no per-slot
; `where`, so obj_class.s stamps SID_INV_OBJECT into this table right after a
; successful object dispatch when the object is inventory-owned, and we
; preserve that here.  See romcall.h VM_SID_INV_OBJECT.
SID_INV_OBJECT     = $FF        ; keep in sync with romcall.h VM_SID_INV_OBJECT

_vm_kill_room_slots:
        ldx #0
@krs_loop:
        ; Load slot base
        lda vd_slot_base_lo,x
        sta ZP_PTR_LO
        lda vd_slot_base_hi,x
        sta ZP_PTR_HI

        ; Decide preserve-vs-kill on SCRIPT_ID, not the bank byte.  A global
        ; parked in a CF-page slot (0-3, $CF31-$CF4C) can have its bank byte
        ; clobbered by the room-load ROM-call burst BEFORE this runs; the old
        ; bank check then wrongly reaped it — the SC_116 closeup-return tail
        ; (Elaine exits, the mumbling, "I really wish I knew how to talk to
        ; women") vanished because slot 0's bank was garbage at kill time.  The
        ; script_id is NOT clobbered (different memory region) and is the script
        ; identity anyway (and gscripts span more banks than the old 34-40
        ; test allowed).  Global script ids are < 200, room-local ids are
        ; >= 200 (see vm_rom.c).
        lda SCRIPT_ID_TABLE,x
        beq @krs_kill           ; sid=0 → empty slot / object script, kill
        cmp #SID_INV_OBJECT
        bne @krs_notinv
        ; Inventory object script (see the SID_INV_OBJECT note above) —
        ; preserve, but ONLY while the slot is still live.  A finished probe
        ; (SC_023 fires startObject(obj,90) on every inventory hover) leaves
        ; the sentinel behind on an INACTIVE slot; preserving that would skip
        ; the core + CUTSCENE_PTR clear below and leave a stale override for
        ; vm_abort_cutscene_apply to trip over.
        ldy #2                  ; SLOT_OFF_STATE
        lda (ZP_PTR_LO),y
        beq @krs_kill           ; inactive → stale sentinel, clear it out
        jmp @krs_next           ; live → survives the room change
@krs_notinv:
        cmp #200
        bcs @krs_kill           ; sid >= 200 → room-local, kill
        jmp @krs_next           ; sid in [1..199] → global, preserve

@krs_kill:
        ; Room-local or streaming slot: clear 7-byte slot core
        lda #0
        ldy #6
@krs_clear_core:
        sta (ZP_PTR_LO),y
        dey
        bpl @krs_clear_core

        ; Clear ROM offset (2 bytes)
        lda vd_rom_off_lo,x
        sta ZP_PTR_LO
        lda vd_rom_off_hi,x
        sta ZP_PTR_HI
        lda #0
        ldy #1
        sta (ZP_PTR_LO),y
        dey
        sta (ZP_PTR_LO),y

        ; Clear MSG offset (2 bytes)
        lda vd_msg_off_lo,x
        sta ZP_PTR_LO
        lda vd_msg_off_hi,x
        sta ZP_PTR_HI
        lda #0
        ldy #1
        sta (ZP_PTR_LO),y
        dey
        sta (ZP_PTR_LO),y

        ; Clear low-half locals (idx 0-3, 8 bytes)
        lda vd_local_base_lo,x
        sta ZP_PTR_LO
        lda vd_local_base_hi,x
        sta ZP_PTR_HI
        lda #0
        ldy #7
@krs_clear_locals:
        sta (ZP_PTR_LO),y
        dey
        bpl @krs_clear_locals

        ; Clear high-half locals (idx 4-6, 6 bytes at $3F43 + slot*6)
        lda vd_high_local_base_lo,x
        sta ZP_PTR_LO
        lda vd_high_local_base_hi,x
        sta ZP_PTR_HI
        lda #0
        ldy #5
@krs_clear_locals_hh:
        sta (ZP_PTR_LO),y
        dey
        bpl @krs_clear_locals_hh

        ; Clear script_id
        sta SCRIPT_ID_TABLE,x

        ; Clear stale CUTSCENE_PTR (override resume PC) — a killed slot must
        ; not satisfy vm_abort_cutscene_apply's scan once the slot is re-used
        ; by a later cutscene (table at $1B00/$1B10, see vm_slot_helpers.s).
        sta $1B00,x             ; CUTSCENE_PTR_LO
        sta $1B10,x             ; CUTSCENE_PTR_HI

        ; Clear this slot's bit in VM_SLOT_FREEZE_PROOF_MASK so the next allocation
        ; doesn't inherit a stale "is global" hint. (Without this, a slot whose
        ; mask bit was set for a sentence-script bootstrap or CALL_BG run stays
        ; flipped after the script ends, and the now-cleaned slot gets re-counted
        ; as global by other consumers of the mask.)
        ; F2′ split: dispatch LO/HI on slot index.
        cpx #8
        bcs @krs_gm_hi
        lda vd_bit_masks,x
        eor #$FF
        and VM_SLOT_FREEZE_PROOF_MASK
        sta VM_SLOT_FREEZE_PROOF_MASK
        jmp @krs_gm_done
@krs_gm_hi:
        lda vd_bit_masks,x
        eor #$FF
        and VM_SLOT_FREEZE_PROOF_MASK_HI
        sta VM_SLOT_FREEZE_PROOF_MASK_HI
@krs_gm_done:

        ; If this killed slot had cutscene ownership, decrement cutscene_active.
        ; Matches ScummVM's killScriptsAndResources clearing cutsceneOverride.
        ; F2′: dispatch on slot range to pick OWNER_LO ($1DAE) or OWNER_HI ($DF11).
        cpx #8
        bcs @krs_cut_hi
        lda vd_bit_masks,x
        and $1DAE
        beq @krs_no_cut         ; No cutscene ownership → skip
        lda vd_bit_masks,x
        eor #$FF
        and $1DAE
        sta $1DAE
        jmp @krs_cut_dec
@krs_cut_hi:
        lda vd_bit_masks,x
        and $DF11
        beq @krs_no_cut
        lda vd_bit_masks,x
        eor #$FF
        and $DF11
        sta $DF11
@krs_cut_dec:
        lda $CFA5               ; VM_CUTSCENE_ACTIVE
        beq @krs_no_cut         ; Already 0 → skip
        sec
        sbc #1
        sta $CFA5
@krs_no_cut:

@krs_next:
        inx
        cpx #16
        beq @krs_done
        jmp @krs_loop
@krs_done:

        ; Unfreeze surviving global scripts: clear bit 7 on all STATE bytes.
        ; The freeze was for the old room's cutscene and must not persist
        ; into the new room.  Matches SCUMM's killScriptsAndResources
        ; clearing cutsceneOverride on surviving slots.
        ldx #0
@krs_unfreeze:
        lda vd_slot_base_lo,x
        sta ZP_PTR_LO
        lda vd_slot_base_hi,x
        sta ZP_PTR_HI
        ldy #2                  ; STATE offset
        lda (ZP_PTR_LO),y
        and #$7F                ; clear freeze bit
        sta (ZP_PTR_LO),y
        inx
        cpx #16
        bne @krs_unfreeze

        ; Clear eval stack (shared, always safe to reset)
        ldx #15                 ; 16 bytes: $40AC-$40BB (vm_main_state.s)
        lda #0
@krs_clear_eval:
        sta $40AC,x
        dex
        bpl @krs_clear_eval

        rts

; =============================================================================
; (vm_freeze_non_global removed. The old dialogue flow called it
; before starting SC_014 to silence ambient LS scripts; the new flow doesn't
; need it — the LS caller polls Var[190] inline, SC_014 runs in its own
; global-script slot, and freezing non-global slots conflicts with slot
; allocation since frozen slots retain STATE != 0.)

; =============================================================================
; Lookup tables for slot scanning (matches vm_slot_helpers.s layout)
; =============================================================================
.segment "RODATA"

; Slot structure base addresses (7 bytes each)
; MUST stay byte-for-byte equal to vm_slot_helpers.s::slot_base_*.
; Slots 0-3:  $CF31, $CF38, $CF3F, $CF46
; Slots 4-7:  $4060, $4067, $406E, $4075  (MAIN VMSTATE, was $C800)
; Slots 8-15: $1540 + (i-8)*7  (F2′ relocation; was $C9C8)
vd_slot_base_lo:
        .byte $31, $38, $3F, $46, $60, $67, $6E, $75
        .byte $40, $47, $4E, $55, $5C, $63, $6A, $71
vd_slot_base_hi:
        .byte $CF, $CF, $CF, $CF, $40, $40, $40, $40
        .byte $15, $15, $15, $15, $15, $15, $15, $15

; ROM offset addresses (u16 each)
; Slots 0-3:  $0265, $0267, $0269, $026B
; Slots 4-7:  $409C, $409E, $40A0, $40A2
; Slots 8-15: $15E8 + (i-8)*2  (F2′ relocation, was $CA70)
vd_rom_off_lo:
        .byte $65, $67, $69, $6B, $9C, $9E, $A0, $A2
        .byte $E8, $EA, $EC, $EE, $F0, $F2, $F4, $F6
vd_rom_off_hi:
        .byte $02, $02, $02, $02, $40, $40, $40, $40
        .byte $15, $15, $15, $15, $15, $15, $15, $15

; Message offset addresses (u16 each)
; Slots 0-3:  $1DA0, $1DA2, $1DA4, $1DA6 (relocated from $0304 to avoid rom_copier)
; Slots 4-7:  $40A4, $40A6, $40A8, $40AA
; Slots 8-15: $15F8 + (i-8)*2  (F2′ relocation, was $CA80)
vd_msg_off_lo:
        .byte $A0, $A2, $A4, $A6, $A4, $A6, $A8, $AA
        .byte $F8, $FA, $FC, $FE, $00, $02, $04, $06
vd_msg_off_hi:
        .byte $1D, $1D, $1D, $1D, $40, $40, $40, $40
        .byte $15, $15, $15, $15, $16, $16, $16, $16

; Low-half (IDX 0-3) local base: 8 bytes per slot (4 locals x 2 bytes)
; Slots 0-3:  $023A, $0242, $024A, $0252
; Slots 4-7:  $407C, $4084, $408C, $4094
; Slots 8-15: $1578 + (i-8)*8  (F2′ relocation, was $CA00)
.include "vm_local_tables.inc"
        VM_LOCAL_LO_TABLES vd_local_base_lo, vd_local_base_hi

; High-half (IDX 4-6) local base: stride 6
; Slots 0-3:  $3F43, $3F49, $3F4F, $3F55
; Slots 4-7:  $3F5B, $3F61, $3F67, $3F6D
; Slots 8-15: $15B8 + (i-8)*6  (F2′ relocation, was $CA40)
        VM_LOCAL_HI_TABLES vd_high_local_base_lo, vd_high_local_base_hi

; Bitmask lookup: bit (N mod 8) for slot N.  Both halves carry $01..$80.
; Mirrors vm_slot_helpers.s::bit_masks (see that file for history).
; Callers dispatch on slot index to pick the LO or HI mask byte.
vd_bit_masks:
        .byte $01, $02, $04, $08, $10, $20, $40, $80
        .byte $01, $02, $04, $08, $10, $20, $40, $80


; ============================================================================
; name_expand_escapes(const char* src) -> const char*
; Generic dynamic-name expansion (no game knowledge): scans src for the
; text pipeline's 0x01 <var_idx> escape (same convention the converter
; emits in messages and the bmptext substitution path expands).  No
; escape → returns src unchanged.  Otherwise copies src to OBJ_NAME_BUF
; ($03C0), replacing each escape with the decimal digits of SCUMM
; Global[var_idx] (0..999, leading zeros suppressed, lone 0 rendered).
; src may itself be $03C0 (the name-bank and override lookups build
; there), so raw bytes are staged through the $0340 NAME_DATA_BUF scratch
; (free between name lookups) before expanding.
; Uses $F7/$F8 (src ptr), $FB/$FC (value), $22/$23 (flag, src idx) —
; the same scratch set as bundle_get_name below.
; ============================================================================
.segment "CODE"

FMT_BUF   = $03C0               ; OBJ_NAME_BUF (31 chars + NUL)
NAME_DATA_BUF = $0340           ; staging scratch (same use as romcall.c)
FMT_MAX   = 31
GLOBALS_BASE = $CC20            ; SCUMM globals (16-bit lo/hi pairs)

_name_expand_escapes:
        sta $F7
        stx $F8
        cpx #0                  ; NULL → return unchanged
        beq @ret_src
        ; --- scan for 0x01 ---
        ldy #0
@scan:  lda ($F7),y
        beq @ret_src            ; terminator, no escape
        cmp #$01
        beq @found
        iny
        cpy #FMT_MAX
        bne @scan
@ret_src:
        lda $F7                 ; return src unchanged
        ldx $F8
        rts
@found:
        ; --- stage raw bytes src -> $0340 (incl. terminator) ---
        ldy #0
@stage: lda ($F7),y
        sta NAME_DATA_BUF,y
        beq @staged
        iny
        cpy #FMT_MAX
        bne @stage
        lda #0
        sta NAME_DATA_BUF,y
@staged:
        ; --- expand $0340 -> $03C0 ---
        ldx #0                  ; src index
        ldy #0                  ; dst index
@xloop: lda NAME_DATA_BUF,x
        bne :+
        jmp @done               ; terminator (branch out of range)
:       cmp #$01
        beq @esc
        sta FMT_BUF,y
        inx
        iny
        cpy #FMT_MAX
        bne @xloop
        beq @done               ; dst full → truncate

@esc:   cpy #FMT_MAX-3          ; room for up to 3 digits?
        bcs @done               ; no → truncate at the escape
        inx
        lda NAME_DATA_BUF,x         ; var_idx
        inx
        stx $23                 ; save src index across digit emit
        ; Global[var_idx] → $FB/$FC  (index = var*2, may cross a page)
        asl                     ; A = var*2 lo, C = bit 8
        tax
        bcs @hi_half
        lda GLOBALS_BASE,x
        sta $FB
        lda GLOBALS_BASE+1,x
        sta $FC
        bcc @conv               ; always (carry clear)
@hi_half:
        lda GLOBALS_BASE+256,x
        sta $FB
        lda GLOBALS_BASE+257,x
        sta $FC
@conv:
        lda #0
        sta $22                 ; digit-emitted flag
        ; --- hundreds (16-bit repeated subtract; values < 1000) ---
        ldx #0
@hund:  lda $FB
        sec
        sbc #100
        pha                     ; save result lo
        lda $FC
        sbc #0
        bcc @hund_done          ; went negative, undo
        sta $FC
        pla
        sta $FB
        inx
        bne @hund               ; always
@hund_done:
        pla                     ; discard partial subtract
        txa
        beq @tens
        ora #$30
        sta FMT_BUF,y
        iny
        inc $22
@tens:  ; --- tens (value now in $FB, < 100) ---
        ldx #0
        lda $FB
@ten:   cmp #10
        bcc @ten_done
        sbc #10                 ; carry already set from cmp
        inx
        bne @ten                ; always
@ten_done:
        sta $FB                 ; ones remainder
        txa
        bne @emit_ten
        ldx $22
        beq @ones               ; nothing emitted yet → suppress zero
@emit_ten:
        ora #$30
        sta FMT_BUF,y
        iny
@ones:  lda $FB
        ora #$30
        sta FMT_BUF,y
        iny
        ; --- resume copy after the 2-byte escape ---
        ldx $23
        cpy #FMT_MAX
        beq @done
        jmp @xloop              ; back-branch out of range
@done:  lda #0
        sta FMT_BUF,y           ; terminate
        lda #<FMT_BUF
        ldx #>FMT_BUF
        rts

; ============================================================================
; bundle_get_name(u16 obj_id) -> const char*
; Scan the name table in bundle RAM ($0C20) for a room object name.
; Name table offset is at header bytes 33-34 ($0C20+33 = $0C41).
; Format: [count:u8] [obj_id_lo, obj_id_hi, name\0] × count
; Returns pointer to PETSCII name string, or NULL if not found.
; __fastcall__: A=obj_id_lo, X=obj_id_hi
; Uses ZP $22-$23 (safe BASIC workspace) for saved obj_id.
; Uses ZP $F7-$F8 (ZP_PTR) for name table pointer.
; ============================================================================
_bundle_get_name:
        sta $22                 ; save obj_id lo
        stx $23                 ; save obj_id hi
        ; Read name_table_offset from header ($0C20 + 33 = $0C41)
        lda $0C42               ; offset hi
        sta $F8
        lda $0C41               ; offset lo
        ora $F8
        beq @bg_null            ; offset == 0: no name table
        ; ptr = $0C20 + offset
        lda $0C41
        clc
        adc #$20
        sta $F7
        lda $F8
        adc #$0C
        sta $F8
        ; Read count
        ldy #0
        lda ($F7),y
        beq @bg_null
        tax                     ; X = entry count
        ; Advance past count byte
        inc $F7
        bne @bg_loop
        inc $F8
@bg_loop:
        ; Compare obj_id
        ldy #0
        lda ($F7),y
        cmp $22
        bne @bg_skip
        iny
        lda ($F7),y
        cmp $23
        beq @bg_found
@bg_skip:
        ; Skip obj_id (2 bytes) + null-terminated name string
        ldy #2
@bg_skstr:
        lda ($F7),y
        beq @bg_endstr
        iny
        bne @bg_skstr
@bg_endstr:
        iny                     ; skip null terminator
        ; Advance $F7/$F8 by Y
        tya
        clc
        adc $F7
        sta $F7
        bcc @bg_nc
        inc $F8
@bg_nc: dex
        bne @bg_loop
@bg_null:
        lda #0
        tax
        rts
@bg_found:
        ; Return pointer to name string (current ptr + 2)
        lda $F7
        clc
        adc #2
        pha
        lda $F8
        adc #0
        tax                     ; X = hi
        pla                     ; A = lo
        rts

