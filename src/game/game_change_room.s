; =============================================================================
; game_change_room.s — Assembly rewrite of game_change_room()
;
; Hand-tuned 6502 replacement for the cc65-compiled C function.
; Eliminates ~78 runtime helper JSRs, saving ~700 bytes of CODE.
;
; C signature: void game_change_room(u8 room_id, int spawn_x, int spawn_y)
; cc65 calling convention: spawn_y in A:X, spawn_x+room_id on software stack
; =============================================================================

.export _game_change_room

; --- Function imports ---
.import _bmptext_clear, _bmptext_restored_flag, _obj_clear_all_untouchable, _vm_kill_room_slots
.import _npc_seed_room_slots
.import _talk_anim_actor        ; game/sprite_rom.s (talk posts, M3)
.import apos_wb_both            ; game/actor_pos.s (HICODE)
.import _obj_seed_untouchable
.import _lookup_room_bank          ; game/obj_class.s: 0 = room not on this cart
.import _view_hold                ; game/game.c: display held off (SECTION C.6)
.import _rom_persist_inject
.import _rom_objbits_exit, _rom_objbits_seed     ; rom/romcall_asm.s -> Bank 18 rom/objbits_rom.s (.if OBJBITS_BYTES)
.import _vm_is_dlg_slot_active
.import vd_slot_base_lo, vd_slot_base_hi, vd_bit_masks
.import _rom_vm_run_exit_slot
.import _apply_pending_setobjname   ; game/setobjname.s (main loop's rename apply)
.import _rom_vm_start_global_script_nested   ; room hooks (M3.4)
.import _verb_dispatch_clear, _load_room_bundle
.import _load_wide_view, _load_view, _load_wide_mask, _mask_load_view
.import _wide_mask_slice_off
.import _rom_reinstall_refill, _rom_mask_load_wide
.import _rom_vm_start_script, _rom_vm_tick
.import _process_pending_setstate, _drain_putact_queue, _obj_get_state_val
.import _drain_putact_and_put
.import _get_room_info
.import _ui_draw, _ui_clear_area, _ui_update_sentence
.import _ui_cmd_visible, _ui_restore_delay
.import _set_sprite_pos, _game_to_sprite_x, _game_to_sprite_y

; --- Variable imports ---
.import _walking, _current_room, _room_fullscreen, _room_width
.import _anim_state            ; game.c planted player state, [0] = room tag
.import _room_y_max
.import _objimg_draw_room, _objimg_draw_live, _objimg_draw_dirty, _anim_tick
.import _actor_x, _actor_y, _view_bgcolor
.import _prev_cutscene_active
; (Session F retired _hovered_object/_hovered_name/_hovered_obj_id —
; SC_023 owns hover state in Var[180].)
.import _actor_obj_map_count, _actor_obj_map_data
.import _prev_room_loaded

; --- cc65 runtime imports ---
.import pushax, pusha, shrax3
.import _rom_walk_adjust_pos            ; adjustXYToBeInBox + setBox (romcall_asm.s)
.import _actor_ignores_boxes            ; ScummVM Actor::_ignoreBoxes (game.c)

; _ego_adjust_pos is SCUMM64's Actor::adjustActorPos, in asm to save HICODE
; space; drain_putact.s imports it for the o5_putActor path.
.export _ego_adjust_pos
.importzp sp, ptr1

; =============================================================================
; Fixed address constants
; =============================================================================

VIC_SPR_ENABLE  = $D015
SPRITE_BASE     = $0800
BUNDLE_RAM_BUF  = $0C20

; NPC position state ($0C00-$0C16)
NPC1_X       = $0C00    ; lo/hi
NPC1_Y       = $0C02
NPC2_X       = $0C04
NPC2_Y       = $0C06
NPC1_TGT_X   = $0C08
NPC1_TGT_Y   = $0C0A
NPC2_TGT_X   = $0C0C
NPC2_TGT_Y   = $0C0E
NPC1_WALKING  = $0C10
NPC2_WALKING  = $0C11
NPC_SLOT0_OBJ = $1DF0   ; lo/hi (relocated, see drain_putact.s header)
NPC_SLOT1_OBJ = $1DF2   ; lo/hi
NPC_MASK_FORCE = $0C16

; VM / engine state (fixed addresses)
WALK_ACTIVE         = $CF74
WS_CURRENT_BOX      = $CF7D    ; ego's _walkbox (gfx/walkbox_asm.s)
VM_BLANK_SCREEN     = $0332
VM_SCRIPT_BASE_LO   = $CF72
VM_SCRIPT_BASE_HI   = $CF73
VM_ROOM_SCRIPTS_LO   = $CF70
VM_ROOM_SCRIPTS_HI   = $CF71
GSCRIPT_FETCH_INVAL  = $026E
ROOM_SCRIPT_BANK     = $CFE3
ROOM_SCRIPT_HI       = $CFE4
ROOM_SCRIPT_LO       = $CFE5
PUTACT_QUEUE_COUNT   = $DF7A    ; EF cart RAM (relocated 2026-08-16 — romcall.h)
EXT2_CNT             = $0BEF    ; EXT2 side-table count (id>=MAX_OBJECTS anims; hand-synced conv_set_state.s)
VM_PENDING_WALK      = $CF65
VM_PENDING_WALKOBJ   = $CEF8    ; lo, hi=+1 (relocated 2026-05-09 — see romcall.h history)
VM_STARTOBJ_DONE  = $CFAA
VM_PENDING_SETOBJNAME = $19BF  ; relocated 2026-07-25 from $0300 (see romcall.h)
VM_DIALOGUE_CMD      = $CF8D
VM_GLOBAL_193_LO     = GS_VERB_MAILBOX_ADDR     ; game_limits.inc (global_space.verb_mailbox; MI1 Var[193])
VM_GLOBAL_193_HI     = GS_VERB_MAILBOX_ADDR + 1
VM_CUTSCENE_ACTIVE   = $CFA5
VM_CUTSCENE_CNT      = $CFA6
VM_SKIP_REQUESTED    = $CFA9    ; (renamed from misleading VM_CUTSCENE_THING — this is the cutscene-skip-requested flag, not WALKOBJ_HI which used to alias here pre-relocation)
VM_CUTSCENE_OWNER    = $1DAE     ; LO byte: slots 0-7 (F2′)
VM_CUTSCENE_OWNER_HI = $DF11     ; HI byte: slots 8-15 (F2′)
VM_NPC0_WALK_ACTIVE  = $02D6
VM_NPC1_WALK_ACTIVE  = $02D7
NPC_SLOT0_ACTOR      = $02D8
NPC_SLOT1_ACTOR      = $02D9
VM_PENDING_ROOM      = $CF60
VM_PENDING_MSG       = $CF6A      ; $FF = no message pending
; Set by OP_LDROOM in vm_rom.c (kept in sync with romcall.h
; VM_LDROOM_PRESERVE_ACTORS) so the script-driven o5_loadRoom path can
; preserve actor _room fields the way real SCUMM does. Cleared by us
; after consumption so the next room change defaults to auto-tracking.
; VM_LDROOM_SAVED_EGO_ROOM holds the snapshot of $1CD1 captured by
; OP_LDROOM before the bundle copier clobbers $1CD0-$1CDF.
; Addresses match romcall.h.  Must stay clear of bmpactor_rom.c's
; bundle-parse temps in $CFD0-$CFE8.
VM_LDROOM_PRESERVE_ACTORS = $CEFA   ; moved off $CFFA 2026-06-12 (aliased VM_PRINT_AT_ROW)
VM_LDROOM_SAVED_EGO_ROOM  = $CEFB   ; moved off $CFFB (aliased VM_PRINT_AT_COLOR)

; Spawn-at-obj-after-entry-script: PARAM_SX=$FFFE in the LDROOM opcode
; means "look up obj N's runtime walk_x/walk_y after the new room's
; entry script runs, then putActor ego there".  Mirrors ScummVM's
; o5_loadRoomWithEgo (script_v5.cpp), which calls getObjectXYPos(obj)
; *after* startScene() — so drawObject relocations applied by the
; entry script are visible.  Required for metarooms (e.g. forest
; pseudo-rooms 201..220) where the object the player clicked-into has
; been moved by drawObject.  VM_PENDING_EGO_OBJ_LO/HI live in the
; $0281-$028E low-RAM block freed by the name_helper relocation;
; $028B-$028C are not used by drawObject (which uses $0281-$028A).
EGO_POSITIONED            = $CEF6   ; romcall.h: ScummVM _egoPositioned
VM_PENDING_EGO_OBJ_LO     = $028B
VM_PENDING_EGO_OBJ_HI     = $028C
; Bit 6 of VM_PENDING_EGO_OBJ_HI is the "walk-to armed" flag (see the
; sentinel block below); this mask recovers the object id's hi byte.
EGO_OBJ_ID_HI_MASK        = $BF

; Per-actor room table (mirror of ScummVM's Actor::_room).
; [0] = mirror of _current_room (also "actor 0", which is unused);
; [1..15] = per-actor _room. Read by OP_FOLLOWCAM in vm_rom.c to detect
; "followed actor lives in a different room" — the trigger ScummVM uses to
; call startScene() inside setCameraFollows().
;
; RELOCATED $1CD0 -> $CEE6 on 2026-09-09, out of every loader scratch window,
; so the entries can PERSIST across a room change the way ScummVM's do.  It
; used to sit inside the 17-page bundle-copier window ($0C20-$1D1F), which is
; why every room change re-seeded it; streaming shrank that window to 8 pages
; ($0C20-$141F) long ago and nobody revisited the re-seed.  Measured on
; hardware before the move: with the wipe disabled, entries [12..15] (which no
; MI1 script writes) survived 14 room loads across fullscreen, wide and
; ordinary rooms untouched.  Page $CE is RAM in every $01 configuration, so bank-17 code
; can still read it with the cart mapped.
ACTOR_ROOM_TABLE     = $CEE6
ACTOR_CHORE          = $FA20    ; [16] romcall.h ACTOR_CHORE_BASE (under KERNAL)
ACTOR_CHORE_NONE     = $FF
ACTOR_CHORE_SER      = $FA30    ; [16] romcall.h ACTOR_CHORE_SER_BASE: CHORE_SERIAL of the post
VM_ROOMCHG_SERIAL    = $416D    ; CHORE_SERIAL when this change was queued (romcall.h)
ACTOR_FACING         = $FA40    ; [16] romcall.h ACTOR_FACING_BASE ($FF = none)
EGO_ELEVATION_LO     = $19AC     ; ScummVM Actor::_elevation (ego) — romcall.h
EGO_ELEVATION_HI     = $19AD
VM_GETSTATE_RESULT   = $02F6
VM_GETSTATE_OBJ_LO   = $02F4
VM_GETSTATE_OBJ_HI   = $02F5
ROOM_ENTRY_SCRIPT_LO  = $CF6C
ROOM_ENTRY_SCRIPT_HI  = $CF6D
ROOM_EXIT_SCRIPT_LO   = $CF6E
ROOM_EXIT_SCRIPT_HI   = $CF6F
SCROLL_ENABLED       = $CFED
SCROLL_X_LO          = $CFEA
SCROLL_X_HI          = $CFEB
SCROLL_RESULT2       = $CF09

; Camera state
VM_CAMERA_PANNING    = $025C
VM_CAMERA_MIN_X_LO   = $025D
VM_CAMERA_MIN_X_HI   = $025E
VM_CAMERA_MAX_X_LO   = $025F
VM_CAMERA_MAX_X_HI   = $0260
VM_CAMERA_FOLLOW     = $0261
VM_PENDING_SETCAMERA = $0262
VM_CAMERA_MOVING     = $416E    ; VMSTATE follow-camera latch (romcall.h)
VM_CAMERA_BUSY       = $4170    ; VMSTATE WAIT_CAMERA flag

; Cutscene freeze state
VM_SLOT_FREEZE_PROOF_MASK    = $1DAD     ; LO: slots 0-7
VM_SLOT_FREEZE_PROOF_MASK_HI = $1698     ; HI: slots 8-15 (F2′ split)
FREEZE_TEMP          = $CF57       ; LO byte (slots 0-7) under F2′
FREEZE_TEMP_HI       = $DF12       ; HI byte (slots 8-15) under F2′; EF cart RAM next to
                                   ; VM_CUTSCENE_OWNER_HI.  Was $CB21, inside the wide-mask
                                   ; write zone $C002-$CB41 (plan_mask_rolling_buffer M0b)
FREEZE_BANK_TEMP     = $CF56
; Bump this in lockstep with VM_NUM_SLOTS in rom/romcall.h when the slot
; count grows.
VM_NUM_SLOTS_FREEZE  = 16

; Walkbox lock flags
WALKBOX_FLAGS        = $186E
WALKBOX_FLAGS_SIZE   = 64

; Bundle header offsets
BH_VERSION     = 4
BH_VERB_LO     = 35
BH_VERB_HI     = 36
BH_AOMCOUNT    = 37
BH_AOMOFF_LO   = 38
BH_AOMOFF_HI   = 39

; Spawn-fallback positions come from game.json via the generated
; game_limits.inc (GAME_SPAWN_TABLE macro) — see spawn_table below.
.include "game_limits.inc"
.include "ego_bound.inc"        ; EGO_*: the actor the ego object represents
.if GAME_EGO_DYNAMIC
.import cam_follow_x, cam_x      ; game/cam_gate.s
.endif
.if GAME_LIMB_COMP
.import _lc_keep                ; game/lc_draw.s (per-actor kept chore)
.endif

; Room-change hook script (plan_loom_ega_v3.md M3.4): if SCUMM Var[var] names
; a global script, start it and run it to its first yield, as ScummVM's
; runScript() does from runExitScript/runEntryScript.  Var numbers are the
; v3-v5 dialect's (VAR_ENTRY_SCRIPT 28, ENTRY_SCRIPT2 29, EXIT_SCRIPT 30,
; EXIT_SCRIPT2 31), not any one game's.
.macro RUN_ROOM_HOOK var
        lda     $CC20 + 2*var
        beq     :+
        jsr     _rom_vm_start_global_script_nested
:
.endmacro
.ifdef VMTRACE
.include "vmtrace.inc"
.endif
.ifdef ORPHANTRACE
.include "orphantrace.inc"
.endif

; UI visibility policy constant — mirrors UI_RESTORE_DELAY in ui.h
; (frames of scene-inactivity before a deferred command-UI restore).
UI_RESTORE_DELAY = 6

; ROOM_FLAG_HAS_MASK  = $02 (bit 1 of flags byte at offset 6 in RoomInfo)
; ROOM_FLAG_FULLSCREEN = $08 (bit 3)
RFLAG_HAS_MASK   = $02
RFLAG_FULLSCREEN = $08

; Temp storage at $0304-$030E: transient room-change scratch, inside the
; $0300-$033B loader-blob stomp zone, so the params are popped at function
; entry before any loader blob runs.
PARAM_ROOM       = $0304
PARAM_SX_LO      = $0305
PARAM_SX_HI      = $0306
PARAM_SY_LO      = $0307
PARAM_SY_HI      = $0308
TEMP_SPRITE_X_LO = $0309
TEMP_SPRITE_X_HI = $030A
TEMP_SPRITE_Y_LO = $030B
TEMP_SPRITE_Y_HI = $030C
TEMP_LOOP_I      = $030D     ; entry script loop counter
TEMP_SAW_PUTACT  = $030E     ; entry script saw_putact flag
B5_EX_SLOT       = $0286     ; Exit/entry-script slot index (whatever
                             ; vm_find_and_init_slot picked, not necessarily
                             ; 0 — slot 0 is often busy with the verb script
                             ; that issued the LDROOM).  Used by SECTION B.5's
                             ; exit-script loop AND SECTION C's entry-script
                             ; settle loop, both of which DRIVE that slot's
                             ; script via rom_vm_run_exit_slot.
                             ;
                             ; MUST NOT alias any VM result channel: while we
                             ; drive the slot, its script runs real opcodes.
                             ; This byte lived at $030F until 2026-06-04 —
                             ; which is VM_GETDIST_RESULT.  Room 35's entry
                             ; script (LS_212) does getDist; the VM writes
                             ; $030F = $FF ("query pending"), clobbering the
                             ; slot index, so the settle loop then ran slot
                             ; $FF: rom_vm_run_exit_slot loaded VM_PC from a
                             ; garbage slot record ($3730) and ran the CPU
                             ; into bitmap RAM.  The collision was latent for
                             ; months and only surfaced when the 16-bit
                             ; OP_DELAY commit grew vm_step_impl by
                             ; 8 bytes, shifting the getDist $FF write into the
                             ; settle loop's window.  $0286 is in the
                             ; name_helper-freed $0285-$028E block, has no
                             ; other user, and is touched by no VM opcode /
                             ; PUTACT / walkbox path.
LAST_INIT_SLOT   = $CFDC     ; written by vm_find_and_init_slot

; Max actor_obj_map entries — MUST match obj_class.s _actor_obj_map_data
; (.res MAX*6) and build_room.py's build-time cap.  Oversized tables are
; SKIPPED wholesale below (bcs @skip_aom), so a mismatch degrades, not
; corrupts — but the old value 5 against a 24-B (4-entry) buffer would have
; overrun BSS had any room shipped 5 entries.
MAX_ACTOR_OBJ_MAP = 4

.segment "CODE"

; =============================================================================
; void ego_adjust_pos(void)   — ScummVM Actor::adjustActorPos, for the ego
;
; SCUMM never leaves an actor standing outside every walkbox: Actor::putActor
; funnels through adjustActorPos() -> adjustXYToBeInBox() -> setBox(), and
; setBox() is what re-derives the actor's scale (setupActorScale).  SCUMM64's
; ego placement paths — SECTION A's spawn coords / spawn table, C.5's
; loadRoomWithEgo, and o5_putActor via the PUTACT drain — all wrote
; _actor_x/_actor_y raw, so ego could end up off-box and every "which box is
; ego in?" query answered NO_BOX.  The visible symptom was perspective size:
; update_actor keeps the ego's last tier across a NO_BOX probe (right in the
; middle of a step, when the walker straddles a box seam), so an ego who
; arrived off-box and did not walk wore the PREVIOUS room's size until their
; first step.  The NPC slots have had this since Phase 4 (_npc_snap_slotN);
; the ego never did.
;
; Calls rom_walk_adjust_pos, NOT rom_walk_snap: the latter is an AABB clamp,
; which leaves a point sitting inside a quad's bounding box but outside the
; quad itself exactly where it was — still off-box, bug intact.
;
; _ignoreBoxes actors are exempt, exactly as in _npc_snap_slotN and for the
; same reason: ScummVM's adjustXYToBeInBox early-returns the raw position,
; and setupActorScale early-returns too (the scale keeps whatever the scripts
; last set).  SCUMM plants actors off the boxes this way, ego included,
; during cutscenes — and MI1's scripts do set class 22 on actor 1.
;
; setBox()'s other half — setupActorScale() — is NOT done here: ego_setup_scale
; (game.c) owns the tier probe, from update_actor's (x, y, room) cache, which
; re-probes with reset_on_miss on the first pass in a new room.  Keeping one
; probe means the preserve-mode entries, which never reach _ego_adjust_pos at
; all, get a correct tier too.
;
; Clobbers A/X/Y.  Returns the resulting box in A (callers may ignore it).
; =============================================================================
_ego_adjust_pos:
.if VAR_EGO_ADDR <> 0
.if GAME_EGO_DYNAMIC
    lda     VM_EGO_BOUND            ; the actor the ego object represents
.else
    lda     VAR_EGO_ADDR            ; VAR(VAR_EGO) — who the player character is
.endif
    jsr     _actor_ignores_boxes    ; __fastcall__: A = aid -> A = bit (0 = snap)
    cmp     #0                      ; NOT `bne` alone: the cc65 helper returns
    bne     @adj_out                ;   through `ldx #0`, which sets Z itself
.endif
    ; rom_walk_adjust_pos(&_actor_x, &_actor_y) — cc65 fastcall: arg1 via
    ; pushax, arg2 in A:X.  Returns the resulting box in A.
    lda     #<_actor_x
    ldx     #>_actor_x
    jsr     pushax
    lda     #<_actor_y
    ldx     #>_actor_y
    jsr     _rom_walk_adjust_pos    ; A = the box it landed in
    sta     WS_CURRENT_BOX          ; ScummVM adjustActorPos's setBox() half
@adj_out:
    rts

; =============================================================================
; void game_change_room(u8 room_id, int spawn_x, int spawn_y)
;
; At entry: A:X = spawn_y (lo:hi), stack has [spawn_x lo][spawn_x hi][room_id]
; =============================================================================

_game_change_room:
    ; ---- Pop parameters into fixed RAM ($0304-$030E) ----
    sta     PARAM_SY_LO         ; spawn_y lo (from A)
    stx     PARAM_SY_HI         ; spawn_y hi (from X)
    ldy     #1
    lda     (sp),y
    sta     PARAM_SX_HI
    dey
    lda     (sp),y
    sta     PARAM_SX_LO
    iny
    iny
    lda     (sp),y
    sta     PARAM_ROOM
    ; Clean up caller's stack (3 bytes: room_id via pusha + spawn_x via pushax)
    clc
    lda     sp
    adc     #3
    sta     sp
    bcc     :+
    inc     sp+1
:

    ; ---- Refuse a room this cart does not carry ----
    ; Before any teardown: an off-cart id has no room_table row, and
    ; load_room_bundle's fallback would read an unrelated bank as a bundle
    ; (Loom's one-room viewer cart jammed when room 17's Goodmold scene
    ; loaded room 56).  A split cart's scripts are meant never to reach such
    ; a room; if one does, staying put is the recoverable outcome.  Room 0
    ; (blank screen) is not in the table and keeps its old path.
    lda     PARAM_ROOM
    beq     @on_cart
    jsr     _lookup_room_bank
    tay                         ; test A, not the helper's Z
    bne     @on_cart
    sty     VM_PENDING_WALK     ; Y = 0: drop a refused loadRoomWithEgo's walk arm
    rts
@on_cart:

    ; ---- Detect spawn-at-obj sentinel ($FFFE in spawn_x) ----
    ; loadRoomWithEgo's converter emits sentinel=$FFFE with obj_id stuffed
    ; into spawn_y.  We stash the obj_id for SECTION C's tail to consume,
    ; then promote the param to the existing $FFFF preserve-actor sentinel
    ; so the default spawn logic at line 470+ leaves _actor_x/y alone.
    ; The real placement happens after the entry script runs.
    lda     #0
    sta     EGO_POSITIONED          ; o5_loadRoomWithEgo: _egoPositioned = false
    sta     VM_PENDING_EGO_OBJ_LO
    sta     VM_PENDING_EGO_OBJ_HI
    lda     PARAM_SX_LO
    cmp     #$FE
    bne     @no_ego_sentinel
    lda     PARAM_SX_HI
    cmp     #$FF
    bne     @no_ego_sentinel
    ; sentinel match: PARAM_SY_LO/HI hold obj_id
    lda     PARAM_SY_LO
    sta     VM_PENDING_EGO_OBJ_LO
    ; Bit 6 of the HI byte = "a loadRoomWithEgo walk-to (x,y) is armed"
    ; (OP_SET_EGO_WALKTO's $FF in VM_PENDING_WALK, still intact here — the
    ; clear below at "Clear all pending VM commands" comes later).  SECTION
    ; C.5 skips its visibility clamp when it is set; consumers of the id mask
    ; it off (EGO_OBJ_ID_HI_MASK).
    ; It was bit 7 until 2026-10-19, on the claim "object ids are < 1024".
    ; POOL ids (40000 + scumm id, gen_object_defs_wholegame.py) are not: their
    ; hi byte is $9C/$9D, bit 7 SET, so the mask turned the galley ladder's
    ; 40184 ($9CF8) into $1CF8, C.5 never matched it, and every
    ; loadRoomWithEgo onto a pool-id door left the ego where the previous room
    ; had him (MI1 cart 2: crew quarters -> galley, deck -> crew quarters).
    ; Bit 6 is clear in every id: compact/identity ids < 1024 (hi <= 3) and
    ; pool ids <= 40000+255 (hi $9C-$9D); gen_object_defs_wholegame.py asserts it.
    ; An ordinary pending walkActor stores its actor id (< $40) there, so
    ; bit 6 of VM_PENDING_WALK alone identifies the $FF arm.
    lda     VM_PENDING_WALK
    and     #$40
    ora     PARAM_SY_HI
    sta     VM_PENDING_EGO_OBJ_HI
    ; Promote PARAM_SX/SY to $FFFF/$FFFF (preserve-actor) so SECTION A's
    ; default actor positioning skips. Force VM_LDROOM_PRESERVE_ACTORS so
    ; the room-load preserve-flag path engages even if the caller didn't
    ; set it.
    lda     #$FF
    sta     PARAM_SX_LO
    sta     PARAM_SX_HI
    sta     PARAM_SY_LO
    sta     PARAM_SY_HI
    lda     #1
    sta     VM_LDROOM_PRESERVE_ACTORS
@no_ego_sentinel:

    ; ==================================================================
    ; SECTION A: State clearing
    ; ==================================================================

    ; Hide all actor/NPC sprites during room transition
    lda     #$01
    sta     VIC_SPR_ENABLE      ; Only cursor sprite enabled

    ; Zero NPC sprite data (4 x 64-byte blocks at SPRITE_BASE+192..448)
    ; Single loop with page counter (4 blocks of 64 bytes = 256 bytes)
    lda     #<(SPRITE_BASE + 192)
    sta     ptr1
    lda     #>(SPRITE_BASE + 192)
    sta     ptr1+1
    ldx     #4                  ; 4 blocks
@clr_spr_outer:
    lda     #$00
    ldy     #$3F
@clr_spr_inner:
    sta     (ptr1),y
    dey
    bpl     @clr_spr_inner
    ; Advance ptr1 by 64
    lda     ptr1
    clc
    adc     #$40
    sta     ptr1
    bcc     :+
    inc     ptr1+1
:   dex
    bne     @clr_spr_outer

    ; Erase any active text message: restore its saved background (ScummVM
    ; startScene -> stopTalk -> restoreCharsetBg).  Cancelling without the
    ; restore assumed the new room's view repaints those rows, but a line
    ; printed below the view (Loom SC_87's print(255) at y 152, into the
    ; script-owned UI strip) stayed on screen in the next room.  Nothing has
    ; touched the bitmap or the $C000 save yet, so the restore is exact; the
    ; old view's rows it puts back are overwritten by the new view.  The
    ; restore raises bmptext_restored_flag (the main loop's z-mask reload);
    ; keep its old value instead: the room load installs the new mask itself.
    lda     _bmptext_restored_flag
    pha
    jsr     _bmptext_clear
    pla
    sta     _bmptext_restored_flag

    ; Clear walkbox lock flags (64 bytes at $186E)
    lda     #<WALKBOX_FLAGS
    sta     ptr1
    lda     #>WALKBOX_FLAGS
    sta     ptr1+1
    lda     #$00
    ldy     #(WALKBOX_FLAGS_SIZE - 1)
@clr_wb:
    sta     (ptr1),y
    dey
    bpl     @clr_wb

    ; Clear untouchable bitmask
    jsr     _obj_clear_all_untouchable

    ; Stop any current walk
    lda     #$00
    sta     _walking
    sta     WALK_ACTIVE

    ; Clear blank screen mode
    sta     VM_BLANK_SCREEN

    ; ==================================================================
    ; SECTION B.5 (NEW): Run OUTGOING room's exit script (EX)
    ;
    ; Mirrors ScummEngine::runExitScript() running before
    ; killScriptsAndResources(). Synchronous, bounded at 10 ticks
    ; (MI1 EX never yields). Aborts on VM_PENDING_ROOM — an
    ; EX-initiated LDROOM replaces the in-progress transition
    ; (plan §6.5). Runs before vm_kill_room_slots so the slot we
    ; allocate survives, and before ROOM_SCRIPT_* are cleared so
    ; streaming rooms still resolve. Skipped on first boot via
    ; _prev_room_loaded. PUTACT queue cleared by the existing
    ; sta PUTACT_QUEUE_COUNT below (plan §8.7).
    ;
    ; The bounded loop runs ONLY slot 0 (the EX script we just
    ; started), not _rom_vm_tick — which would also dispatch any
    ; surviving global script.  A surviving SC_111 yielded inside
    ; LDROOM with STATE=RUNNING + PC advanced past the load would,
    ; under _rom_vm_tick, chain SC_70 → LS_200 here, all while
    ; ROOM_SCRIPT_BANK / $1CD0 / the RAM bundle still point at the
    ; outgoing room — and LS_200 lands on the wrong room's bundle
    ; stub.  Mirrors ScummVM's runExitScript() running the exit
    ; script alone, not the whole scheduler.
    ;
    ; TEMP_LOOP_I is shared with SECTION C — safe because B.5
    ; finishes before SECTION C starts.
    ; ==================================================================
    lda     _prev_room_loaded
    beq     @no_exit_script

    RUN_ROOM_HOOK 30            ; VAR_EXIT_SCRIPT, before the room's EX

    ; HI byte == $FF means "no exit script" (matched LO=$FF too).
    ; INX wraps $FF→0, so BEQ skips when HI was the sentinel.
    ldx     ROOM_EXIT_SCRIPT_HI
    inx
    beq     @ex_done

    ; rom_vm_start_script(script_id=0, exit_offset) — 0 means "no script id",
    ; which is right for an exit script (SCUMM's WIO_ROOM scripts carry no
    ; number).  The argument used to be an ignored slot hint; see
    ; rom/romcall_asm.s.
    lda     #0
    jsr     pusha
    lda     ROOM_EXIT_SCRIPT_LO
    ldx     ROOM_EXIT_SCRIPT_HI
    jsr     _rom_vm_start_script

    ; Capture the slot vm_find_and_init_slot actually picked.  Slot 0 is
    ; often busy with the verb/sentence script that issued the LDROOM —
    ; hardcoding slot 0 here used to leave EX running in (say) slot 7
    ; while we dispatched slot 0's stale state.
    lda     LAST_INIT_SLOT          ; $CFDC
    sta     B5_EX_SLOT

    ; Bounded single-slot dispatch loop (count down from 10).  Runs EX to
    ; its next yield each iteration; exits when EX stops (STATE !=
    ; SLOT_RUNNING) or queues a room change (VM_PENDING_ROOM != 0).
    lda     #10
    sta     TEMP_LOOP_I
@exit_loop:
    ; Check the EX slot's STATE — if not RUNNING (= 1), EX is done
    ; (INACTIVE) or has yielded into a state we don't drive here
    ; (WAITING / DELAYED).
    jsr     b5_slot_running
    bne     @ex_done
    lda     B5_EX_SLOT
    jsr     _rom_vm_run_exit_slot
    lda     VM_PENDING_ROOM
    bne     @ex_done
    ; setObjectName parks its slot on WAIT_SETOBJNAME until the main loop
    ; applies the rename -- a pass that never comes for an exit script, so
    ; the rest of the EX was lost.  MI2's coffin close-up (room 19) EX
    ; renames the ego back to Guybrush BEFORE restoring VAR_VERB_SCRIPT /
    ; VAR_SENTENCE_SCRIPT, so back in the crypt every click ran room 18's
    ; LS_201.  ScummVM renames at once: apply it here and let
    ; the EX carry on (the wait was only for this rename).
    lda     VM_PENDING_SETOBJNAME
    beq     @ex_next
    jsr     _apply_pending_setobjname
    jsr     b5_slot_running         ; ptr1 = the EX slot, Y = SLOT_OFF_STATE
    lda     #1                      ; SLOT_RUNNING
    sta     (ptr1),y
@ex_next:
    dec     TEMP_LOOP_I
    bne     @exit_loop
@ex_done:
    RUN_ROOM_HOOK 31            ; VAR_EXIT_SCRIPT2, after the room's EX
@no_exit_script:

    ; Kill room-local VM scripts; preserve global scripts
    jsr     _vm_kill_room_slots

    ; Reset script base to prevent stale pointer
    lda     #$00
    sta     VM_SCRIPT_BASE_LO
    sta     VM_SCRIPT_BASE_HI

    ; Invalidate global script fetch buffer
    lda     #$FF
    sta     GSCRIPT_FETCH_INVAL

    ; Clear room script streaming state
    lda     #$00
    sta     ROOM_SCRIPT_BANK
    sta     ROOM_SCRIPT_HI
    sta     ROOM_SCRIPT_LO

    ; Clear all pending VM commands from old room's scripts
    sta     PUTACT_QUEUE_COUNT
    sta     VM_PENDING_WALK
    sta     VM_PENDING_WALKOBJ
    sta     VM_PENDING_WALKOBJ+1
    sta     VM_STARTOBJ_DONE
    sta     VM_PENDING_SETOBJNAME

    ; Clear the EXT2 side table (state of objects with id >= MAX_OBJECTS:
    ; identity ids and pool ids).  It is per-room on purpose: the SCUMM bar
    ; alone fills its 40 slots.  SCUMM keeps
    ; those states game-wide, though, so with the object-state bitset
    ; (game/objbits.s) each entry first writes its state into its bit, and
    ; the next room's entry re-seeds EXT2 from the bits (_rom_objbits_seed
    ; below).  A=0 here.  (The object-model migration retired the OLD
    ; linear ext_state table for ids >= 58; EXT2 (id_lo[] $0058, id_hi[]
    ; $CB57, val[] $0BC7) is the separate, smaller table restored for the
    ; animation regression it caused — see conv_set_state.s.)
.if OBJBITS_BYTES
    jsr     _rom_objbits_exit   ; bits <- EXT2, then EXT2_CNT = 0 (Bank 18)
.else
    sta     EXT2_CNT
.endif

    ; Clear dialogue state from old room — but only if no surviving slot
    ; owns the dialogue. A surviving global script (e.g. SC_057's trainer
    ; dialogue spanning a loadRoom) can fire OP_DIALOGUE_BEGIN inside
    ; SECTION B.5's bounded tick loop, leaving CMD=1 in flight; wiping
    ; here silently drops the round (dlg_mode never flips on, all the
    ; round's OP_VERB_SETNAMEs are dropped by the `dlg_mode &&`
    ; guard at dlg_cmd.s's CMD=2 handler, and the script hangs in its click-wait
    ; poll on Var[190] forever).
    ; cc65-ABI tail (`lda #N; ldx #0; rts`) leaves Z=1 regardless of N — the
    ; trailing LDX wins.  Use `cmp #0` to test A directly; without it `bne`
    ; below silently never branches.  See MEMORY note "BEQ after JSR reads
    ; Z, not A".
    jsr     _vm_is_dlg_slot_active
    cmp     #0
    bne     @skip_clear_dlg
    lda     #0
    sta     VM_DIALOGUE_CMD
    sta     VM_GLOBAL_193_LO
    sta     VM_GLOBAL_193_HI
@skip_clear_dlg:

    ; Clear verb dispatch state
    jsr     _verb_dispatch_clear

    ; Clear cutscene state on room change — only if no surviving slot owns it.
    ; F2′: ownership is split into VM_CUTSCENE_OWNER (LO, slots 0-7) and
    ; VM_CUTSCENE_OWNER_HI (slots 8-15); either non-zero means "still owned".
    lda     VM_CUTSCENE_OWNER
    ora     VM_CUTSCENE_OWNER_HI
    bne     @skip_cutscene_clear
    lda     #$00
    sta     VM_CUTSCENE_ACTIVE
    sta     VM_SKIP_REQUESTED
    sta     _prev_cutscene_active
    ; VM_CUTSCENE_CNT is VM_OVERRIDE_ACTIVE: a global script's bare override
    ; outlives the room, as in ScummVM (MI2's SC_48 arms one, then loads rooms 44
    ; and 43).  The kill above cleared the local slots' pointers.
    ldx     #15
@ovs:
    lda     $1B00,x             ; CUTSCENE_PTR_LO
    ora     $1B10,x             ; CUTSCENE_PTR_HI
    bne     @skip_cutscene_clear
    dex
    bpl     @ovs
    sta     VM_CUTSCENE_CNT
@skip_cutscene_clear:

    ; Each slot's live (possibly walked) position goes back to its actor's
    ; memory first (game/actor_pos.s) — ScummVM keeps Actor::_pos across a
    ; room change, and the slot is the only place SCUMM64 had it.
    jsr     apos_wb_both
.if GAME_XNPC
    .import xn_release
    jsr     xn_release
.endif

    ; Reset NPC state: position to off-screen (x=-100, y=-100)
    ; -100 = $FF9C (lo=$9C, hi=$FF).  A and X stay loaded across both NPC
    ; position blocks, then a single `lda #0` feeds both WALKING stores
    ; plus the zero-clear block below — saves 4 bytes vs the original
    ; lda-$9C-twice / lda-#0-twice form.
    ldx     #$FF
    lda     #$9C
    sta     NPC1_X
    stx     NPC1_X+1
    sta     NPC1_Y
    stx     NPC1_Y+1
    sta     NPC1_TGT_X
    stx     NPC1_TGT_X+1
    sta     NPC1_TGT_Y
    stx     NPC1_TGT_Y+1
    sta     NPC2_X
    stx     NPC2_X+1
    sta     NPC2_Y
    stx     NPC2_Y+1
    sta     NPC2_TGT_X
    stx     NPC2_TGT_X+1
    sta     NPC2_TGT_Y
    stx     NPC2_TGT_Y+1
    lda     #$00
    sta     NPC1_WALKING
    sta     NPC2_WALKING
    sta     VM_NPC0_WALK_ACTIVE
    sta     VM_NPC1_WALK_ACTIVE
    sta     NPC_SLOT0_ACTOR
    sta     NPC_SLOT1_ACTOR
    sta     NPC_SLOT0_OBJ
    sta     NPC_SLOT0_OBJ+1
    sta     NPC_SLOT1_OBJ
    sta     NPC_SLOT1_OBJ+1
    sta     NPC_MASK_FORCE

    ; SCUMM-faithful: Var[101] (VAR_PREVIOUS_ROOM) = outgoing room and
    ; Var[4] (VAR_ROOM) = new room.  Var[4] mirrors ScummEngine::startScene's `_scummVars[VAR_ROOM]=
    ; _currentRoom` and is required by metaroom entry/path scripts (e.g.
    ; r58 and aliases 201..220 read Var[4] to choose walkbox config).
    ; Var[4] lo = $CC28 ($CC20 + gid*2).  The previous room is the game's
    ; own business (its exit hook records it, e.g. Loom SC_15 -> Var[112]).
    lda     PARAM_ROOM
    sta     _current_room       ; cc65 export for game.c
    sta     $CC28               ; Var[4] lo = new room
    ; Every load resets the planted player (game.c anim_room_sync), not only a
    ; change of room NUMBER: a reload of the same room (a save loaded where it
    ; was made) repaints the room, and a room-gated figure's rest frame is not
    ; default-ON, so a player still holding "rest drawn" would leave it blank.
    lda     #$FF
    sta     _anim_state         ; [0] = room tag; $FF = none
    lda     #0
    sta     $CC29               ; Var[4] hi = 0

    ; GAME_WALKTO_OBJ_ADDR = the dialect's VAR_WALKTO_OBJ (Var[38]): the exit
    ; object the player walked through (loadRoomWithEgo's obj_id), or 0 for a
    ; plain room change.  o5_loadRoomWithEgo sets it for the length of
    ; startScene (run_entry_hook2 zeroes it); a game's entry hook may copy it
    ; (MI1's SC_006 -> Var[113], which the forest EN reads to walk the ego in
    ; from the exit it arrived through).  VM_PENDING_EGO_OBJ holds the obj_id
    ; (cleared to 0 above, set in the spawn-at-obj sentinel block when it was
    ; a loadRoomWithEgo).
.if GAME_WALKTO_OBJ_ADDR
    lda     VM_PENDING_EGO_OBJ_LO
    sta     GAME_WALKTO_OBJ_ADDR    ; lo = exit obj id (or 0)
    lda     VM_PENDING_EGO_OBJ_HI
    and     #EGO_OBJ_ID_HI_MASK ; strip the walk-armed flag (bit 6)
    sta     GAME_WALKTO_OBJ_ADDR+1  ; hi
.endif

    ; (actor_room table seed is deferred until AFTER _load_room_bundle —
    ; the bundle copier writes up to 8 pages from $0C20-$141F (was 17 pre-
    ; streaming) and would clobber any values we wrote there.  See
    ; @actor_room_init below.)

    ; SCUMM-faithful: when VM_LDROOM_PRESERVE_ACTORS is set (script-driven
    ; o5_loadRoom or setCameraFollows), don't touch actor _x/_y or run the
    ; spawn-table fallback.  Real SCUMM startScene() leaves actor positions
    ; alone in those paths — only o5_putActor / o5_loadRoomWithEgo move ego.
    ; Without this gate, every map round-trip would re-zero ego's position,
    ; landing them at (0,0) (or the spawn-table default) on return.
    lda     VM_LDROOM_PRESERVE_ACTORS
    bne     @spawn_done

    ; Set actor position from params
    lda     PARAM_SX_LO
    sta     _actor_x
    lda     PARAM_SX_HI
    sta     _actor_x+1
    lda     PARAM_SY_LO
    sta     _actor_y
    lda     PARAM_SY_HI
    sta     _actor_y+1

    ; TEMPORARY: Room-specific spawn positions for testing
    ; Only apply if spawn_x == 0 && spawn_y == 0
    lda     PARAM_SX_LO
    ora     PARAM_SX_HI
    bne     @spawn_done
    lda     PARAM_SY_LO
    ora     PARAM_SY_HI
    bne     @spawn_done

    ; Table-driven spawn position lookup (assembled out when the game's
    ; game.json spawn_fallbacks is empty — Loom's viewer cart).
.if GAME_SPAWN_COUNT > 0
    lda     PARAM_ROOM
    ldx     #(SPAWN_TABLE_END - spawn_table - 3)
@spawn_scan:
    cmp     spawn_table,x
    beq     @spawn_found
    dex
    dex
    dex
    bpl     @spawn_scan
    bmi     @spawn_done         ; always taken (X went negative)
@spawn_found:
    lda     spawn_table+1,x     ; x coord
    sta     _actor_x
    lda     #0
    sta     _actor_x+1
    lda     spawn_table+2,x     ; y coord
    sta     _actor_y
    lda     #0
    sta     _actor_y+1
.endif
@spawn_done:

    ; Save room_id to fixed RAM before copier routines corrupt ZP
    lda     PARAM_ROOM
    sta     $02FB

    ; ==================================================================
    ; SECTION B: Bundle + view loading
    ; ==================================================================

    ; Load room bundle from ROM
    ; load_room_bundle(u8 room_id) — pass room_id in A (cc65 fastcall for single u8 param)
    lda     PARAM_ROOM
    jsr     _load_room_bundle
.if GS_ROOM_RESOURCE_ADDR
    ; VAR_ROOM_RESOURCE = the room actually loaded (ScummVM startScene:
    ; _roomResource), a pseudo-room's HOST: the bundle header's room id.
    ; MI2's horn (SC_080) picks its line by it.
    lda     BUNDLE_RAM_BUF + 5
    sta     GS_ROOM_RESOURCE_ADDR
    lda     #0
    sta     GS_ROOM_RESOURCE_ADDR + 1
.endif

    ; (WALKBOX_FLAGS is seeded from the bundle walkdata further down, next to
    ; _obj_seed_untouchable — it must land AFTER _load_view and before the
    ; entry script.  See @walkbox_flags_seed.)

    ; (actor_room table seed is deferred until AFTER the SECOND bundle
    ; copier call below — _load_view temporarily reuses $0C20+ as scratch
    ; and the post-_load_view re-copy at `jsr $0340` would clobber any
    ; values we'd write here.  See @actor_room_init lower down.)

    ; Parse bundle header: verb_script (v4+)
    lda     BUNDLE_RAM_BUF + BH_VERSION
    cmp     #4
    bcc     @skip_verb_script
    ; Read verb_script lo/hi from bundle header
    lda     BUNDLE_RAM_BUF + BH_VERB_LO
    ldx     BUNDLE_RAM_BUF + BH_VERB_HI
    ; If both == $FF, skip
    cmp     #$FF
    bne     @set_verb
    cpx     #$FF
    beq     @skip_verb_script
@set_verb:
    sta     $CC60               ; VAR_VERB_SCRIPT lo (Global[32] — SCUMM Var[32])
    stx     $CC61               ; VAR_VERB_SCRIPT hi
                                ; Holds SCUMM script_num; engine resolves
                                ; to LS at click time via
                                ; rom_vm_start_local_script_nested.
@skip_verb_script:

    ; Parse actor_obj_map (v5+)
    lda     #0
    sta     _actor_obj_map_count
    lda     BUNDLE_RAM_BUF + BH_VERSION
    cmp     #5
    bcc     @skip_aom
    lda     BUNDLE_RAM_BUF + BH_AOMCOUNT
    beq     @skip_aom
    cmp     #(MAX_ACTOR_OBJ_MAP + 1)
    bcs     @skip_aom
    ; cnt is in A, valid (1..MAX_ACTOR_OBJ_MAP)
    sta     _actor_obj_map_count
    ; Compute cnt * 6: cnt*2 + cnt*4
    asl     a                   ; A = cnt*2
    pha                         ; save cnt*2 on 6502 stack
    asl     a                   ; A = cnt*4
    sta     ptr1                ; temp
    pla                         ; cnt*2
    clc
    adc     ptr1                ; A = cnt*2 + cnt*4 = cnt*6
    ; Inline copy: src = BUNDLE_RAM_BUF + tbl_off, dst = actor_obj_map_data
    tay                         ; Y = byte count
    dey                         ; Y = count-1 (for indexed loop)
    ; Set up src pointer in ptr1
    lda     BUNDLE_RAM_BUF + BH_AOMOFF_LO
    clc
    adc     #<BUNDLE_RAM_BUF
    sta     ptr1
    lda     BUNDLE_RAM_BUF + BH_AOMOFF_HI
    adc     #>BUNDLE_RAM_BUF
    sta     ptr1+1
@aom_copy:
    lda     (ptr1),y
    sta     _actor_obj_map_data,y
    dey
    bpl     @aom_copy
@skip_aom:

    ; Reset scroll state
    lda     #0
    sta     SCROLL_RESULT2

    ; scroll_enabled = (room_width > 160) ? 1 : 0
    ; room_width is a u16. > 160 means > $00A0
    lda     _room_width+1
    bne     @scroll_yes         ; hi > 0 → definitely > 160
    lda     _room_width
    cmp     #161                ; lo >= 161 → > 160
    bcs     @scroll_yes
    lda     #0
    beq     @scroll_set         ; always taken
@scroll_yes:
    lda     #1
@scroll_set:
    sta     SCROLL_ENABLED

    ; Detect fullscreen rooms: call get_room_info(room_id)
    ; get_room_info takes u8 in A, returns RoomInfo* in A:X (lo:hi)
    lda     PARAM_ROOM
    jsr     _get_room_info
    ; A:X = pointer (or 0:0 if not found)
    sta     ptr1
    stx     ptr1+1
    ; Check if NULL
    ora     ptr1+1
    beq     @not_fullscreen
    ; RoomInfo.flags is at offset 6 in the struct
    ldy     #6
    lda     (ptr1),y
    and     #RFLAG_FULLSCREEN
    beq     @not_fullscreen
    lda     #1
    bne     @set_fullscreen     ; always taken
@not_fullscreen:
    lda     #0
@set_fullscreen:
    sta     _room_fullscreen
    ; room_y_max: deepest walkable/clickable row.  A fullscreen room has no
    ; verb UI, so all 200 rows belong to the game; a normal one stops at 143.
    ; ego_sprite.s clamps actor_y and handle_input.s routes clicks against
    ; this single byte.
    beq     @ymax_ui
    lda     #199
    bne     @ymax_set                   ; always taken
@ymax_ui:
    lda     #143
@ymax_set:
    sta     _room_y_max

    ; Reset camera state for new room
    lda     #0
    sta     VM_CAMERA_PANNING
    sta     VM_PENDING_SETCAMERA
    sta     VM_CAMERA_MOVING    ; startScene: the follow latch does not carry over
    sta     VM_CAMERA_BUSY      ; (nor does a WAIT_CAMERA hold, the pan is gone)
    sta     VM_CAMERA_MIN_X_LO
    sta     VM_CAMERA_MIN_X_HI
.if GAME_EGO_DYNAMIC
    ; A change queued by actorFollowCamera keeps following that actor, ego or
    ; not (conv_vmops.c marks it with PRESERVE = 2); any other starts on the
    ; ego, and C.6 drops the follow when he is not here.
    lda     VM_LDROOM_PRESERVE_ACTORS
    cmp     #2
    beq     @keep_follow
.endif
    EGO_LDA
    sta     VM_CAMERA_FOLLOW
.if GAME_EGO_DYNAMIC
@keep_follow:
.endif
    lda     #$FF
    sta     VM_CAMERA_MAX_X_LO
    lda     #$01
    sta     VM_CAMERA_MAX_X_HI  ; 511 = no constraint

    ; Branch: wide room vs single-screen.  beq → jmp trampoline because
    ; the @single_screen label sits past 127 bytes of wide-room setup.
    lda     SCROLL_ENABLED
    bne     @wide_branch
    jmp     @single_screen
@wide_branch:
    ; ---- Wide room path (initial-scroll setup deferred to SECTION C.6) ----
    ; Computing scroll_x and loading the wide view+mask is deferred until
    ; after SECTION C.5 has resolved the final _actor_x — otherwise a
    ; sentinel-form loadRoomWithEgo (e.g. map → circus grounds via the map's
    ; "go to circus" hotspot) would render the wide view at the
    ; preserve-mode-stale _actor_x and then follow-mode would visibly pan
    ; across the room to the post-C.5 sprite position.  Deferring renders
    ; the room exactly once, at the correct scroll.  See SECTION C.6 at
    ; the tail of this function.
    jmp     @after_view_load

@single_screen:
    ; ---- Single-screen path ----
    ; load_view(0)
    lda     #0
    jsr     _load_view
.if GAME_LIGHTS
    ; Lights render in wide rooms only (docs/archive/plan_lights.md; single-screen
    ; rooms are Phase 6): load_view painted lit, so objects drawn from here
    ; on must be lit too -- a dark room 30 may have left its rectangle.
    ; Lit rectangle = every cell (FL_WC0/WC1/R0/R1, rom/romcall.h).
    lda     #0
    sta     $0B3C               ; FL_WC0
    sta     $0B3E               ; FL_R0
    lda     #$FF
    sta     $0B3D               ; FL_WC1
    lda     #25
    sta     $0B3F               ; FL_R1
.endif

    lda     _room_fullscreen
    bne     @fs_reinstall

    ; Non-fullscreen: reinstall refill + copier + mask
    jsr     _rom_reinstall_refill

    ; Copier reinstall (inline ASM from C version)
    lda     ROOM_SCRIPT_BANK
    beq     @rcfull
    lda     $3F99               ; stored non-script page count
    clv
    bvc     @rcset
@rcfull:
    lda     $0340+22            ; check copier src_hi
    cmp     #$A0
    bcs     @rcromh
    lda     #3                  ; ROML: max 3 pages
    clv
    bvc     @rcset
@rcromh:
    lda     #8                  ; ROMH: 8 pages max (was 17 pre-streaming;
                                ; reclaimed $1420-$1AFF backs BSS2 +
                                ; cc65 stack — see c64_4000.cfg)
@rcset:
    sta     $0362               ; copier page count
    ; Call copier at $0340.  SEI-bracketed (SID-audio M1): this runs in
    ; MAIN context with IRQs enabled, and the copier maps a cart bank for
    ; a multi-page copy without updating the EF bank shadows
    ; (rom/efshadow.inc rule 3 — SEI-covered blocks that end cart-off are
    ; exempt).  The copy is ~1-2 frames; the raster-IRQ latch carries one
    ; music tick across it.
    php                         ; preserve caller's I flag (naked-CLI audit;
    sei                         ;   was sei...cli)
    jsr     $0340
    plp
    lda     #8
    sta     $0362               ; Restore default (8 pages)

    ; Load mask if room has one
    lda     _current_room
    jsr     _get_room_info
    ; A:X = RoomInfo* (lo:hi)
    sta     ptr1
    stx     ptr1+1
    ora     ptr1+1
    beq     @no_mask
    ldy     #6                  ; flags offset
    lda     (ptr1),y
    and     #RFLAG_HAS_MASK
    beq     @no_mask
    ; mask_load_view() — no arg (parameter dropped)
    jsr     _mask_load_view
    jmp     @after_mask
@no_mask:
    ; rom_mask_load_wide(0, 0, 0, 0) — disable masking
    ; cc65: third param in A, first two pushed
    lda     #0
    jsr     pusha               ; push first param (0)
    lda     #0
    jsr     pusha               ; push second param (0)
    lda     #0
    jsr     pusha               ; push third param (0)
    lda     #0                  ; old offset: don't care when disabling
    jsr     _rom_mask_load_wide
@after_mask:
    jmp     @after_single_view

@fs_reinstall:
    ; Fullscreen path: just reinstall refill
    jsr     _rom_reinstall_refill

@after_single_view:
    ; scroll_x = 0
    lda     #0
    sta     SCROLL_X_LO
    sta     SCROLL_X_HI

@after_view_load:
    ; (Script-owned strips, GAME_UI_STRIP_SCRIPT: the single-screen load_view
    ; keeps rows 18-24 as they were — roomload_rom.c save/restore_ui_strip —
    ; and the wide path never touches them, so nothing is redrawn here.)

    ; -----------------------------------------------------------------
    ; SECTION B.1: adjustActorPos for the spawn-coordinate paths
    ;
    ; ScummVM startScene() places the ego with a->putActor(), and putActor
    ; on an actor in the current room ends in adjustActorPos() — the actor
    ; is moved INTO a walkbox and setBox()'d, which is also what re-derives
    ; its scale.  SECTION A wrote _actor_x/_actor_y raw from PARAM_SX/SY (or
    ; the spawn-fallback table) because the new room's walkdata wasn't
    ; loaded yet.
    ;
    ; *** DO NOT MOVE THIS EARLIER. ***  It has to sit after @after_view_load
    ; because the walkbox code it calls scribbles all over $0340-$0368 —
    ; point_in_box keeps pb_corners at $0340, mul_res at $0354 and the
    ; degenerate-segment temps at $0360 (walkbox_asm.s), and walk_find_path's
    ; BFS_QUEUE is $0340-$036F.  Those are the SAME bytes that hold the
    ; bundle copier blob which the single-screen path re-runs with
    ; `jsr $0340` a few lines above: roomload_rom.c installs it at $0340,
    ; patches its bank at $0348 and its source hi at $0356, and this function
    ; then writes its page count to $0362.  Running the adjust between the
    ; install and that `jsr $0340` executes walkbox scratch as code.
    ;
    ; That is exactly what wedged room 83 (CU Dock) — all three of its
    ; walkboxes are degenerate segments at y=121, so point_in_box takes the
    ; degenerate branch and leaves box 1's corners (0,121)(0,121)(50,121)
    ; (50,121) plus the probe point sitting at $0340; `jsr $0340` then ran
    ; `BRK` and the machine walked into the bitmap and jammed.
    ;
    ; Here is still BEFORE the entry script, which is what matters for
    ; faithfulness: ScummVM's startScene runs its putActor ahead of
    ; runEntryScript(), so the snap sees the same pre-entry-script box lock
    ; state the original does.  (The loadRoomWithEgo path is deliberately
    ; different — see C.5.5.)
    ;
    ; Gated on VM_LDROOM_PRESERVE_ACTORS, which is still live here (the
    ; actor-room mirror below clears it at @actor_room_init).  Preserve mode
    ; is a script-driven o5_loadRoom, which in ScummVM does not putActor the
    ; ego at all — the actor keeps its coordinates, its box and its scale
    ; across the scene swap.  SECTION A skips the spawn write for the same
    ; reason.
    ; -----------------------------------------------------------------

    ; Per-actor _room mirror — written here, AFTER both view-load paths
    ; converge, because (a) the non-fullscreen path re-runs the bundle
    ; copier between SECTION B and here (clobbers $1CD0-$1CDF) and
    ; (b) _load_view itself reuses $0C20+ as scratch.  Both the
    ; FULLSCREEN and non-fullscreen branches reach @after_view_load,
    ; so writing here covers both.  Read by OP_FOLLOWCAM in vm_rom.c
    ; to detect "followed actor lives in another room" — the ScummVM
    ; setCameraFollows → startScene path.
    ;   $1CD0 = current_room mirror (also "actor 0", which is unused)
    ;   $1CD1 = ego's _room (default = current room until putActorInRoom
    ;           sets it otherwise)
    ;   $1CD2..$1CDF = NPC _rooms (zeroed; the OP_FOLLOWCAM check skips
    ;           entries == 0 so we don't trip on uninitialised slots)
    ;
    ; SCUMM-faithful exception: when the room change came from a script's
    ; o5_loadRoom (OP_LDROOM), VM_LDROOM_PRESERVE_ACTORS is set to keep
    ; actor _room fields intact across the scene swap.  That's what makes
    ; SC_120's world-map flow work: after `loadRoom(63)` ego stays tracked
    ; in the original room, so the trailing `followCamera(ego)` detects
    ; the cross-room mismatch and switches back.  We always update $1CD0
    ; (the current_room mirror); only $1CD1+ are gated.
    ; NPC _room fields ($CEE8+) are NOT touched here.  ScummVM keeps
    ; Actor::_room as persistent global state across startScene, and MI1
    ; depends on it: room 020's arrival cutscene ends
    ; `putActorInRoom(2,2); putActor(2,141,128)` — placing the monkey on the
    ; island map from inside room 020 — and room 021's jungle-exit handler
    ; does the same on its way out.  Both assign the room BEFORE the
    ; transition, so a wipe here ate the assignment every time and the map
    ; monkey never appeared (and room 021 stayed unreachable, since its
    ; verb script gates on the monkey's wander script running).
    lda     _current_room
    sta     ACTOR_ROOM_TABLE
    lda     VM_LDROOM_PRESERVE_ACTORS
    beq     @actor_room_init
    ; A loadRoomWithEgo is MOVING the ego here, so its _room is this room --
    ; even though it travels on the preserve-actor sentinel.  The sentinel is
    ; set (line ~385) only so the default spawn logic leaves _actor_x/y alone;
    ; the real POSITION is resolved in SECTION C, after the entry script,
    ; because that script may have drawObject'd the target object elsewhere.
    ; The _room must NOT wait that long.  ScummVM's o5_loadRoomWithEgo does
    ; `a->putActor(0, 0, room)` BEFORE startScene(), so the entry script sees
    ; the ego already in the new room.
    ;
    ; SCUMM64 set it only in SECTION C's tail, i.e. AFTER runEntryScript.  Room
    ; 072's EN opens `unless (getActorRoom(VAR_EGO) == VAR_ROOM) goto end`,
    ; read the stale previous room, and skipped its whole body -- so LeChuck
    ; (actor 5, placed at the end of that body) never appeared in the ghost
    ; captain's cabin, and the key/compass puzzle had no one to solve it
    ; against.  Diagnosed live: Var[33] still 2 (EN never reached its
    ; `VAR_SENTENCE_SCRIPT = 202` at $004D) and ACTOR_ROOM_TABLE+1 reading 72
    ; only because SECTION C had since written it.
    lda     VM_PENDING_EGO_OBJ_LO
    ora     VM_PENDING_EGO_OBJ_HI
    bne     @actor_room_with_ego
    ; Plain preserve mode (script-driven o5_loadRoom): keep the ego's _room as
    ; it IS -- do not touch ACTOR_ROOM_TABLE+1.  ScummVM keeps Actor::_room
    ; across startScene, so the last putActorInRoom(ego) wins, including one
    ; made by the OLD room's exit script, which runs inside this change.
    ; SCUMM64 used to restore the room OP_LDROOM had snapshotted, on the claim
    ; that it "writes the value already there".  Not when an exit script
    ; moves the ego: MI2 room 59 (the cliff view, entered by SC_055's
    ; loadRoom while the ego is put in 59 by its EN) puts the ego back in 58
    ; on exit; the restore made it 59 again, the seagull cutscene's end
    ; (SC_018 actorFollowCamera(ego)) then switched the view back to 59 with
    ; SC_055 gone, and the player was stuck there.
    lda     #0
    sta     VM_LDROOM_PRESERVE_ACTORS
    beq     @actor_room_done        ; always
@actor_room_with_ego:
    lda     #0
    sta     VM_LDROOM_PRESERVE_ACTORS
@actor_room_init:
    lda     _current_room
    EGO_STA_TAB ACTOR_ROOM_TABLE
@actor_room_done:

    ; Bind sprite slots for actors whose _room is already this room.  Needed
    ; only since the table became persistent — see _npc_seed_room_slots
    ; (game/drain_putact.s) for why room 002's monkey has no other way in.
    jsr     _npc_seed_room_slots

    ; Forget every actor's posted chore (romcall.h ACTOR_CHORE).  The chore
    ; consumers (planted driver, ego throw, sprite chores) act on a NEW post
    ; or, the first time they see an actor in this room, on whatever chore is
    ; already there — so this must run BEFORE the entry script, whose own
    ; animate() calls are exactly the ones to honour.  Without it a chore from
    ; an earlier visit replays on re-entry (the old latch re-fired room 36's
    ; meat throw that way).  Serials are left alone: a consumer that already
    ; knows an actor keeps comparing against them.  Pending direction
    ; commands (ACTOR_FACING) go too: a turn left over from the old room
    ; must not face an actor bound here later.
    ; The limb compositor keeps each actor's last post, though (game/lc_draw.s
    ; _lc_keep): SCUMM keeps an actor's limbs across rooms.
    ; A post made AFTER the change was queued stays: SCUMM's loadRoom is
    ; synchronous, so a script that moves on in the same tick already posts
    ; into the new room (SC_044: followCamera(10) ... animate(10,3), the
    ; dam's river ride) — the deferred change must not eat it.  The VM
    ; snapshots CHORE_SERIAL into VM_ROOMCHG_SERIAL when it queues the change;
    ; a post's serial is ++CHORE_SERIAL, so newer = (ser - snap) in 1..127.
    ldx     #15
@chore_clr:
.if GAME_LIMB_COMP
    lda     ACTOR_CHORE,x
    cmp     #ACTOR_CHORE_NONE
    beq     :+
    sta     _lc_keep,x
:
.endif
    lda     ACTOR_CHORE,x
    cmp     #ACTOR_CHORE_NONE
    beq     @chore_drop
    lda     ACTOR_CHORE_SER,x
    sec
    sbc     VM_ROOMCHG_SERIAL
    beq     @chore_drop             ; at or before the request
    bpl     @chore_keep             ; newer: posted into this room
@chore_drop:
    lda     #ACTOR_CHORE_NONE
    sta     ACTOR_CHORE,x
@chore_keep:
.if GAME_EGO_DYNAMIC
    lda     ACTOR_FACING,x          ; a turn posted for an actor with no sprite:
    cmp     #$FF                    ;   its remembered facing
    beq     :+
    sta     EGO_FACE,x
:
.endif
    lda     #ACTOR_CHORE_NONE
    sta     ACTOR_FACING,x
    dex
    bpl     @chore_clr
    ; ...and the talking actor (ScummVM startScene's stopTalk runs in the OLD
    ; room; posting its stop chore now would land in this one).  A = $FF.
    sta     _talk_anim_actor

    ; -----------------------------------------------------------------
    ; ScummVM startScene: showActors() -> Actor::showActor() ->
    ; adjustActorPos(), and it runs BEFORE runEntryScript (room.cpp, 247
    ; vs 254).  So an actor that is in the new room is never left off-box
    ; when the entry script runs, and its _walkbox always names a box in
    ; THIS room.
    ;
    ; The gate is ScummVM's isInCurrentRoom(), not the preserve-mode flag.
    ; A preserve-mode entry that also moved the ego here — putActorInRoom
    ; + putActor + followCamera, which is the island-map screen-to-screen
    ; idiom (SC_034) — is exactly that showActor path and must adjust.
    ; Gating it off left the ego outside every box, so getActorWalkBox fell
    ; back to the stored WS_CURRENT_BOX, which still held an index from the
    ; PREVIOUS room: room 4's box 21 answered a room-2 query, and room 2
    ; has 13 boxes and picks its walk region with `> 8`.  Every map screen
    ; came up in the wrong region.  (Traced: VMTRACE record #030,
    ; GETACTWALKBOX -> 21 in a 13-box room.)
    ;
    ; A preserve-mode entry that did NOT move the ego (bare loadRoom, e.g.
    ; SC_120's world map) still skips it: the ego is in another room, stays
    ; hidden, and keeps its coordinates and box exactly as before.
    ; -----------------------------------------------------------------
    EGO_LDA_TAB ACTOR_ROOM_TABLE
    cmp     _current_room
    bne     @no_spawn_adjust
    jsr     _ego_adjust_pos
@no_spawn_adjust:

    ; Sentinel for SECTION B.5: a room is now loaded, so subsequent
    ; calls into game_change_room can run the outgoing EX script.
    lda     #1
    sta     _prev_room_loaded

    ; -----------------------------------------------------------------
@walkbox_flags_seed:
    ; Populate WALKBOX_FLAGS ($186E) from the bundle walkdata. Each box
    ; carries a SCUMM flags byte at offset BOX_FLAGS_OFF=8; bit 7 marks
    ; the box INVISIBLE (BFS skips it). SECTION A's memset(0) left the full
    ; 64 bytes zero, so any box we don't iterate remains 0 (unlocked) — we
    ; just overwrite slots 0..count-1.
    ; Walkdata layout at $CF1A-$CF1B pointer: {count:u8, boxes_lo, boxes_hi}.
    ;
    ; Placed HERE, not back in SECTION B next to the bundle load, for the same
    ; reason as _obj_seed_untouchable below: it must run AFTER _load_view and
    ; BEFORE the entry script.  After, because BOX_FLAGS now lives at $186E,
    ; inside the region the rom_copier view sweep used to clear on every
    ; non-fullscreen LDROOM (the blob is dead today — build_crt.py calls it
    ; "unused; layout ballast", and a 2026-09-16 marker test saw 192/192 bytes
    ; of $1B80-$1C3F survive both a single-screen and a wide room load — but
    ; seeding afterwards makes this correct either way, instead of resting on
    ; that).  Before, because the entry script's own setBoxFlags calls must
    ; apply ON TOP of the bundle's static flags, exactly as the class-24 seed
    ; below is overridden by the entry script's setClass.
    ; -----------------------------------------------------------------
    lda     $CF1A
    ora     $CF1B
    beq     @bf_done                ; No walkdata (FULLSCREEN room etc.)
    lda     $CF1A
    sta     ptr1
    lda     $CF1B
    sta     ptr1+1
    ldy     #0
    lda     (ptr1),y                ; box count
    beq     @bf_done
    sta     $1C                     ; box count — ZP scratch (outside cc65 range $02-$1B)
    ldy     #1
    lda     (ptr1),y                ; boxes_lo
    pha
    ldy     #2
    lda     (ptr1),y                ; boxes_hi
    sta     ptr1+1
    pla
    sta     ptr1                    ; ptr1 now → first box

    ldx     #0                      ; box index
@bf_loop:
    ldy     #8                      ; BOX_FLAGS_OFF
    lda     (ptr1),y
    sta     WALKBOX_FLAGS,x         ; WALKBOX_FLAGS[x] = bundle_box[x].flags
    ; Advance ptr1 += 17 (BOX_SIZE — keep in sync with walkbox_asm.s)
    clc
    lda     ptr1
    adc     #17
    sta     ptr1
    bcc     @bf_nohi
    inc     ptr1+1
@bf_nohi:
    inx
    cpx     $1C
    bcc     @bf_loop
@bf_done:

    ; Seed the untouchable mask from static class-24 data for this room's
    ; objects (one bit per current_room_objects index).  Must run after
    ; the bundle load (object list valid) and before SECTION C, so the
    ; entry script's setClass(…,24) toggles apply on top of the seed —
    ; mirrors ScummVM where class data persists from 000.lfl and the
    ; entry script mutates it.  SECTION A's clear above only covers the
    ; transition window.
    jsr     _obj_seed_untouchable

    ; Re-seed EXT2 from the object-state bitset (rom/objbits_rom.s): every
    ; object listed for this room whose bit is set goes back in as state 1,
    ; dirty, so the entry script sees it (getState, the drawObject family
    ; clear) and the entry drain draws it — image-only objects such as room
    ; 11's wreck overlay are in no hotspot list, so nothing else would.  Same
    ; window as the seeds around it: room id + bundle valid, entry script not
    ; yet run.  BEFORE the persist inject below, whose setState then finds
    ; the seeded entry instead of appending a duplicate.
.if OBJBITS_BYTES
    jsr     _rom_objbits_seed
.endif

    ; Re-seed the transient ext_state table from the persistent overlay
    ; (allowlisted ids >= 58 with non-zero persisted state present in this
    ; room) so the initial objimg draw + dirty machinery render them —
    ; SECTION A's $1ECF clear wiped the transient tier, and original SCUMM
    ; draws object images straight from its global state table.  Must run
    ; after the bundle load (object list valid, like the seed above) and
    ; before SECTION C / the initial objimg_draw_room.  See
    ; gfx/conv_persist.s.
    jsr     _rom_persist_inject

    ; Set vm_script_base from room_scripts_base
    ; Write to SCRIPT_BASE ($CF72/$CF73) and mirror to ROOM_SCRIPTS_BASE ($CF70/$CF71)
    lda     VM_ROOM_SCRIPTS_LO
    sta     VM_SCRIPT_BASE_LO
    sta     VM_ROOM_SCRIPTS_LO
    lda     VM_ROOM_SCRIPTS_HI
    sta     VM_SCRIPT_BASE_HI
    sta     VM_ROOM_SCRIPTS_HI

    ; ==================================================================
    ; SECTION C: Entry scripts
    ; ==================================================================

.ifdef VMTRACE
    ; DEBUG (make VMTRACE=1): arm the one-shot opcode trace ring so it
    ; captures this room's entry script from its very first opcode.  Armed
    ; here rather than poked from the monitor because the window that matters
    ; is the entry script itself, and racing a poke against it is exactly the
    ; kind of contaminated measurement this hook exists to replace.
    ; Index 0 = armed and empty; $FF = disarmed.  See vm/vmtrace.inc.
    lda     #0
    sta     VMTRACE_INDEX
.endif
.ifdef ORPHANTRACE
    ; DEBUG (make ORPHANTRACE=1): arm the orphan lifecycle ring here for the
    ; same reason the opcode ring is armed here -- the window that matters
    ; starts at a room entry, and the ring fills and stops rather than
    ; wrapping (orphantrace.inc).  Re-arming on EVERY room change is what
    ; makes the repro work: the last entry to the deck arms a clean ring, so
    ; the 192 records it keeps are the first ~16 sentences issued there,
    ; which is where the orphan count does all of its growing before it
    ; saturates at ~5.
    lda     #0
    sta     ORPHANTRACE_INDEX
.endif
    RUN_ROOM_HOOK 28            ; VAR_ENTRY_SCRIPT, before the room's EN
    ; Trigger entry script if present (may start cutscene)
    lda     ROOM_ENTRY_SCRIPT_HI
    cmp     #$FF
    bne     @has_entry
    lda     ROOM_ENTRY_SCRIPT_LO
    cmp     #$FF
    bne     @has_entry
    jmp     @no_entry_script        ; out of branch range
@has_entry:
    ; rom_vm_start_script(slot=0, offset)
    ; cc65 calling: offset in A:X (fastcall last param), slot pushed
    lda     #0
    jsr     pusha               ; push slot=0
    lda     ROOM_ENTRY_SCRIPT_LO
    ldx     ROOM_ENTRY_SCRIPT_HI
    jsr     _rom_vm_start_script

    ; Capture the slot vm_find_and_init_slot actually chose for the entry
    ; script (NOT necessarily 0).  SECTION C dispatches ONLY this slot during
    ; settle (see below) — reuse B5_EX_SLOT, since B.5 has finished.
    lda     LAST_INIT_SLOT          ; $CFDC
    sta     B5_EX_SLOT

    ; Loop: run VM ticks and process PUTACTs (max 10 iterations)
    lda     #0
    sta     TEMP_LOOP_I
    sta     TEMP_SAW_PUTACT

@entry_loop:
    lda     TEMP_LOOP_I
    cmp     #10
    bcs     @entry_loop_done

    ; Stop once the entry script is no longer RUNNING — same guard as B.5.
    ; The saw_putact rule below asks for one more pass after any pass that
    ; drained a PUTACT, including the pass in which the script STOPPED.
    ; vm_slot_stop zeroes the PC, and every entry script sits at offset 0,
    ; so that extra pass replayed the entry script from the top in a dead
    ; slot: room 61 (from the forest) re-applied RoomScroll(160,160), died
    ; at its breakHere, and pinned the camera to the left third.  Only
    ; INACTIVE ends the settle: unlike B.5, this loop has always driven a
    ; WAITING / DELAYED entry slot onward, and that is left as it was.  Lost
    ; on 2026-05-29, when the settle replaced _rom_vm_tick (RUNNING slots only) with the
    ; single-slot runner.
    jsr     b5_slot_running         ; A = STATE
    tay                             ; Z = (STATE == SLOT_INACTIVE)
    beq     @entry_loop_done

    ; SCUMM-faithful entry settle: run ONLY the room's entry script (single
    ; slot), exactly as SECTION B.5 runs only the exit script.  Resuming the
    ; full scheduler here (the old `_rom_vm_tick`) also re-dispatched the
    ; conversation global that just executed its own in-script loadRoom — and
    ; that global's per-slot bank byte (slot_base+6) is transiently 0 at this
    ; instant, so its opening PRINT skips the 0xFE global-message routing in
    ; vm_rom.c and is mis-dispatched to get_room_message() against the new
    ; (message-less) room, dropping the NPC's opening line.  Letting that
    ; global resume in the MAIN loop instead — after the transition fully
    ; settles — gives it a valid slot bank and the line renders.  Mirrors
    ; ScummVM startScene running the room's entry script alone, not the whole
    ; scheduler.
    lda     B5_EX_SLOT
    jsr     _rom_vm_run_exit_slot
    ; VAR_ENTRY_SCRIPT2 runs once, right after the EN's FIRST pass: ScummVM's
    ; runEntryScript runs the EN nested to its first yield and then the hook,
    ; so a hook may write what the EN reads after its first breakHere (MI1's
    ; SC_006 Var[113], read by the forest EN).  The later settle passes stand
    ; in for later frames.
    lda     TEMP_LOOP_I
    bne     @entry_hook_done
    jsr     run_entry_hook2
@entry_hook_done:

    ; A script posted a message during room entry (e.g. a conversation
    ; global's opening line, PRINTed right after its in-script loadRoom).
    ; The message render and the WAIT_MESSAGE gate both live in the main
    ; loop (vm_msg_tick.s), not in this settle loop — so if we keep
    ; ticking here the script parks at WAIT_MESSAGE, the dialogue engine
    ; races ahead, and the line is never drawn ("opening line lost").
    ; Stop settling the moment a message is pending and hand display back
    ; to the main loop.  Engine-agnostic: no script/room/object named.
    lda     VM_PENDING_MSG
    cmp     #$FF
    bne     @entry_loop_done

    ; Check vm_pending_room
    lda     VM_PENDING_ROOM
    bne     @entry_loop_done

    ; Process pending setstate
    jsr     _process_pending_setstate

    ; Process pending getstate
    lda     VM_GETSTATE_RESULT
    cmp     #$FF
    bne     @skip_getstate
    lda     VM_GETSTATE_OBJ_LO
    ora     VM_GETSTATE_OBJ_HI
    beq     @getstate_zero
    lda     VM_GETSTATE_OBJ_LO
    ldx     VM_GETSTATE_OBJ_HI
    jsr     _obj_get_state_val
    jmp     @getstate_store
@getstate_zero:
    lda     #0
@getstate_store:
    sta     VM_GETSTATE_RESULT
    lda     #0
    sta     VM_GETSTATE_OBJ_LO
    sta     VM_GETSTATE_OBJ_HI
@skip_getstate:

    ; Drain PUTACT queue: drain_putact_queue(0) — returns count in A
    lda     #0
    jsr     _drain_putact_queue
    ; ...then apply a runtime putActorAtObject (OP_WALKOBJ, actor bit 7) the
    ; entry script issued, at the same point its static putActor twin lands.
    ; Left to the main loop, the walk-to-object drain would take it first and
    ; drop it (room 39's LS_204 cave teleport; drain_putact.s).
    ; The count is preserved for the saw_putact logic below.
    pha
    jsr     _drain_putact_and_put
    pla
    beq     @qcount_zero
    ; qcount != 0 → saw_putact = 1
    lda     #1
    sta     TEMP_SAW_PUTACT
    jmp     @entry_next
@qcount_zero:
    lda     TEMP_SAW_PUTACT
    bne     @entry_loop_done
@entry_next:
    inc     TEMP_LOOP_I
    jmp     @entry_loop

@entry_loop_done:
    jmp     @entry2_done            ; ran after the EN's first pass
@no_entry_script:
    jsr     run_entry_hook2         ; no EN: right after VAR_ENTRY_SCRIPT
@entry2_done:

    ; ==================================================================
    ; SECTION C.5: Deferred ego spawn (loadRoomWithEgo sentinel path)
    ;
    ; If the LDROOM was issued by a loadRoomWithEgo (sentinel $FFFE in
    ; spawn_x at entry), VM_PENDING_EGO_OBJ_LO/HI now holds the obj_id
    ; whose runtime walk_x/walk_y should determine ego placement.
    ; Mirrors ScummVM's o5_loadRoomWithEgo: after startScene() runs the
    ; entry script (which may have drawObject'd the target object to a
    ; new on-screen position), call getObjectXYPos(obj) and putActor
    ; ego at that walk pos. Without this, ego spawns at the OBHD-static
    ; walk_x even in metarooms where the entry script repositioned the
    ; object — e.g. entering forest pseudo-room 218 via the map's fork
    ; lands ego at x=21 instead of x=148+ where path 668 now lives.
    ; ==================================================================
    lda     VM_PENDING_EGO_OBJ_LO
    ora     VM_PENDING_EGO_OBJ_HI
    bne     :+
    jmp     @no_pending_ego
:
    ; v4: `if (!_egoPositioned) putActor(obj's walk point)`.  An entry script
    ; that placed the ego keeps him there (room 65's climb down the ladder).
    ; Camera, follow and the walk-to below apply either way.
    lda     EGO_POSITIONED
    bne     @match_room

    ; Walk current_room_objects ($CF18 LE ptr), 11 bytes per entry,
    ; terminated by obj_id == 0. Match VM_PENDING_EGO_OBJ_LO/HI against
    ; each entry's obj_id (bytes 0/1). On match, copy walk_x (bytes 8/9)
    ; → _actor_x, walk_y (byte 10) → _actor_y. ptr1 used as the scan
    ; pointer; safe here because room-change is between any ptr1 user.
    lda     $CF18
    sta     ptr1
    lda     $CF19
    sta     ptr1+1
    ora     ptr1                    ; null pointer check
    bne     :+
    jmp     @ego_done
:

@ego_scan:
    ldy     #0
    lda     (ptr1),y                ; obj_id lo
    sta     TEMP_LOOP_I             ; reuse temp (entry-loop is done)
    iny
    lda     (ptr1),y                ; obj_id hi
    ; end marker: both bytes zero
    ora     TEMP_LOOP_I
    bne     :+
    jmp     @ego_done
:

    ; Compare with pending obj_id.  @ego_next is now placed right after this
    ; block so both branches resolve as 2-byte in-range branches (vs the old
    ; 5-byte `beq :+; jmp @ego_next` far-jump trick that was needed when the
    ; match body sat between the comparisons and @ego_next).  Match path
    ; reaches the body via an explicit `jmp @match_body` below.
    lda     TEMP_LOOP_I
    cmp     VM_PENDING_EGO_OBJ_LO
    bne     @ego_next
    ldy     #1
    lda     VM_PENDING_EGO_OBJ_HI
    and     #EGO_OBJ_ID_HI_MASK     ; strip the walk-armed flag (bit 6)
    cmp     (ptr1),y
    bne     @ego_next
    jmp     @match_body

@ego_next:
    ; ptr1 += 11; loop back to @ego_scan.  Same effect as the trailing
    ; @ego_next we used to have at the end of C.5, but in-range so the
    ; carry-handling can use a 2-byte `bcc @ego_scan` instead of the
    ; old `bcs :+; jmp @ego_scan` trampoline.
    clc
    lda     ptr1
    adc     #11
    sta     ptr1
    bcc     @ego_scan
    inc     ptr1+1
    jmp     @ego_scan

@match_body:
    ; Match: copy walk_x (offset 8/9) → _actor_x (16-bit), walk_y (offset 10) → _actor_y
    ldy     #8
    lda     (ptr1),y
    sta     _actor_x
    iny
    lda     (ptr1),y
    sta     _actor_x+1
    ldy     #10
    lda     (ptr1),y
    sta     _actor_y
    lda     #0
    sta     _actor_y+1

@match_room:
    ; Re-seed the per-actor room-table entry for ego ($1CD1 = actor 1).
    ; SECTION A's preserve-actor path leaves $1CD1 from before; ScummVM
    ; faithful behavior puts ego in the current room when loadRoomWithEgo
    ; resolves.
    lda     _current_room
    EGO_STA_TAB ACTOR_ROOM_TABLE
    lda     EGO_POSITIONED
    bne     @ego_done               ; the clamp below is for the spawn only

    ; (An AABB rom_walk_snap used to sit here — ego lands at obj 668's
    ; drawObject-shifted walk_x=169, past the 160-wide room and outside box
    ; 5's [101..161] range.  It is now redundant: C.5.5's _ego_adjust_pos
    ; does the same job quad-faithfully, and does it AFTER the clamp below,
    ; which could otherwise push ego back out of the box this snap found.)

    ; Clamp actor_x into the visible area so the sprite renders fully on
    ; screen.  Forest box 5 stretches to game x=161 (1 past room_width=160),
    ; and the snap correctly lands ego at the box's right edge — but with
    ; sprite center == game x, the 24-px sprite needs ~12 px of margin
    ; either side to be fully visible.  Use 13 px to also clear the half-
    ; pixel rounding in game→sprite (sprite_x = game_x*2 + 24).
    ; Right edge: if actor_x >= room_width - 13, clamp to room_width - 13.
    ;   room_width-13 = 160-13 = 147 for 058 forest.
    ; Left edge: same shape (rare in metaroom case, but symmetric).
    ; 16-bit compare against room_width.
    ;
    ; SKIPPED when a walk-to follows (bit 6 of VM_PENDING_EGO_OBJ_HI): SCUMM
    ; starts the ego at the object's walk point — often just off-screen in
    ; the doorway — and the walk brings it into view.  Clamping moved the
    ; start PAST the walk target: room 35 -> 33 does loadRoomWithEgo(436, 33,
    ; 992, 114), walk point 511 was clamped to 491 (room_width 504 - 13), so
    ; the "walk left out of the archway" became a 1-px step RIGHT and the ego
    ; arrived facing east instead of west.
    ; Off per game (game.json limits.spawn_edge_clamp = false; see
    ; gen_game_limits.py): the clamp moves the ego's real position, which
    ; getDist then measures (Zak's Shuttle Bug glove compartment).
.if GAME_SPAWN_EDGE_CLAMP
    bit     VM_PENDING_EGO_OBJ_HI   ; V = bit 6 = walk-to armed
    bvs     @match_apply_camera
    lda     _actor_x+1
    bne     @clamp_right_check   ; high byte set → likely >= 256, clamp
    lda     _actor_x
    cmp     #13
    bcs     @check_right
    ; actor_x < 13 → clamp to 13 (_actor_x+1 already 0 from the `bne
    ; @clamp_right_check` above, so no need to re-store it — saves 5 bytes)
    lda     #13
    sta     _actor_x
    jmp     @match_apply_camera
@check_right:
@clamp_right_check:
    ; compare actor_x against (room_width - 13)
    sec
    lda     _room_width
    sbc     #13
    sta     TEMP_LOOP_I            ; right_limit lo
    lda     _room_width+1
    sbc     #0
    sta     TEMP_SAW_PUTACT        ; right_limit hi  (reused temp; entry done)
    ; if (actor_x <= right_limit) ok
    lda     _actor_x+1
    cmp     TEMP_SAW_PUTACT
    bcc     @match_apply_camera
    bne     @clamp_to_right
    lda     _actor_x
    cmp     TEMP_LOOP_I
    bcc     @match_apply_camera
    beq     @match_apply_camera
@clamp_to_right:
    lda     TEMP_LOOP_I
    sta     _actor_x
    lda     TEMP_SAW_PUTACT
    sta     _actor_x+1

    jmp     @match_apply_camera
.endif

@match_apply_camera:
    ; Match-success join point.  All in-block exits target this label
    ; (the existing 2-byte branches were in-range only after the loop
    ; restructure above).  Falls straight through to @ego_done so the
    ; pending-clear runs on every C.5 outcome; the actual scroll/view
    ; refresh happens in SECTION C.6 below using the now-final _actor_x.
@ego_done:
    ; Consume the pending state regardless of match outcome (no spin on
    ; a missing obj_id; mirrors the silent-tolerance shape of other VM
    ; comm slots).
    lda     #0
    sta     VM_PENDING_EGO_OBJ_LO
    sta     VM_PENDING_EGO_OBJ_HI

    ; ...and the camera.  o5_loadRoomWithEgo ends, AFTER startScene ran the
    ; entry script, with `camera._cur.x = ego.x; setCameraFollows(ego)`, so
    ; an entry script's setCameraAt/panCamera only lasts until it returns.
    ; Both clear follow here, and the pending setCameraAt would still land
    ; on the next frame: Loom room 5's EN `setCameraAt(400)` pinned the
    ; camera with the ego free to walk out of view.  C.6 below centres the
    ; scroll on the final _actor_x.
    sta     VM_CAMERA_PANNING
    sta     VM_PENDING_SETCAMERA
    EGO_LDA
    sta     VM_CAMERA_FOLLOW

    ; ==================================================================
    ; SECTION C.5.5: adjustActorPos for the loadRoomWithEgo path
    ;
    ; Mirrors ScummVM's v5-6 tail of startScene():
    ;     if (a && !_egoPositioned) { getObjectXYPos(objectNr, x, y);
    ;                                 a->putActor(x, y, _currentRoom); }
    ; — a putActor issued AFTER runEntryScript, so the entry script's
    ; drawObject repositioning is accounted for.  C.5 above resolved the
    ; object's runtime walk_x/walk_y and then clamped x into the visible
    ; area; that clamp can push the position back out of the box C.5's
    ; own snap found, so the adjust has to be the LAST thing to touch
    ; _actor_x — and it has to run before C.6 derives scroll_x from it.
    ;
    ; No preserve-mode gate: this path only runs when the LDROOM carried a
    ; loadRoomWithEgo sentinel, which IS a putActor by definition.
    ; ==================================================================
    jsr     _ego_adjust_pos
@no_pending_ego:

    ; ==================================================================
    ; SECTION C.6: Wide-room scroll + view + mask (deferred from @wide_branch)
    ;
    ; Original placement in SECTION B computed scroll_x against PARAM_SX
    ; (or, in preserve mode, against the prior-room _actor_x) — both of
    ; which can be stale relative to the *final* ego position when the
    ; LDROOM used the sentinel-form loadRoomWithEgo (SECTION C.5 then
    ; overwrites _actor_x from the target obj's runtime walk_x).  Loading
    ; the wide view at a stale scroll_x and then snapping was perceptibly
    ; slow on real C64 (~half a second per view load); rendering exactly
    ; once at the final scroll is the only acceptable shape.
    ;
    ; Single-screen rooms already handle their own scroll_x=0 init at
    ; @after_single_view, so the check below skips this block for them.
    ; ==================================================================
    lda     SCROLL_ENABLED
    bne     :+
    jmp     @wide_setup_done
:
    ; Copy the final _actor_x into PARAM_SX so the inlined scroll calc
    ; works against it unchanged.  Boot/normal LDROOM paths leave
    ; _actor_x already equal to the spawn coords (SECTION A's spawn
    ; logic at lines ~568-606), preserve mode keeps the prior position,
    ; and sentinel loadRoomWithEgo has it set by C.5 above — all three
    ; cases pre-resolved, so a single source is enough.
    ;
    ; ...but only when the ego is actually IN the room.  ScummVM's v4/v5
    ; startScene resets the camera to _screenWidth/2 (scroll 0) and nothing
    ; re-centres it unless a script moves or follows the camera.  A plain
    ; script loadRoom (preserve mode) leaves the ego in the previous room,
    ; and his stale x scrolled the new view: the ending's fireworks vista
    ; (SC_134 loadRoom(10) -- no camera call) opened half on the Melee view,
    ; half on the Lucasfilm logo.  ACTOR_ROOM_TABLE+1 was settled above for
    ; every entry path (normal spawn, loadRoomWithEgo, preserve).
    ; The camera reset above arms follow-the-ego by default; with the ego
    ; elsewhere that re-scrolled to his stale x on the very next frame, so
    ; drop it too (ScummVM leaves kNormalCameraMode until loadRoomWithEgo or
    ; an explicit actorFollowCamera, which re-arms it via OP_FOLLOWCAM).
    ;
    ; With the ego elsewhere, the script that loaded the room usually places
    ; the camera itself, right after its loadRoom (MI1's intro SC_149:
    ; loadRoom(10); setCameraAt(480)).  In ScummVM it runs on in the same
    ; slice, so the first frame is already at 480.  Here LDROOM yields first,
    ; and the setCameraAt lands a full main-loop pass later (~0.7 s on the
    ; logo room), so the scroll-0 view below was on screen in between: the
    ; island's left half, then the logo, then the island again.  Keep the
    ; display off (_view_hold, honoured by switch_to_bitmap) until the
    ; caller has had its tick: main_loop.s releases it after the next VM tick when
    ; no setCameraAt is pending, else after the setCameraAt redraw.
.if GAME_EGO_DYNAMIC
    ; The camera follows another actor (an NPC cutscene): start on it.
    lda     VM_CAMERA_FOLLOW
    beq     @c6_no_npc
    cmp     VM_EGO_BOUND
    beq     @c6_no_npc
    jsr     cam_follow_x
    lda     cam_x
    sta     PARAM_SX_LO
    lda     cam_x+1
    jmp     @c6_sx_have
@c6_no_npc:
.endif
    EGO_LDA_TAB ACTOR_ROOM_TABLE
    cmp     _current_room
    beq     @c6_ego_here
    lda     #$2B                ; bitmap mode, DEN off: blank the display now
    sta     $D011
    sta     _view_hold          ; nonzero = hold
    lda     #0
    sta     VM_CAMERA_FOLLOW
    beq     @c6_sx_zero         ; always (A = 0)
@c6_ego_here:
    lda     _actor_x
    sta     PARAM_SX_LO
    lda     _actor_x+1
.if GAME_EGO_DYNAMIC
@c6_sx_have:
.endif
    sta     PARAM_SX_HI

    ; scroll_x = (PARAM_SX > 80) ? PARAM_SX - 80 : 0
    lda     PARAM_SX_HI
    bne     @c6_sx_positive     ; hi != 0 → spawn_x > 255 > 80
    lda     PARAM_SX_LO
    cmp     #81
    bcs     @c6_sx_positive
    ; PARAM_SX <= 80
@c6_sx_zero:
    lda     #0
    tax
    beq     @c6_sx_set          ; always taken
@c6_sx_positive:
    lda     PARAM_SX_LO
    sec
    sbc     #80
    sta     SCROLL_X_LO
    lda     PARAM_SX_HI
    sbc     #0
    sta     SCROLL_X_HI
    ; Clamp: if scroll_x > room_width - 160, set scroll_x = room_width - 160
    lda     _room_width
    sec
    sbc     #160
    pha                         ; save max_lo
    lda     _room_width+1
    sbc     #0
    tax                         ; X = max_hi
    cpx     SCROLL_X_HI
    bcc     @c6_sx_clamp
    bne     @c6_sx_fine
    pla                         ; A = max_lo
    cmp     SCROLL_X_LO
    bcs     @c6_sx_fine2
    bcc     @c6_sx_set          ; C clear: A = max_lo, X = max_hi (clamp)
@c6_sx_clamp:
    pla                         ; reached via bcc: C still clear
    bcc     @c6_sx_set          ; A = max_lo, X = max_hi
@c6_sx_set:
    sta     SCROLL_X_LO
    stx     SCROLL_X_HI
    jmp     @c6_sx_fine2        ; skip pla — nothing pushed on this path
@c6_sx_fine:
    pla                         ; discard max_lo
@c6_sx_fine2:
    ; Load the wide view at the now-final scroll position
    jsr     _load_wide_view

    ; A new room: whatever window the $C000 buffer holds is another room's,
    ; so the loader must rebuild it rather than roll a column from it.
    lda     #$FF
    sta     _wide_mask_slice_off
    ; Load wide mask: load_wide_mask(byte_offset, enable), byte_offset =
    ; scroll_x >> 3 over all 16 bits.  Shifting SCROLL_X_LO alone loaded the
    ; slice for scroll_x & 255: entering room 033 at the Scumm Bar door
    ; (scroll 276) got slice 2, not 34, and the ego stood fully masked until
    ; a camera move reloaded it (main_loop.s's per-column check).
    lda     SCROLL_X_LO
    ldx     SCROLL_X_HI
    jsr     shrax3
    jsr     pusha
    lda     #1
    jsr     _load_wide_mask
@wide_setup_done:

    ; Draw object images over the freshly-loaded room view.  Both single-screen
    ; and wide paths converge here with the bitmap live, obj_state populated by
    ; the entry-script settle, and sprites not yet enabled.  Wide rooms translate
    ; each cell's global column to a screen column via the current scroll_x;
    ; coarse-scroll repaints happen later via _objimg_draw_column (main_loop.s).
    ;
    ; Two passes: (1) the static genuine default-ON set (objects whose ScummVM
    ; state nibble is on with no script — MI1 = ~just obj 711); (2) the LIVE set
    ; the boot/entry scripts turned on via setState (active anim frame, closed
    ; door, etc.).  Pass 2 is what populates each room now that the default-ON
    ; nibble was corrected (it no longer over-draws every image object).
    ; Pass 2 is _objimg_draw_live below: it walks the room's OG row, not the
    ; hotspot list, so image-only objects (room 15's full lake) come back too.
    jsr     _objimg_draw_room
    ; Drain the objimg dirty bits the entry settle armed, pre-frame and
    ; BEFORE the reveal pass: synthetic objimg objects (e.g. presence-gated
    ; bitmap actors, set by the settle's putActorInRoom via drain_putact.s)
    ; are OG-index-only — the reveal below never draws them, so without this
    ; they'd pop in one main-loop tick after the room is already visible.
    ;
    ; The drain used to mix draws and erases in id order, so an erase's
    ; background half could blanket a cell another object had just been drawn
    ; into (deserted bar: pirate objs 341-343's bg restore covers mug 24's
    ; cells), and this ordering was also what papered over it — the reveal
    ; repainted afterwards, so draws won.  objimg_dirty.s now runs erases and
    ; draws as separate passes, which fixes it at the source; the reveal no
    ; longer has to be the repair.  (It was the visible repair: once the
    ; reveal itself was fixed, the mugs FLASHED here — drawn,
    ; blanketed, redrawn.)
    jsr     _objimg_draw_dirty
    jsr     _objimg_draw_live       ; every live object of the OG row, not positioned
    ; Seed the planted-bitmap anim driver SYNCHRONOUSLY, before the frame is
    ; seen: anim_tick detects the room change, resets its slots and gives
    ; every row its first pass (rest established, a chore the entry script
    ; already posted drawn) — without this that waits for the next main-loop
    ; tick, one visible frame of the default-ON rest pose.
    jsr     _anim_tick

    ; ==================================================================
    ; SECTION D: Post-load setup
    ; ==================================================================

    ; Freeze non-global scripts during cutscenes
    lda     VM_CUTSCENE_ACTIVE
    bne     @do_freeze
    jmp     @skip_freeze
@do_freeze:

    ; A cutscene OPENED during this entry needs no re-freeze: OP_CUTSCENE
    ; already froze every script alive at that moment (ScummVM
    ; beginCutscene -> freezeScripts), and what the entry started after it
    ; must keep running.  Room-local slots were all killed by this room
    ; change, so a room-local slot (bank 0 or ROOM_SCRIPT_BANK, as the loop
    ; below tells them apart) that owns a cutscene opened it here.  The
    ; freeze stays for a cutscene inherited from a surviving global.
    ; MI1 room 83: EN CALLs LS_203, which opens the cutscene and CALLs
    ; LS_202 (the ghost ship) nested to its first breakHere; re-freezing
    ; LS_202 here left LS_203 polling isScriptRunning(202) forever.  The
    ; EN-owned exemption below is the slot-0 case of the same rule.
    ldx     #15
@own_scan:
    cpx     #8
    bcs     @own_hi
    lda     VM_CUTSCENE_OWNER
    jmp     @own_test
@own_hi:
    lda     VM_CUTSCENE_OWNER_HI
@own_test:
    and     vd_bit_masks,x
    beq     @own_next
    lda     vd_slot_base_lo,x
    sta     ptr1
    lda     vd_slot_base_hi,x
    sta     ptr1+1
    ldy     #6                   ; bank offset
    lda     (ptr1),y
    beq     @own_local
    cmp     ROOM_SCRIPT_BANK
    bne     @own_next            ; a global owns it: keep looking
@own_local:
    jmp     @skip_freeze
@own_next:
    dex
    bpl     @own_scan

    ; Build split freeze masks (F2′).  Both halves: global-script bits
    ; plus cutscene-owner bits.  Slots flagged in either are exempt from
    ; the cutscene freeze loop below (matching ScummVM's freezeResistant
    ; behaviour for global scripts, plus the cutscene-owning slot itself).
    lda     VM_SLOT_FREEZE_PROOF_MASK
    ora     VM_CUTSCENE_OWNER
    sta     FREEZE_TEMP

    ; EN-owned cutscene exemption: when the EN itself issued OP_CUTSCENE
    ; during its startup ticks (VM_CUTSCENE_OWNER bit 0 ⇒ slot 0 = EN owns
    ; it), every slot EN spawned via OP_CALL/OP_START_GLOBAL is a cutscene
    ; helper (e.g. r035 EN's `CUTSCENE; CALL LS_203;
    ; poll IS_SCRIPT_RUNNING; ENDCUTSCENE` pattern from prev_room=34/33).
    ; Re-freezing those helpers deadlocks the poll loop: LS_203 can't
    ; progress, IS_SCRIPT_RUNNING never returns 0, EN spins forever.
    ; FREEZE_TEMP bit 0 captures OWNER bit 0 (and GLOBAL_MASK bit 0, which
    ; is 0 in normal play — slot 0 holds EN, not a global script).
    ; Inherited cross-room cutscenes (slot 0 doesn't own) still run the
    ; freeze — entry-spawned scripts there are background, not helpers.
    lsr     a
    bcs     @skip_freeze
    lda     VM_SLOT_FREEZE_PROOF_MASK_HI
    ora     VM_CUTSCENE_OWNER_HI
    sta     FREEZE_TEMP_HI
    lda     ROOM_SCRIPT_BANK
    sta     FREEZE_BANK_TEMP

    ; Loop over slots 1..VM_NUM_SLOTS_FREEZE-1 (slot 0 = entry script,
    ; intentionally skipped: rom_vm_start_script just started it above and
    ; re-freezing it here would deadlock the entry script before any matching
    ; ENDCUTSCENE could fire).  Per slot: skip if global-masked or owns
    ; cutscene; skip if bank!=0 AND bank!=ROOM_SCRIPT_BANK (true global, not
    ; a streaming room script); else if STATE!=0, OR with $80 to freeze.
    ldx     #1
@freeze_loop:
    cpx     #8
    bcs     @freeze_use_hi
    lda     FREEZE_TEMP
    jmp     @freeze_apply
@freeze_use_hi:
    lda     FREEZE_TEMP_HI
@freeze_apply:
    and     vd_bit_masks,x
    bne     @freeze_next         ; global or cutscene-owner → skip
    lda     vd_slot_base_lo,x
    sta     ptr1
    lda     vd_slot_base_hi,x
    sta     ptr1+1
    ldy     #6                   ; bank offset
    lda     (ptr1),y
    beq     @freeze_do           ; bank=0 (room-local) → freeze
    cmp     FREEZE_BANK_TEMP
    bne     @freeze_next         ; different bank → true global, skip
@freeze_do:
    ldy     #2                   ; state offset
    lda     (ptr1),y
    beq     @freeze_next         ; INACTIVE → skip
    ora     #$80                 ; set freeze bit
    sta     (ptr1),y
@freeze_next:
    inx
    cpx     #VM_NUM_SLOTS_FREEZE
    bne     @freeze_loop
@skip_freeze:

    ; UI draw/clear decision (engine visibility policy — see ui_core.c).
    ; Immediate redraw ONLY when the command UI was already visible
    ; (normal gameplay room change).  Otherwise clear and arm the
    ; deferred restore: the main loop draws after UI_RESTORE_DELAY
    ; scene-inactive frames.  This replaces the old ROOM_LOOKOUT
    ; special case and kills the verb/inventory flash when a scene
    ; chain loads a room before its first CUTSCENE opcode runs.
.if GAME_UI_STRIP_SCRIPT
    ; The scripts own the strip (plan_loom_ega_v3.md M5.8): the cutscene and
    ; entry hooks hide / restore it, and the room load leaves it alone
    ; (roomload_rom.c save/restore_ui_strip).
    jmp     @skip_ui
.endif
    lda     _room_fullscreen
    bne     @skip_ui
.if !GAME_UI_STRIP_VERBS
    ; (ui_strip "verbs": a room loaded mid-cutscene keeps the strip like any
    ; other room load; SC_018's saveVerbs is what hides it.)
    lda     VM_CUTSCENE_ACTIVE
    bne     @clear_ui
.endif
    lda     _ui_cmd_visible
    beq     @defer_ui           ; UI wasn't up → no eager draw
    jsr     _ui_draw
    jmp     @skip_ui
@defer_ui:
    jsr     _ui_clear_area
    lda     #UI_RESTORE_DELAY
    sta     _ui_restore_delay
    jmp     @skip_ui
@clear_ui:
    jsr     _ui_clear_area
@skip_ui:

    ; CRITICAL: clear PARAM_ROOM ($0304) — this address aliases with
    ; VM_START_GSCRIPT_CMD. If left holding the destination room id, the
    ; next vm_tick_phase1 will read it as "start global script <room_id>"
    ; and fire the dialogue-handler entry path with the wrong script.
    ; This caused the SC_028 ghost-slot bug entering the bar (room 28).
    lda     #0
    sta     PARAM_ROOM

    ; Session F: the hovered object lives in a global the game's cursor
    ; script owns (MI1: SC_023's Var[180]; game.json sentence_vars.hover_obj
    ; -> GS_SENT_HOVER_ADDR, 0 = none).  Clear it on room change so the new
    ; room's first findObject tick computes against a fresh slate (without
    ; this, the old room's hovered obj_id can briefly leak into the new
    ; room's sentence line via obj_get_name lookup).
.if GS_SENT_HOVER_ADDR
    lda     #0
    sta     GS_SENT_HOVER_ADDR
    sta     GS_SENT_HOVER_ADDR+1
.endif

    jsr     _ui_update_sentence

    ; Clear blank screen flag AFTER all copiers have run
    lda     #0
    sta     VM_BLANK_SCREEN

    ; Re-enable actor sprites and update positions
    lda     _room_fullscreen
    beq     @normal_room
@fs_sprites:
    ; Fullscreen rooms: cursor only.
    lda     #$01
    sta     VIC_SPR_ENABLE
    rts
@normal_room:

    ; Normal room: compute sprite positions.
    ; X: -12 hires px (= ACTOR_HALF_W game px) — sprite X addresses the
    ; cell's LEFT edge; the costume origin sits at the cell centre column
    ; (must match ego_sprite.s ACTOR_HALF_W and render_costume.py CELL_ANCHOR_X).
    lda     _actor_x
    ldx     _actor_x+1
    jsr     _game_to_sprite_x
    sec
    sbc     #12
    bcs     :+
    dex
:   sta     TEMP_SPRITE_X_LO
    stx     TEMP_SPRITE_X_HI

    ; Y: -41 = ACTOR_FOOT_Y (cell bottom row on actor_y; keep in sync with
    ; ego_sprite.s and npc_masks.s)
    lda     _actor_y
    ldx     _actor_y+1
    jsr     _game_to_sprite_y
    sec
    sbc     #$29
    sta     TEMP_SPRITE_Y_LO
    bcs     :+
    dex
:   stx     TEMP_SPRITE_Y_HI

    ; set_sprite_pos(1, sprite_x, sprite_y)
    lda     #1
    jsr     pusha
    lda     TEMP_SPRITE_X_LO
    ldx     TEMP_SPRITE_X_HI
    jsr     pushax
    lda     TEMP_SPRITE_Y_LO
    ldx     TEMP_SPRITE_Y_HI
    jsr     _set_sprite_pos
    ; set_sprite_pos(2, sprite_x, sprite_y + 21)
    lda     #2
    jsr     pusha
    lda     TEMP_SPRITE_X_LO
    ldx     TEMP_SPRITE_X_HI
    jsr     pushax
    lda     TEMP_SPRITE_Y_LO
    clc
    adc     #21
    pha
    lda     TEMP_SPRITE_Y_HI
    adc     #0
    tax
    pla
    jsr     _set_sprite_pos

    ; Cursor only: the ego's sprites are NOT switched on here.  update_actor
    ; owns the ego's first appearance in a room, and holds it off
    ; (ego_reveal_hold) until the script that loaded the room has had its
    ; post-load tick -- SCUMM's ordering, where the loading script's slice
    ; after loadRoom (and the entry script it ran inside startScene) completes
    ; before the first frame is drawn.  SCUMM64 defers the room change to the
    ; main loop and resumes that script one pass later, so anything it does
    ; to the ego right after its loadRoom -- SC_105 dressing him in CO_110 on
    ; the galley floor, room 020's EN putting him under the sand in CO_072
    ; (the EN runs here in SECTION C, but the ego's setCostume is a mailbox
    ; main_loop.s drains at the end of the pass) -- landed a frame after the
    ; sprites had already shown him standing.  Switching them on here used to
    ; need _ego_room_entry_draw to prefill the cells with this room's frame
    ; and tier; update_actor's forced refresh on its enabling pass does the
    ; same (actor_sprites_were_visible is cleared by the hold), and the tier
    ; comes from its (x, y, room) cache.  The sprites have been off since the
    ; load began, so one more pass is not a visible delay.
    lda     #$01
    sta     VIC_SPR_ENABLE
    rts

; -----------------------------------------------------------------------------
; b5_slot_running — A = slot[B5_EX_SLOT].STATE; Z=1 iff it is SLOT_RUNNING.
; Guards both single-slot settle loops (SECTION B.5 exit, SECTION C entry):
; _rom_vm_run_exit_slot -> vm_run_one_slot does NOT check STATE itself, and
; a stopped slot has PC=0, so driving it again replays the script from its
; first opcode inside an INACTIVE slot.  Clobbers A, X, Y, ptr1.
; -----------------------------------------------------------------------------
b5_slot_running:
    ldx     B5_EX_SLOT
    lda     vd_slot_base_lo,x
    sta     ptr1
    lda     vd_slot_base_hi,x
    sta     ptr1+1
    ldy     #2                      ; SLOT_OFF_STATE
    lda     (ptr1),y
    cmp     #1                      ; SLOT_RUNNING
    rts

; -----------------------------------------------------------------------------
; run_entry_hook2 — VAR_ENTRY_SCRIPT2 (Var[29]), then VAR_WALKTO_OBJ = 0: the
; hook is the last thing ScummVM's startScene runs, and o5_loadRoomWithEgo
; zeroes VAR_WALKTO_OBJ as soon as startScene returns.  Clobbers A, X, Y.
; -----------------------------------------------------------------------------
run_entry_hook2:
    RUN_ROOM_HOOK 29
.if GAME_WALKTO_OBJ_ADDR
    lda     #0
    sta     GAME_WALKTO_OBJ_ADDR
    sta     GAME_WALKTO_OBJ_ADDR+1
.endif
    rts

; Constants in RODATA
.segment "RODATA"

; Spawn-fallback position table: [room_id, x, y] per entry, generated
; from game.json "spawn_fallbacks" (see game_limits.inc)
spawn_table:
    GAME_SPAWN_TABLE
SPAWN_TABLE_END:
