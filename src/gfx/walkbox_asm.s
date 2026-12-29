; SCUMM64 Walk-Box System - Assembly Implementation
; Full pathfinding for ROM execution (Bank 8)
; Replaces walkbox_rom.c
;
; CRITICAL: All temp variables MUST be in RAM, not ROM!
; Use fixed addresses in $CF90-$CFBF range for temps.

; VAR_EGO_ADDR (walk_ignores_boxes).
.include "game_limits.inc"
.include "ego_bound.inc"        ; EGO_*: the actor the ego object represents

.export _walk_init_impl
.export _walk_find_box_impl
.export _walk_find_ego_box_impl
.export walk_stamp_ego_box
.export _walk_npc_box_impl
.export _walk_find_path_impl
.export _walk_snap_impl
.export _walk_snap_aabb_impl
.export _walk_adjust_pos_impl
.export _walk_start_impl
.export _walk_update_impl
; _actor_find_npc_obj_impl export removed

; ============================================================================
; Memory Map (must match walkbox_rom.c and romcall.h)
; ============================================================================

; ROM Parameters
PARAM_X_LO      = $CF00
PARAM_X_HI      = $CF01
PARAM_Y_LO      = $CF02
PARAM_Y_HI      = $CF03
PARAM_RESULT    = $CF08
; Actor coords moved from $CF08-$CF0B to $CF04-$CF07 to avoid scroll_result conflict
PARAM_AX_LO     = $CF04     ; actor_x for walk_start
PARAM_AX_HI     = $CF05
PARAM_AY_LO     = $CF06     ; actor_y for walk_start
PARAM_AY_HI     = $CF07
; BFS box params (moved from $CF04-$CF05 to avoid actor coords conflict)
PARAM_A         = $CF0D     ; start_box for BFS
PARAM_B         = $CF0F     ; end_box for BFS

; Walk Data Pointer (set by bundle loader)
WALKDATA_PTR_LO = $CF1A
WALKDATA_PTR_HI = $CF1B

; Walk State at $CF74+
WS_ACTIVE       = $CF74
; WS_PATH was at $1FA0-$1FAF (16 bytes). That region is now inside the
; main program's BSS ($1DF0-$1FC2 per the c64_4000.cfg linker) and was
; getting silently corrupted by BSS writes (notably _aol_walk_* and
; _actor_obj_map_data), which is what caused "fly across water" on long
; paths — BFS reconstruction plus a 16-node truncation + subsequent BSS
; overwrite yielded a nonsense path. Relocated to the bundle-RAM tail
; ($0A00-$1D00 is freed after room load per vm_fetch.s:71), and grown
; to 32 entries so room 85's 28-hop path fits without truncation.
WS_PATH         = $1FE0     ; 32 bytes: $1FE0-$1FFF
WS_PATH_LEN     = $CF7B
WS_PATH_INDEX   = $CF7C
WS_CURRENT_BOX  = $CF7D
; EGO_BOX_STAMP ($1BEE-$1BF3): where the walker last put the ego and the box it
; had him in — ScummVM's stored Actor::_walkbox.  Written after every slot-0
; walk_update (scroll_dispatch.s), read by walk_find_ego_box_impl.  Room 0 =
; no stamp.  Anything that moves the ego without the walker (putActor, room
; entry, a loaded game) changes x/y or room, so the stamp simply misses.
EGO_BOX_STAMP   = $1BEE         ; x lo, x hi, y lo, y hi, box, room, stepped
WS_WAYPOINT_X_LO = $CF7E
WS_WAYPOINT_X_HI = $CF7F
WS_WAYPOINT_Y_LO = $CF80
WS_WAYPOINT_Y_HI = $CF81
WS_FINAL_X_LO   = $CF82
WS_FINAL_X_HI   = $CF83
WS_FINAL_Y_LO   = $CF84
WS_FINAL_Y_HI   = $CF85

; Phase 2: fractional-slope walk state (per-leg).
; deltaXFactor / deltaYFactor = ScummVM walkdata.deltaXFactor/deltaYFactor (i32 16.16).
; xfrac / yfrac = bottom 16 bits of fixed-point accumulator (u16).
; Locations chosen to avoid collisions with game_change_room PARAM_ROOM block
; ($0304-$030E) and VM SENTENCE_START_CMD ($0308). $CFF1-$CFF7 and
; $CF75-$CF7A (ex-WS_PATH, relocated to $1FA0) are confirmed unreferenced.
ws_dxf          = $CFF1     ; 4 bytes (i32)
ws_dyf          = $CF75     ; 4 bytes (i32)
ws_xfrac        = $CFF5     ; 2 bytes (u16)
ws_yfrac        = $CF79     ; 2 bytes (u16)


; Ego walk speed (game-scale). Written by OP_WALKSPEED (SCUMM actorOps
; SO_STEP_DIST sub-op 2). Replaces the hardcoded ±4 X-dom / ±1 Y-dom
; deltas at calc_movement_factor, so MI1's `actorOps(ego, walkSpeed(2,2))`
; genuinely slows ego down (and lets LS_200's distance poll intercept
; on the Melee bridge). Defaults (8, 2) = SCUMM's, seeded by walk init:
; sx in SCUMM x units (the walker halves it), sy in game rows (y is 1:1).
.export _ego_walk_speed_x
.export _ego_walk_speed_y
_ego_walk_speed_x = $CFC8
_ego_walk_speed_y = $CFC9

; BFS arrays (in RAM)
; NOTE: LOADED_WALKDATA is at $CFA2-$CFA4 (used by ROM bundle loader)
; BFS arrays: 64 bytes each (MAX_WALKBOXES), $1B20-$1BDF, below GSCRIPT_BUF
; at $1C00.  The queue cannot overrun: BFS_VISITED admits each box once.
BFS_QUEUE       = $1BA0     ; 64 bytes ($1BA0-$1BDF)
BFS_VISITED     = $1B20     ; 64 bytes ($1B20-$1B5F)
BFS_PARENT      = $1B60     ; 64 bytes ($1B60-$1B9F)

; Group 1: Walkbox/BFS temps ($03D0-$03DD, after BFS arrays in scratch block)
tmp_box_count   = $03D0
tmp_min_x       = $03D1
tmp_max_x       = $03D2
tmp_min_y       = $03D3
tmp_max_y       = $03D4
bfs_box_count   = $03D5
bfs_boxes_lo    = $03D6
bfs_boxes_hi    = $03D7
bfs_queue_head  = $03D8
bfs_queue_tail  = $03D9
bfs_current     = $03DA
bfs_adj_offset  = $03DB
bfs_path_len    = $03DC
bfs_node        = $03DD

; Group 2: Low RAM temps ($021F-$0234, after ROM trampoline at $0200-$021E)
; ROM trampoline is 31 bytes ($0200-$021E) with SEI/CLI. Walk target at $0235, sprite MSB at $0238.
snap_box_count  = $021F
snap_box_index  = $0220
snap_px         = $0221
snap_py         = $0222
snap_dx         = $0223
snap_best_dist  = $0224
snap_best_x     = $0225
snap_best_y     = $0226
start_start_box = $0227
start_end_box   = $0228
crossing_box_a  = $0229
crossing_box_b  = $022A
crossing_boxes_lo = $022B
crossing_boxes_hi = $022C
cross_a_min_x   = $022D
cross_a_max_x   = $022E
cross_a_min_y   = $022F
cross_a_max_y   = $0230
cross_overlap_x1 = $0231
cross_overlap_x2 = $0232
cross_overlap_y1 = $0233
cross_overlap_y2 = $0234
; Snap-start first-waypoint cache — aliased with cross_overlap_* because
; those are only written inside get_crossing_point, which only runs when
; start_was_snapped = 0. Safe to reuse the 4 bytes across the disjoint
; phases. Must stay set from the start-snap block through @start_was_snapped.
snap_wp_x_lo    = $0231
snap_wp_x_hi    = $0232
snap_wp_y_lo    = $0233
snap_wp_y_hi    = $0234

; Group 3: $CFCA-$CFD2 (misc temps, not in scratch block)
crossing_cx     = $CFCA
crossing_cy     = $CFCB
; bfs_temp_path shares BFS_VISITED (48 bytes). BFS_VISITED is only read
; during BFS traversal; reconstruction happens after, so overwriting it
; with the path-in-reverse is safe. 32 bytes accommodates MAX_PATH_NODES=32.
bfs_temp_path   = $1B20

; Group 4: Saved actor position ($03DE-$03E1, end of scratch block)
saved_actor_x_lo = $03DE
saved_actor_x_hi = $03DF
saved_actor_y_lo = $03E0
saved_actor_y_hi = $03E1
start_was_snapped = $03F2      ; Flag: 1 if start position was snapped (temporal)
; Flag: 1 if the walk destination was truncated because the chosen end box
; wasn't reachable from the start box (lock-respecting fallback kicked in).
; Game.c reads this after walk completion to suppress verb dispatch — ego
; walked toward the click but didn't actually arrive at the object's
; walk_xy, so the sentence script should NOT fire. Non-temporal: cleared at
; walk_start entry, set by the BFS-fail snap-to-reachable branch, stays
; set until the next rom_walk_start call.
.export _walk_truncated
_walk_truncated = $CFC6
; Flag: 1 if the walk was truncated AND ego's stopping box is adjacent
; (in the walkbox graph) to the original end box. Set together with
; _walk_truncated when my BFS-fail fallback picks a reachable box that's
; a walkbox-neighbour of the locked box that actually contained the
; click target. Game.c uses this to decide whether to still fire the
; verb dispatch even though the walker didn't land on walk_xy exactly:
; clicking the Melee bridge (walk_xy inside locked box 33 whose only
; reachable neighbour is box 26) counts as "arrived", so obj 869's
; walkTo handler (LDROOM room=57) fires. Clicking "lights" (target in
; locked box 35 with no reachable neighbour, ego stops at box 31) is
; NOT adjacent → dispatch stays suppressed.
.export _walk_arrived_adj
_walk_arrived_adj = $CFC7
; Original end box from the first find_box call on WS_FINAL. Preserved
; through my fallback so we can test adjacency after updating
; start_end_box to the snapped reachable box.
orig_end_box = $03F3

; Scaled coords for point_in_box (actor coords / 2)
scaled_x = $CFD7
scaled_y = $CFD8

; Zero page temporaries - use $F7-$FA (safe, VM uses these)
ZP_PTR1_LO      = $F7
ZP_PTR1_HI      = $F8
ZP_PTR2_LO      = $F9
ZP_PTR2_HI      = $FA

; Constants
NO_BOX          = 255
MAX_WALKBOXES   = 64
BOX_FLAGS       = $186E         ; Per-box flags (bit 7 = locked), 64 bytes ($186E-$18AD)
; Which actor this walk call is routing, for box_locked's isPlayer() test.
; 0 = "not stated" and is read as the player, so anything that does not stage
; an id keeps the pre-kBoxPlayerOnly behaviour.  Lives in EasyFlash cart RAM:
; always mapped while I/O is visible, untouched by the view/bundle/mask
; copiers, and reachable identically from MAIN and any ROM bank — the same
; reasoning that put the PUTACT queue there (romcall.h).
WALK_ACTOR_ID   = $DFAD
; SCUMM Var[VAR_EGO] = "which actor is the player character" (game_limits.inc
; VAR_EGO_ADDR, generated from game.json — not a hardcoded actor number).
.if VAR_EGO_ADDR <> 0
VAR_EGO_LO      = VAR_EGO_ADDR
.else
VAR_EGO_LO      = $CC22         ; Var[1] (no VAR_EGO in boot_vars: Loom)
.endif
MAX_PATH_NODES  = 31            ; Was 32; shrunk by 1 to fit 2-slot backing in 126 B

; ============================================================================
; Per-slot WalkState (NPC walkbox-aware pathfinding)
;
; Design (Option A — "context-switched single working set"):
;   The active slot's scalar walk state lives at the existing addresses
;   ($CF74-$CF85, $CFF1-$CFF6) and its path lives at $1FE0. Other slots'
;   state lives in backing stores. ACTIVE_WALK_SLOT names the slot currently
;   loaded into the working set. Entry points call walk_swap_to(PARAM_SLOT)
;   to ensure the requested slot is loaded before doing any work.
;
;   For Phase 1 only slot 0 (ego) exists. ACTIVE_WALK_SLOT starts at 0;
;   walk_swap_to(0) is a no-op every call → behaviour identical to single-
;   slot. Phases 2+ add NPC slots 1 and 2.
;
; Backing-store layout — 32 B per slot (26 used, 6 pad):
;   off  0   active            (WS_ACTIVE)
;   off  1   path_len          (WS_PATH_LEN)
;   off  2   path_index        (WS_PATH_INDEX)
;   off  3   current_box       (WS_CURRENT_BOX)
;   off  4-5 waypoint_x        (WS_WAYPOINT_X_LO/HI)
;   off  6-7 waypoint_y        (WS_WAYPOINT_Y_LO/HI)
;   off  8-9 final_x           (WS_FINAL_X_LO/HI)
;   off 10-11 final_y          (WS_FINAL_Y_LO/HI)
;   off 12-15 dxf              (ws_dxf, i32)
;   off 16-19 dyf              (ws_dyf, i32)
;   off 20-21 xfrac            (ws_xfrac)
;   off 22-23 yfrac            (ws_yfrac)
;   off 24    walk_speed_x     (Phase 3: per-slot walkSpeed)
;   off 25    walk_speed_y
;   off 26-31 padding (kept for clean slot*32 indexing)
;
; The working-set scalar bytes are *not* contiguous ($CF74-$CF85 is 18 B,
; $CFF1-$CFF6 is 6 B, $CFC8-$CFC9 is 2 B), so save/load uses three indexed
; loops over those sub-blocks.
; ============================================================================

PARAM_SLOT             = $CF06          ; written by C wrapper before walk call
ACTIVE_WALK_SLOT       = $CFCD          ; current slot loaded into working set
.if GAME_XNPC
MAX_WALKERS            = 4              ; + walkers 2 and 3: the painted extra
                                        ; NPCs' straight-line walks (npc_extra.s;
                                        ; backing in VMSTATE, VM_XN_WS)
.else
MAX_WALKERS            = 2              ; 2 walker slots, dynamically assigned
.endif
                                        ; (per-actor mapping in npc_walk.s — game uses
                                        ; ego=slot0, NPC0/NPC1=slot0-or-1 based on
                                        ; who's walking; max 2 walkers ever).

; Walker backing relocated 2026-05-04 from $C9C8/$CA28 (which sat inside the
; mask_buffer write zone — wide-room masks copy 144 rows × 20 = 2880 B starting
; at $C002, and bmp_actor SAVE_BUFFER_1 lived at $C9C8 too) to $CB82+, which
; sits ABOVE the mask write watermark ($CB81) and BELOW bundle RAM ($CC00).
; SAVE_BUFFER_3 ($CB58-$CC1F) overlaps but bmpactor save_background() is
; commented out (see bmpactor_rom.c:653), so save buffers aren't written.
;   - Scalar backing: $CB82-$CBC1 (2 slots × 32 B = 64 B)
;   - Path backing:   $CBC2-$CBFF (2 slots × 31 B = 62 B)
;   - Total:          126 B at $CB82-$CBFF.
WS_BACKING_SCALAR_BASE = $CB82          ; 32 B per slot, MAX_WALKERS * 32 = 64 B
WS_BACKING_SPEED_OFF   = 24             ; offset within backing slot for speed pair

; Per-actor walk-speed flat table (gfx/actor_speed.s).
; 16 B, indexed by actor_id (0 unused). Entry = packed_speed where
; packed_speed = (sx & 0x0F) | ((sy & 0x0F) << 4). 0 = "use walker default".
;
; At $CB46-$CB55, above the wide-mask write cap ($CB41).
ACTOR_SPEED_CACHE_BASE = $CB46          ; 16 B at $CB46-$CB55
ACTOR_SPEED_TABLE_SIZE = 16             ; 16 actor slots

; Sub-block addresses inside the working set (kept as their existing names
; below — these aliases just document where save/load hits the working set).
WS_BLOCK_A_BASE        = $CF74          ; 18 B contiguous: WS_ACTIVE..WS_FINAL_Y_HI
WS_BLOCK_A_LEN         = 18
WS_BLOCK_B_BASE        = $CFF1          ; 6 B contiguous: ws_dxf..ws_xfrac+1
WS_BLOCK_B_LEN         = 6
WS_BLOCK_C_BASE        = $CFC8          ; 2 B: walk_speed_x/y (Phase 3)
WS_BLOCK_C_LEN         = 2

; WalkBox structure offsets (12 bytes per box)
BOX_UL_X        = 0
BOX_UR_X        = 2
BOX_LR_X        = 4
BOX_LL_X        = 6
BOX_FLAGS_OFF   = 8         ; SCUMM flags byte (bit 7 = INVISIBLE/locked)
BOX_ADJ0        = 9
BOX_NUM_ADJ     = 8         ; adjacency slots per box (matrix-truth max degree)
BOX_SIZE        = BOX_ADJ0 + BOX_NUM_ADJ   ; 17

; RoomWalkData structure
WD_BOX_COUNT    = 0
WD_BOXES_LO     = 1

.segment "CODE"

; ============================================================================
; Per-slot backing-store base address tables (MAX_WALKERS = 2)
; backing[N].scalar = WS_BACKING_SCALAR_BASE + N*32 → $CB82, $CBA2
; backing[N].path   = WS_BACKING_PATH_BASE   + N*31 → $CBC2, $CBE1
; ============================================================================
ws_scalar_base_lo:
        .byte <($CB82), <($CBA2)
.if GAME_XNPC
        .byte <(VM_XN_WS), <(VM_XN_WS+26)
.endif
ws_scalar_base_hi:
        .byte >($CB82), >($CBA2)
.if GAME_XNPC
        .byte >(VM_XN_WS), >(VM_XN_WS+26)
.endif
ws_path_base_lo:
        .byte <($CBC2), <($CBE1)
.if GAME_XNPC
        .byte <(VM_XN_WSPATH), <(VM_XN_WSPATH)
.endif
ws_path_base_hi:
        .byte >($CBC2), >($CBE1)
.if GAME_XNPC
        .byte >(VM_XN_WSPATH), >(VM_XN_WSPATH)
.endif

; ============================================================================
; walk_save_active — save the working set to backing[ACTIVE_WALK_SLOT].
; Clobbers: A, X, Y, ZP_PTR1.
; No-op if ACTIVE_WALK_SLOT >= MAX_WALKERS (e.g. uninitialised $FF).
; ============================================================================
walk_save_active:
        ldx ACTIVE_WALK_SLOT
        cpx #MAX_WALKERS
        bcc :+
        rts
:
        lda ws_scalar_base_lo,x
        sta ZP_PTR1_LO
        lda ws_scalar_base_hi,x
        sta ZP_PTR1_HI

        ; Block A: 18 B at $CF74 → backing+0..17
        ldy #WS_BLOCK_A_LEN-1
@save_a:
        lda WS_BLOCK_A_BASE,y
        sta (ZP_PTR1_LO),y
        dey
        bpl @save_a

        ; Advance ZP_PTR1 by 18 to land on backing+18 for block B
        clc
        lda ZP_PTR1_LO
        adc #WS_BLOCK_A_LEN
        sta ZP_PTR1_LO
        bcc :+
        inc ZP_PTR1_HI
:
        ; Block B: 6 B at $CFF1 → backing+18..23
        ldy #WS_BLOCK_B_LEN-1
@save_b:
        lda WS_BLOCK_B_BASE,y
        sta (ZP_PTR1_LO),y
        dey
        bpl @save_b

        ; Advance ZP_PTR1 by 6 to reach backing+24 for block C
        clc
        lda ZP_PTR1_LO
        adc #WS_BLOCK_B_LEN
        sta ZP_PTR1_LO
        bcc :+
        inc ZP_PTR1_HI
:
        ; Block C: 2 B at $CFC8 → backing+24..25 (Phase 3: walk_speed_x/y)
        ldy #WS_BLOCK_C_LEN-1
@save_c:
        lda WS_BLOCK_C_BASE,y
        sta (ZP_PTR1_LO),y
        dey
        bpl @save_c

        ; Path: 32 B at WS_PATH → path_backing[ACTIVE_WALK_SLOT]
        ldx ACTIVE_WALK_SLOT
        lda ws_path_base_lo,x
        sta ZP_PTR1_LO
        lda ws_path_base_hi,x
        sta ZP_PTR1_HI
        ldy #MAX_PATH_NODES-1
@save_path:
        lda WS_PATH,y
        sta (ZP_PTR1_LO),y
        dey
        bpl @save_path
        rts

; ============================================================================
; walk_load_target — load backing[PARAM_SLOT] into the working set and set
; ACTIVE_WALK_SLOT = PARAM_SLOT. Caller must have already saved the previous
; active slot (use walk_swap_to instead of calling this directly).
; Clobbers: A, X, Y, ZP_PTR1.
; ============================================================================
walk_load_target:
        ldx PARAM_SLOT
        cpx #MAX_WALKERS
        bcc :+
        rts                                ; bad slot; leave working set untouched
:
        lda ws_scalar_base_lo,x
        sta ZP_PTR1_LO
        lda ws_scalar_base_hi,x
        sta ZP_PTR1_HI

        ; Block A: backing+0..17 → 18 B at $CF74
        ldy #WS_BLOCK_A_LEN-1
@load_a:
        lda (ZP_PTR1_LO),y
        sta WS_BLOCK_A_BASE,y
        dey
        bpl @load_a

        clc
        lda ZP_PTR1_LO
        adc #WS_BLOCK_A_LEN
        sta ZP_PTR1_LO
        bcc :+
        inc ZP_PTR1_HI
:
        ; Block B: backing+18..23 → 6 B at $CFF1
        ldy #WS_BLOCK_B_LEN-1
@load_b:
        lda (ZP_PTR1_LO),y
        sta WS_BLOCK_B_BASE,y
        dey
        bpl @load_b

        ; Advance ZP_PTR1 by 6 to reach backing+24 for block C
        clc
        lda ZP_PTR1_LO
        adc #WS_BLOCK_B_LEN
        sta ZP_PTR1_LO
        bcc :+
        inc ZP_PTR1_HI
:
        ; Block C: backing+24..25 → 2 B at $CFC8 (Phase 3: walk_speed_x/y)
        ldy #WS_BLOCK_C_LEN-1
@load_c:
        lda (ZP_PTR1_LO),y
        sta WS_BLOCK_C_BASE,y
        dey
        bpl @load_c

        ; Path: path_backing[PARAM_SLOT] → 32 B at WS_PATH
        ldx PARAM_SLOT
        lda ws_path_base_lo,x
        sta ZP_PTR1_LO
        lda ws_path_base_hi,x
        sta ZP_PTR1_HI
        ldy #MAX_PATH_NODES-1
@load_path:
        lda (ZP_PTR1_LO),y
        sta WS_PATH,y
        dey
        bpl @load_path

        lda PARAM_SLOT
        sta ACTIVE_WALK_SLOT
        rts

; ============================================================================
; walk_swap_to — ensure PARAM_SLOT is loaded into the working set. If
; ACTIVE_WALK_SLOT already matches, return immediately. Otherwise save the
; current active slot and load the target.
; Clobbers: A, X, Y, ZP_PTR1.
; ============================================================================
walk_swap_to:
        lda PARAM_SLOT
        cmp #MAX_WALKERS
        bcs @swap_done                     ; bad slot — caller error, no-op
        cmp ACTIVE_WALK_SLOT
        beq @swap_done                     ; already loaded, fast path
        jsr walk_save_active
        jmp walk_load_target               ; tail-call (rts inside)
@swap_done:
        rts

; ============================================================================
; walk_init_impl - Initialize all per-slot walk state and load slot 0 as the
; default active slot. Called once at game boot (game.c boot_init).
; ============================================================================
_walk_init_impl:
        ; 0. Walk state this module owns (initialised here to save MAIN):
        ;      BOX_FLAGS  — every box unlocked until a room's setBoxFlags runs
        ;      WALK_ACTOR_ID — 0 = "not stated"; cart RAM comes up undefined
        ;        and stray garbage would decide box_locked's isPlayer() test.
        lda #0
        sta WALK_ACTOR_ID
        sta EGO_BOX_STAMP+5                ; room 0: no ego box stamp yet
        ldx #MAX_WALKBOXES-1
@init_clear_flags:
        sta BOX_FLAGS,x
        dex
        bpl @init_clear_flags

        ; 1. Zero the backing region (126 bytes: 64 scalar + 62 path).
        ;    Layout: scalar at $CB82-$CBC1 (64 B), path at $CBC2-$CBFF (62 B).
        ldx #0
        txa
@init_clear_back:
        sta WS_BACKING_SCALAR_BASE,x
        inx
        cpx #126
        bne @init_clear_back

        ; 1b. Phase 5b (flat): zero the per-actor speed table (16 B,
        ; indexed by actor_id). 0 = "no override, use walker default".
        lda #0
        ldx #ACTOR_SPEED_TABLE_SIZE-1
@init_clear_speed:
        sta ACTOR_SPEED_CACHE_BASE,x
        dex
        bpl @init_clear_speed

        ; 2. Set every slot's WS_CURRENT_BOX backing byte to NO_BOX.
        ;    Each backing slot is 32 B with WS_CURRENT_BOX at offset 3.
        lda #NO_BOX
        sta WS_BACKING_SCALAR_BASE+3       ; slot 0
        sta WS_BACKING_SCALAR_BASE+3+32    ; slot 1
.if GAME_XNPC
        sta VM_XN_WS+(WS_CURRENT_BOX-WS_BLOCK_A_BASE)    ; walkers 2, 3 (26 B
        sta VM_XN_WS+26+(WS_CURRENT_BOX-WS_BLOCK_A_BASE) ;   records, block A first)
.endif

        ; 2b. Phase 3+5b: seed per-slot walk speeds.
        ;     speed_x = 8 (interpreted by walker in HALF-game-pixel units →
        ;       4 game-X/tick = 8 screen-X/tick, matches old default rate).
        ;     speed_y = 2 (game-Y/tick; y is 1:1 with SCUMM, so this is
        ;       SCUMM's default _speedy=2 unscaled — was 1, see vm_rom.c
        ;       OP_WALKSPEED).
        lda #8
        sta WS_BACKING_SCALAR_BASE+WS_BACKING_SPEED_OFF+0       ; slot 0
        sta WS_BACKING_SCALAR_BASE+WS_BACKING_SPEED_OFF+0+32    ; slot 1
        lda #2
        sta WS_BACKING_SCALAR_BASE+WS_BACKING_SPEED_OFF+1       ; slot 0
        sta WS_BACKING_SCALAR_BASE+WS_BACKING_SPEED_OFF+1+32    ; slot 1

        ; 3. Initialise the working set to "slot 0, idle" — same as the old
        ;    single-slot init. ACTIVE_WALK_SLOT becomes 0 so subsequent
        ;    walk_swap_to(0) is a no-op for ego.
        lda #0
        sta WS_ACTIVE
        sta WS_PATH_LEN
        sta WS_PATH_INDEX
        sta WS_WAYPOINT_X_LO
        sta WS_WAYPOINT_X_HI
        sta WS_WAYPOINT_Y_LO
        sta WS_WAYPOINT_Y_HI
        sta WS_FINAL_X_LO
        sta WS_FINAL_X_HI
        sta WS_FINAL_Y_LO
        sta WS_FINAL_Y_HI
        sta ACTIVE_WALK_SLOT
        lda #NO_BOX
        sta WS_CURRENT_BOX
        ldx #MAX_PATH_NODES-1
@clear_path:
        sta WS_PATH,x
        dex
        bpl @clear_path

        ; Phase 3+5b: seed working-set walk speeds for the active slot (= 0).
        ; Mirrors backing[0]+24/25 default (8, 2) = SCUMM's (8, 2). speedx is
        ; in HALF-game-pixel units (walker halves dxf at end of
        ; calc_movement_factor), so 8 → 4 game-X/tick = 8 screen-X/tick;
        ; speedy is game rows, 1:1 with SCUMM.
        lda #8
        sta _ego_walk_speed_x
        lda #2
        sta _ego_walk_speed_y
        rts

; ============================================================================
; walk_find_box_impl - Find which box contains point (x,y)
; Input: PARAM_X (16-bit), PARAM_Y (16-bit)
; Output: PARAM_RESULT = box index or NO_BOX
; ============================================================================
; Walkbox corner x is stored at HALF the view resolution (WalkBox.to_bytes)
; and point_in_box doubles it back, so every box edge lands on an EVEN game x:
; a box authored with an edge at view x=49 is read as 48 and cannot contain 49.
; The stored quad is therefore not the authored box but a lower bound on it —
; the true box lies somewhere between the stored quad and the same quad with
; every corner x one pixel further right.
;
; So a point is inside if it is inside the stored quad OR inside that shifted
; quad, and testing the SHIFTED quad against p is arithmetically identical to
; testing the stored quad against (p.x - 1): shifting both endpoints of an edge
; right by one turns compareSlope's (p.x - p1.x) into (p.x - 1 - p1.x).  Hence
; the exact pass, then one retry at x-1 when x is odd.  The union can only ADD
; memberships: over a sweep of every room and 834k points it gains 1679 and
; loses none, where quantising the query unconditionally (px & ~1) would gain
; the same 1679 but LOSE 569 at diagonal edges.
;
; Do NOT "fix" this by flooring object walk points at build time instead
; (build_room.py).  A walk point is also the object's POSITION —
; ScummVM's getObjectOrActorXY returns walk_x/walk_y, and that is what getDist
; and SC_002's reach gate measure against.  Flooring moved 218 objects a game
; pixel, which cost the fort its one-pixel margin: getDist(ego, fort) fell from
; 4 to 2, room 3's LS_200 re-fired the tick the ego arrived back from room 80,
; and the player was trapped in the fort.
;
; PARAM_X is left exactly as the caller passed it (the retry restores it), so
; callers that read it back after find_box are unaffected.
; ============================================================================
; walk_find_ego_box_impl - getActorWalkBox for the ego.
; Input: PARAM_X/PARAM_Y = ego position.  Output: PARAM_RESULT, as find_box.
;
; ScummVM's getActorWalkBox returns the STORED Actor::_walkbox, which the walk
; keeps on the box the path is in.  Recomputing it by first-match containment
; misreads every point two boxes share: Loom room 10's dock corner (140,98)
; lies on box 8 AND on box 7 (a degenerate line), the ascending scan answered
; 7, and LS_200's box-7 "climb back out" branch restored the distaff flag from
; a save that was never made.  So answer the ego's stored box (slot 0's
; WS_CURRENT_BOX) while it still contains the ego; putActor does not maintain
; that byte, so a box that no longer contains the ego falls through to the
; geometric scan below.
; ============================================================================
_walk_find_ego_box_impl:
        ; ScummVM answers getActorWalkBox and the scale/mask box from the
        ; STORED _walkbox, never by geometry.  When the ego stands exactly
        ; where the walker last put him, in the same room, return the box the
        ; walker had him in.  Recomputing it by containment fails on box
        ; EDGES, where walks end and where room 33's 2-px-tall boxes keep him
        ; the whole way, and then every query paid a full scan plus the
        ; proximity snap: ~15% of a walking pass in room 33.
        lda EGO_BOX_STAMP+5
        beq @feb_nostamp                   ; no stamp
        cmp ACTOR_ROOM_TABLE
        bne @feb_nostamp
        lda PARAM_X_LO
        cmp EGO_BOX_STAMP
        bne @feb_nostamp
        lda PARAM_X_HI
        cmp EGO_BOX_STAMP+1
        bne @feb_nostamp
        lda PARAM_Y_LO
        cmp EGO_BOX_STAMP+2
        bne @feb_nostamp
        lda PARAM_Y_HI
        cmp EGO_BOX_STAMP+3
        bne @feb_nostamp
        lda EGO_BOX_STAMP+4
        cmp #255
        beq @feb_nostamp                   ; the walker had no box: look
        sta PARAM_RESULT
        rts
@feb_nostamp:
        lda WS_CURRENT_BOX
        ldx ACTIVE_WALK_SLOT
        beq :+
        ; Slot 0 parked in its backing: block A is saved at backing+0..17 in
        ; address order, so WS_CURRENT_BOX sits at backing+9.  This read
        ; `backing+3` (a byte of ws_dyf) until 2026-10-27: the hint was
        ; garbage whenever an NPC walk held the working set, and the lookup
        ; then fell through to the first-match scan below.
        lda WS_BACKING_SCALAR_BASE+(WS_CURRENT_BOX-WS_BLOCK_A_BASE)
:       sta PARAM_RESULT                   ; the hint (NO_BOX -> scan)
        ; No stamp: the ego was moved WITHOUT the walker (putActor, a
        ; FollowBoxes put, room entry).  ScummVM re-boxes such a put through
        ; adjustXYToBeInBox, which never picks a kBoxInvisible box, so a
        ; LOCKED stored box is not his box any more: let the scan choose (it
        ; prefers an open one).  MI2 room 66: the monkey-head cutscene locks
        ; the swim boxes 1/2, opens the seabed strips 3/4 and puts him at
        ; (221,128), still inside box 2; answered 2, the static BOXM had no
        ; path from it to 3/4 and he never walked again.
        ; The scan's own open-box preference is for BOXM rooms only, so the
        ; first OPEN box holding the point is looked for here; none -> the
        ; plain scan.
        cmp #NO_BOX
        beq walk_find_box_hinted
        tax
        jsr box_locked
        bpl walk_find_box_hinted
        lda WALKDATA_PTR_LO
        sta ZP_PTR1_LO
        lda WALKDATA_PTR_HI
        sta ZP_PTR1_HI
        ora ZP_PTR1_LO
        beq @fo_none
        ldy #WD_BOX_COUNT
        lda (ZP_PTR1_LO),y
        sta tmp_box_count
        ldy #WD_BOXES_LO
        lda (ZP_PTR1_LO),y
        sta ZP_PTR2_LO
        iny
        lda (ZP_PTR1_LO),y
        sta ZP_PTR2_HI
        ldx #0
@fo_loop:
        cpx tmp_box_count
        bcs @fo_none
        jsr box_locked
        bmi @fo_next
        jsr point_in_box
        bne @fo_hit
        lda PARAM_X_LO                     ; same odd-x retry as find_box
        lsr a
        bcc @fo_next
        dec PARAM_X_LO
        jsr point_in_box
        php
        inc PARAM_X_LO
        plp
        bne @fo_hit
@fo_next:
        clc
        lda ZP_PTR2_LO
        adc #BOX_SIZE
        sta ZP_PTR2_LO
        bcc :+
        inc ZP_PTR2_HI
:       inx
        bne @fo_loop
@fo_none:
        jmp _walk_find_box_impl
@fo_hit:
        stx PARAM_RESULT
        rts
        ; walk_find_box_hinted: the same lookup for any hint in PARAM_RESULT —
        ; the walk start's own stored box (see @obey_boxes), and the NPC
        ; slots' stored box (_walk_npc_box_impl).
walk_find_box_hinted:
        lda WALKDATA_PTR_LO
        ora WALKDATA_PTR_HI
        beq _walk_find_box_impl            ; no walkdata: find_box says NO_BOX
        lda WALKDATA_PTR_LO
        sta ZP_PTR1_LO
        lda WALKDATA_PTR_HI
        sta ZP_PTR1_HI
        ldy #WD_BOX_COUNT
        lda PARAM_RESULT
        cmp (ZP_PTR1_LO),y
        bcs _walk_find_box_impl            ; NO_BOX or out of range
        ldx PARAM_RESULT
        jsr box_locked_path                ; a locked stored box: ask the scan,
        bmi _walk_find_box_impl            ;   which prefers an open one
        ldx PARAM_RESULT
        jsr walkbox_ptr
        jsr point_in_box
        bne @feb_hit
        lda PARAM_X_LO                     ; same odd-x retry as find_box
        lsr a
        bcc _walk_find_box_impl
        dec PARAM_X_LO
        jsr point_in_box
        php
        inc PARAM_X_LO
        plp
        beq _walk_find_box_impl
@feb_hit:
        rts                                ; PARAM_RESULT = the stored box

_walk_find_box_impl:
        ; Check if walkdata is valid
        lda WALKDATA_PTR_LO
        ora WALKDATA_PTR_HI
        bne @have_walkdata
@fb_none:
        lda #NO_BOX
        sta PARAM_RESULT
        rts

@have_walkdata:
        lda WALKDATA_PTR_LO
        sta ZP_PTR1_LO
        lda WALKDATA_PTR_HI
        sta ZP_PTR1_HI

        ; Get box_count
        ldy #WD_BOX_COUNT
        lda (ZP_PTR1_LO),y
        sta tmp_box_count
        beq @fb_none

        jsr fb_scan
        lda PARAM_RESULT
        cmp #NO_BOX
        bne @fb_done            ; exact x found a box
        lda PARAM_X_LO
        lsr a
        bcc @fb_done            ; even x → the stored grid already covers it
        dec PARAM_X_LO          ; x is odd, so this cannot borrow
        jsr fb_scan
        inc PARAM_X_LO          ; hand the caller its x back untouched
@fb_done:
        rts

; fb_scan — one pass over the box list for the current PARAM_X/PARAM_Y.
; Expects ZP_PTR1 = walkdata and tmp_box_count set.  Leaves PARAM_RESULT.
fb_scan:
        ; Get boxes pointer (re-read: the scan walks ZP_PTR2 forward)
        ldy #WD_BOXES_LO
        lda (ZP_PTR1_LO),y
        sta ZP_PTR2_LO
        iny
        lda (ZP_PTR1_LO),y
        sta ZP_PTR2_HI

        lda #NO_BOX
        sta PARAM_RESULT
        ldx #0
@box_loop:
        cpx tmp_box_count
        bcs @no_box
        jsr point_in_box
        beq @next_box
        ; A hit.  In a room that rebuilds its box matrix an open box beats a
        ; locked one, as in adjustXYToBeInBox; the first locked hit is kept in
        ; case no open box contains the point.
        jsr box_locked_path
        bpl @found_box
        lda PARAM_RESULT
        cmp #NO_BOX
        bne @next_box
        stx PARAM_RESULT
@next_box:
        ; Next box
        clc
        lda ZP_PTR2_LO
        adc #BOX_SIZE
        sta ZP_PTR2_LO
        lda ZP_PTR2_HI
        adc #0
        sta ZP_PTR2_HI
        inx
        bne @box_loop

@found_box:
        stx PARAM_RESULT
        rts

@no_box:
        rts

; ============================================================================
; point_in_box - ScummVM-faithful convex quad containment.
; Input: ZP_PTR2 → WalkBox (corners at half-scale X / full-scale Y),
;        PARAM_X (i16 full-scale), PARAM_Y_LO (u8 full-scale).
; Output: A = 1 if inside, 0 if outside (Z reflects A).
; Preserves: X (caller uses it as box index).
;
; Algorithm (matches ScummVM checkXYInBoxBounds for v5+):
;   1. AABB quick-reject (per-corner comparisons).
;   2. Degenerate line-segment test: if ul==ur && lr==ll (or ul==ll && ur==lr),
;      check if squared distance from P to segment ul..lr is <= 4.
;   3. Convex polygon: four compareSlope edge tests; all must pass.
; ============================================================================
point_in_box:
        stx pib_saved_x

        ; --- Cache corners in full-scale (×2 for X) ---
        ldx #0                  ; dest index in pb_corners
        ldy #BOX_UL_X           ; src offset in walkbox (= 0)
@pib_load_loop:
        lda (ZP_PTR2_LO),y
        asl a
        sta pb_corners,x
        lda #0
        rol a
        sta pb_corners+1,x
        iny
        lda (ZP_PTR2_LO),y
        sta pb_corners+2,x
        iny
        inx
        inx
        inx
        cpx #12
        bcc @pib_load_loop

        ; --- Cache point P (full-scale) ---
        ; Exact: this routine answers for the x it is GIVEN.  The half-scale
        ; corner storage above means a box cannot represent an odd edge, so an
        ; odd x may fall a pixel outside a box that really contains it — that
        ; is resolved by _walk_find_box_impl's second pass, not by fudging the
        ; point here (fudging it unconditionally loses memberships at the
        ; diagonal edges: measured 569 losses against 1679 gains over a sweep
        ; of every room).
        lda PARAM_X_LO
        sta pb_px
        lda PARAM_X_HI
        sta pb_px+1
        lda PARAM_Y_LO
        sta pb_py

        ; --- AABB quick-reject ---

        ; Reject if P.x < all four corner X
        ldx #0
@pib_qrleft:
        lda pb_px
        cmp pb_corners+0,x
        lda pb_px+1
        sbc pb_corners+1,x
        bcs @pib_qrleft_done    ; P.x >= corner.x → reject condition fails
        inx
        inx
        inx
        cpx #12
        bcc @pib_qrleft
        jmp @pib_outside
@pib_qrleft_done:

        ; Reject if P.x > all four corner X
        ldx #0
@pib_qrright:
        lda pb_corners+0,x
        cmp pb_px
        lda pb_corners+1,x
        sbc pb_px+1
        bcs @pib_qrright_done
        inx
        inx
        inx
        cpx #12
        bcc @pib_qrright
        jmp @pib_outside
@pib_qrright_done:

        ; Reject if P.y < all four corner Y (Y is u8)
        ldx #2
@pib_qrbelow:
        lda pb_py
        cmp pb_corners,x
        bcs @pib_qrbelow_done
        inx
        inx
        inx
        cpx #14
        bcc @pib_qrbelow
        jmp @pib_outside
@pib_qrbelow_done:

        ; Reject if P.y > all four corner Y
        ldx #2
@pib_qrabove:
        lda pb_corners,x
        cmp pb_py
        bcs @pib_qrabove_done
        inx
        inx
        inx
        cpx #14
        bcc @pib_qrabove
        jmp @pib_outside
@pib_qrabove_done:

        ; --- Degenerate line-segment check ---
        ; Test 1: ul == ur AND lr == ll
        lda pb_corners+PB_UL
        cmp pb_corners+PB_UR
        bne @pib_degen_t2
        lda pb_corners+PB_UL+1
        cmp pb_corners+PB_UR+1
        bne @pib_degen_t2
        lda pb_corners+PB_UL+2
        cmp pb_corners+PB_UR+2
        bne @pib_degen_t2
        lda pb_corners+PB_LR
        cmp pb_corners+PB_LL
        bne @pib_degen_t2
        lda pb_corners+PB_LR+1
        cmp pb_corners+PB_LL+1
        bne @pib_degen_t2
        lda pb_corners+PB_LR+2
        cmp pb_corners+PB_LL+2
        bne @pib_degen_t2
        jmp @pib_degen

@pib_degen_t2:
        ; Test 2: ul == ll AND ur == lr
        lda pb_corners+PB_UL
        cmp pb_corners+PB_LL
        bne @pib_convex
        lda pb_corners+PB_UL+1
        cmp pb_corners+PB_LL+1
        bne @pib_convex
        lda pb_corners+PB_UL+2
        cmp pb_corners+PB_LL+2
        bne @pib_convex
        lda pb_corners+PB_UR
        cmp pb_corners+PB_LR
        bne @pib_convex
        lda pb_corners+PB_UR+1
        cmp pb_corners+PB_LR+1
        bne @pib_convex
        lda pb_corners+PB_UR+2
        cmp pb_corners+PB_LR+2
        bne @pib_convex
        ; fallthrough to @pib_degen

@pib_degen:
        jsr degen_line_contains
        beq @pib_outside
        ldx pib_saved_x
        lda #1
        rts

@pib_convex:
        ; Four compareSlope edge tests (clockwise winding)
        lda #PB_UL
        sta cs_a_idx
        lda #PB_UR
        sta cs_b_idx
        jsr compare_slope
        beq @pib_outside

        lda #PB_UR
        sta cs_a_idx
        lda #PB_LR
        sta cs_b_idx
        jsr compare_slope
        beq @pib_outside

        lda #PB_LR
        sta cs_a_idx
        lda #PB_LL
        sta cs_b_idx
        jsr compare_slope
        beq @pib_outside

        lda #PB_LL
        sta cs_a_idx
        lda #PB_UL
        sta cs_b_idx
        jsr compare_slope
        beq @pib_outside

        ldx pib_saved_x
        lda #1
        rts

@pib_outside:
        ldx pib_saved_x
        lda #0
        rts

; ============================================================================
; walkbox_ptr - ZP_PTR2 = &boxes[X], ZP_PTR1 = the walkdata.
; Preserves X; clobbers A, Y.
; ============================================================================
walkbox_ptr:
        lda WALKDATA_PTR_LO
        sta ZP_PTR1_LO
        lda WALKDATA_PTR_HI
        sta ZP_PTR1_HI
        ldy #WD_BOXES_LO
        lda (ZP_PTR1_LO),y
        sta ZP_PTR2_LO
        iny
        lda (ZP_PTR1_LO),y
        sta ZP_PTR2_HI
        txa
        beq @wp_done
        tay
@wp_add:
        clc
        lda ZP_PTR2_LO
        adc #BOX_SIZE
        sta ZP_PTR2_LO
        bcc :+
        inc ZP_PTR2_HI
:       dey
        bne @wp_add
@wp_done:
        rts

; ============================================================================
; get_quad_bounds - Get bounding box of quad
; Input: ZP_PTR2 points to WalkBox
; Output: tmp_min_x, tmp_max_x, tmp_min_y, tmp_max_y
; ============================================================================
get_quad_bounds:
        ldy #BOX_UL_X
        lda (ZP_PTR2_LO),y
        sta tmp_min_x
        sta tmp_max_x
        iny
        lda (ZP_PTR2_LO),y
        sta tmp_min_y
        sta tmp_max_y

        ; Check ur
        ldy #BOX_UR_X
        lda (ZP_PTR2_LO),y
        cmp tmp_min_x
        bcs @ur_not_min_x
        sta tmp_min_x
@ur_not_min_x:
        cmp tmp_max_x
        bcc @ur_not_max_x
        sta tmp_max_x
@ur_not_max_x:
        iny
        lda (ZP_PTR2_LO),y
        cmp tmp_min_y
        bcs @ur_not_min_y
        sta tmp_min_y
@ur_not_min_y:
        cmp tmp_max_y
        bcc @ur_not_max_y
        sta tmp_max_y
@ur_not_max_y:

        ; Check lr
        ldy #BOX_LR_X
        lda (ZP_PTR2_LO),y
        cmp tmp_min_x
        bcs @lr_not_min_x
        sta tmp_min_x
@lr_not_min_x:
        cmp tmp_max_x
        bcc @lr_not_max_x
        sta tmp_max_x
@lr_not_max_x:
        iny
        lda (ZP_PTR2_LO),y
        cmp tmp_min_y
        bcs @lr_not_min_y
        sta tmp_min_y
@lr_not_min_y:
        cmp tmp_max_y
        bcc @lr_not_max_y
        sta tmp_max_y
@lr_not_max_y:

        ; Check ll
        ldy #BOX_LL_X
        lda (ZP_PTR2_LO),y
        cmp tmp_min_x
        bcs @ll_not_min_x
        sta tmp_min_x
@ll_not_min_x:
        cmp tmp_max_x
        bcc @ll_not_max_x
        sta tmp_max_x
@ll_not_max_x:
        iny
        lda (ZP_PTR2_LO),y
        cmp tmp_min_y
        bcs @ll_not_min_y
        sta tmp_min_y
@ll_not_min_y:
        cmp tmp_max_y
        bcc @ll_not_max_y
        sta tmp_max_y
@ll_not_max_y:
        rts

; ============================================================================
; walk_find_path_impl - BFS pathfinding
; Input: PARAM_A = start_box, PARAM_B = end_box
; Output: PARAM_RESULT = path length (0 = no path)
; ============================================================================
_walk_find_path_impl:
        lda WALKDATA_PTR_LO
        ora WALKDATA_PTR_HI
        bne @have_data
        lda #0
        sta PARAM_RESULT
        rts

@have_data:
        ; Same box?
        lda PARAM_A
        cmp PARAM_B
        bne @different_boxes
        sta WS_PATH
        lda #1
        sta WS_PATH_LEN
        sta PARAM_RESULT
        rts

@different_boxes:
        lda WALKDATA_PTR_LO
        sta ZP_PTR1_LO
        lda WALKDATA_PTR_HI
        sta ZP_PTR1_HI

        ldy #WD_BOX_COUNT
        lda (ZP_PTR1_LO),y
        sta bfs_box_count

        ; Validate start box (must be a real index).
        ; NOTE: we intentionally do NOT bail on an out-of-range PARAM_B
        ; here. If the click target fell outside every walkbox (end_box =
        ; NO_BOX), we still want the BFS to sweep from start and populate
        ; BFS_VISITED so walk_snap_to_reachable's frontier-biased fallback
        ; has a valid reachable set to route against. Target won't match
        ; during the loop, BFS exhausts the queue, and returns no-path.
        lda PARAM_A
        cmp bfs_box_count
        bcc :+
        jmp @no_path
:

        ; Get boxes pointer
        ldy #WD_BOXES_LO
        lda (ZP_PTR1_LO),y
        sta bfs_boxes_lo
        iny
        lda (ZP_PTR1_LO),y
        sta bfs_boxes_hi

        ; Initialize BFS
        ldx #MAX_WALKBOXES-1
@init_bfs:
        lda #0
        sta BFS_VISITED,x
        lda #NO_BOX
        sta BFS_PARENT,x
        dex
        bpl @init_bfs

        lda #0
        sta bfs_queue_head
        sta bfs_queue_tail

        ; Enqueue start
        ldx bfs_queue_tail
        lda PARAM_A
        sta BFS_QUEUE,x
        inc bfs_queue_tail
        tax
        lda #1
        sta BFS_VISITED,x

@bfs_loop:
        lda bfs_queue_head
        cmp bfs_queue_tail
        bcc :+
        jmp @no_path
:

        ldx bfs_queue_head
        lda BFS_QUEUE,x
        sta bfs_current
        inc bfs_queue_head

        cmp PARAM_B
        bne :+
        jmp @found_path
:

        ; Get box pointer
        jsr get_current_box_ptr

        ; Check adjacents
        ldy #BOX_ADJ0
@adj_loop:
        cpy #BOX_ADJ0+BOX_NUM_ADJ
        bcc :+
        jmp @bfs_loop
:

        sty bfs_adj_offset
        lda (ZP_PTR2_LO),y
        cmp #NO_BOX
        beq @next_adj
        cmp bfs_box_count
        bcs @next_adj

        tax
        jsr box_locked_path     ; locks gate the path only where BOXM is rebuilt
        bmi @next_adj           ; Locked -> skip
        lda BFS_VISITED,x
        bne @next_adj

        lda #1
        sta BFS_VISITED,x
        lda bfs_current
        sta BFS_PARENT,x

        ldy bfs_queue_tail
        txa
        sta BFS_QUEUE,y
        inc bfs_queue_tail

@next_adj:
        ldy bfs_adj_offset
        iny
        jmp @adj_loop

        ; Adjacency is DIRECTED, as SCUMM's box matrix is: an edge a->b
        ; does not imply b->a (Loom room 10's climb-out boxes 5->6->7->8,
        ; MI1 room 4 8->7).  A reverse-edge scan used to make every edge
        ; two-way, which let the ego walk the one-way chain backwards.

@found_path:
        ; Reconstruct path
        lda #0
        sta bfs_path_len
        lda PARAM_B
        sta bfs_node

@reconstruct:
        ldx bfs_path_len
        cpx #MAX_PATH_NODES
        bcs @path_done
        lda bfs_node
        sta bfs_temp_path,x
        inc bfs_path_len
        ldx bfs_node
        lda BFS_PARENT,x
        sta bfs_node
        cmp #NO_BOX
        bne @reconstruct

@path_done:
        ; Reverse into WS_PATH
        lda bfs_path_len
        sta WS_PATH_LEN
        sta PARAM_RESULT
        beq @done

        ldx #0
        ldy bfs_path_len
        dey
@reverse:
        lda bfs_temp_path,y
        sta WS_PATH,x
        inx
        dey
        bpl @reverse

@done:
        rts

@no_path:
        lda #0
        sta WS_PATH_LEN
        sta PARAM_RESULT
        rts

get_current_box_ptr:
        lda bfs_boxes_lo
        sta ZP_PTR2_LO
        lda bfs_boxes_hi
        sta ZP_PTR2_HI
        lda bfs_current
        beq @done_ptr
        tax
@add_size:
        clc
        lda ZP_PTR2_LO
        adc #BOX_SIZE
        sta ZP_PTR2_LO
        lda ZP_PTR2_HI
        adc #0
        sta ZP_PTR2_HI
        dex
        bne @add_size
@done_ptr:
        rts

; ============================================================================
; walk_ignores_boxes - ScummVM Actor::_ignoreBoxes for the walk in flight.
;
; The flag lives in the per-actor class byte VM_ACTOR_CLASS (romcall.h,
; VMSTATE in MAIN's lower half, which Bank 8 sees): OP_ACTOR_CLASS sets it
; from setClass(actor, [+22]) and clears it on [-22] / [0], actorOps Init
; clears it (ScummVM initActor).
;
; WALK_ACTOR_ID 0 means "not stated" = the player, resolved through
; Var[VAR_EGO] the same way _ego_adjust_pos (game_change_room.s) does.
;
; Out: A = 0 obey boxes, non-zero ignore them; Z reflects A.
; Clobbers A, X.
; ============================================================================
VM_ACTOR_CLASS     = $414D      ; romcall.h
ACLASS_IGNOREBOXES = $04
walk_ignores_boxes:
        lda WALK_ACTOR_ID
        bne @have
.if VAR_EGO_ADDR <> 0
.if GAME_EGO_DYNAMIC
        lda VM_EGO_BOUND        ; the actor the ego object represents
.else
        lda VAR_EGO_ADDR
.endif
.endif
@have:  and #$0F
        tax
        lda VM_ACTOR_CLASS,x
        and #ACLASS_IGNOREBOXES
        rts

; ============================================================================
; box_locked — is box X off-limits to the actor this walk call is for?
;
; ScummVM Actor::adjustXYToBeInBox (engines/scumm/actor.cpp):
;     if ((flags & kBoxInvisible) && !((flags & kBoxPlayerOnly) && !isPlayer()))
;             continue;
; i.e. kBoxInvisible ($80) alone locks a box for EVERYONE, but $80 together
; with kBoxPlayerOnly ($20) locks it for the PLAYER ONLY — non-player actors
; walk it freely.  That pair is how SCUMM fences the player out of an NPC's
; own ground: room 30's entry script does setBoxFlags(2/3/7, $A0) to keep
; Guybrush in front of the counter while the storekeeper stands behind it.
; SCUMM64 treated bit 7 as "locked, full stop", so the storekeeper's spawn snap
; could not stay in box 7 and got dragged to the nearest corner of the only
; unlocked box — 28 px (56 original px) to the LEFT, in front of the counter.
;
; In:  X = box index.  Out: N set (bmi) if locked for this walker; A clobbered.
; Preserves X and Y.  isPlayer() is WALK_ACTOR_ID vs Var[VAR_EGO], with an
; unstated id (0) reading as the player so any path that forgets to stage one
; keeps the old, stricter behaviour.
; ============================================================================
box_locked:
        lda BOX_FLAGS,x
        bpl @unlocked           ; not invisible → walkable (N already clear)
        and #$20                ; kBoxPlayerOnly?
        beq @locked             ; invisible only → locked for everyone
        lda WALK_ACTOR_ID
        beq @locked             ; unstated → treat as the player
        cmp VAR_EGO_LO
        bne @notplayer          ; some other actor → the box is theirs
@locked:
        lda #$80                ; N = 1
        rts
@notplayer:
        lda #$00                ; N = 0
@unlocked:
        rts

; ============================================================================
; box_locked_path — box_locked, but only in rooms that rebuild their BOXM.
;
; A lock and a PATH are two different things in SCUMM v4/v5.  Actor::walkActor
; routes through getNextBox(), which reads the BOXM matrix straight out of the
; room resource; kBoxInvisible is consulted in exactly ONE place,
; Actor::adjustXYToBeInBox, i.e. when choosing a DESTINATION box.  So an actor
; standing in — or walking through — a locked box is ordinary, and the only
; thing that makes a lock block a path is an explicit createBoxMatrix(), which
; rebuilds BOXM via areBoxesNeighbors() (false the moment either box is
; invisible).  Rooms that use box locks as a layout mechanism call it; nothing
; else in MI1 does (the list is exactly rooms 7 and 39 today).
;
; The BFS used to call box_locked unconditionally, i.e. it behaved as if
; createBoxMatrix() ran every frame.  Right for the layout rooms, wrong
; everywhere else — and it SEALED THE PLAYER IN: room 12's entry script locks
; boxes 9-12 while the monkey head is shut, and SC_091 (the monkey-head-key
; cutscene) parks the ego at 876,80, inside box 11 whose only neighbour is the
; equally locked box 10.  Every click after that resolved to "no path".
;
; Only the two BFS call sites use this.  Destination selection —
; walk_snap_impl, walk_snap_aabb_impl, target_near_locked_box and
; walk_snap_to_reachable — keeps calling box_locked directly in EVERY room,
; because that half IS adjustXYToBeInBox and is faithful as it stands.
;
; The room list is generated from the IR into game_limits.inc; see
; tools/unpack/extract_box_matrix_rooms.py.  Current room comes from the
; ACTOR_ROOM_TABLE mirror rather than game.c's _current_room because this code
; runs in Bank 8, where MAIN ($4000-$BFFF) is shadowed by cart ROM — and
; reads of the $E000 image return KERNAL ROM, not the copy in RAM.
;
; In:  X = box index.  Out: N set (bmi) if the box blocks the path here.
; Preserves X and Y; clobbers A.
; ============================================================================
ACTOR_ROOM_TABLE = $CEE6         ; romcall.h; entry [0] = the current-room mirror

box_locked_path:
        tya
        pha
        ldy #0
@bp_scan:
        lda boxmatrix_rooms,y
        beq @bp_static          ; 0 terminator → room not listed
        cmp ACTOR_ROOM_TABLE
        beq @bp_dynamic
        iny
        bne @bp_scan            ; list is 0-terminated well before 256
@bp_static:
        pla
        tay
        lda #$00                ; N = 0 → locks do not gate the path here
        rts
@bp_dynamic:
        pla
        tay
        jmp box_locked          ; tail call: X still the box index

boxmatrix_rooms:
        GAME_BOXMATRIX_ROOMS
.if GAME_WALK_SNAP
walk_snap_rooms:
        GAME_WALK_SNAP_ROOMS
.endif

; ============================================================================
; walk_snap_impl - Snap to nearest walkable
; ============================================================================
_walk_snap_impl:
        jsr _walk_find_box_impl
        lda PARAM_RESULT
        cmp #NO_BOX
        beq @snap_need_search   ; Not in any box — do snap search
        tax
        jsr box_locked         ; Check if box is locked
        bmi @snap_need_search   ; Locked — must snap to unlocked box
        jmp @done               ; Unlocked and inside box — point is valid
@snap_need_search:
        ; Report the box this snap resolves to, in PARAM_RESULT, alongside the
        ; snapped point.  ScummVM's Actor::adjustXYToBeInBox picks a box by
        ; PROXIMITY (getClosestPtOnBox over every usable box) and hands it to
        ; setBox(), which is what o5_getActorWalkBox later reads back.  SCUMM64
        ; had no equivalent: the only box lookup was strict containment, which
        ; returns nothing for a point outside every quad — and, thanks to
        ; SCUMM's one-sided compareSlope test, also for every point of a quad
        ; wound the "wrong" way (MI1 ships one: room 2's box 11).  Callers that
        ; want a box out of a failed containment test now read it from here.
        ; Costs no RAM: PARAM_RESULT is a ROM-call parameter byte, ours for the
        ; duration of the call, and no existing WALK_FUNC_SNAP caller reads it.
        lda #NO_BOX
        sta PARAM_RESULT

        lda WALKDATA_PTR_LO
        ora WALKDATA_PTR_HI
        bne :+
        jmp @done
:

        lda #$FF
        sta snap_best_dist

        ; Initialize snap_best (X in half-scale, Y in full-scale)
        ; 16-bit X shift for wide/scrolling rooms
        lda PARAM_X_HI
        lsr a
        lda PARAM_X_LO
        ror a
        sta snap_best_x
        lda PARAM_Y_LO
        sta snap_best_y         ; Y stays at full scale (no lsr)

        lda WALKDATA_PTR_LO
        sta ZP_PTR1_LO
        lda WALKDATA_PTR_HI
        sta ZP_PTR1_HI

        ldy #WD_BOX_COUNT
        lda (ZP_PTR1_LO),y
        sta snap_box_count
        bne :+
        jmp @done
:

        ldy #WD_BOXES_LO
        lda (ZP_PTR1_LO),y
        sta ZP_PTR2_LO
        iny
        lda (ZP_PTR1_LO),y
        sta ZP_PTR2_HI

        ; Convert input coords: X to half-scale (16-bit), Y stays full-scale
        lda PARAM_X_HI
        lsr a
        lda PARAM_X_LO
        ror a
        sta scaled_x        ; scaled_x = game_x / 2
        lda PARAM_Y_LO
        sta scaled_y        ; scaled_y = game_y (full scale)

        ldx #0
@snap_loop:
        cpx snap_box_count
        bcc @snap_in_range
        jmp @apply_best
@snap_in_range:
        stx snap_box_index
        jsr box_locked         ; Check box lock flags
        bmi @snap_skip_locked   ; Locked -> skip

        ; ScummVM's Actor::adjustXYToBeInBox scores each box with
        ; getClosestPtOnBox, which projects the point onto all four EDGES
        ; (closestPtOnLine) — not just the vertices.  Corner-only scoring
        ; cannot express "directly below the middle of a long edge", and that
        ; is exactly what room 15's sun needs: its walk point (140,11) sits
        ; above box 3's top edge (stored 44..95 at y=135), so ScummVM snaps to
        ; (70,135) and the ego ends up right under it, while nearest-corner
        ; sent it to box 9's ledge (34,73) instead — SC_002 then measured the
        ; distance to a point the ego never walks to and printed "I can't
        ; reach it", so "use spyglass with sun" could never detonate the dam.
        ;
        ; So each edge contributes its axis-aligned PROJECTION as an extra
        ; candidate.  Every walkbox edge in the corpus is axis-aligned or
        ; degenerate, and for those the projection IS getClosestPtOnBox's
        ; answer; a slanted edge falls back to its endpoints, i.e. the old
        ; behaviour.  Projected points lie ON the box boundary, so they are
        ; walkable by the same argument corners are and the re-find after the
        ; snap still cannot miss.
        ldx #0                  ; corner cursor: 0, 2, 4, 6
@snap_corner_loop:
        txa
        tay
        lda (ZP_PTR2_LO),y
        sta snap_px             ; corner.x (half-scale)
        iny
        lda (ZP_PTR2_LO),y
        sta snap_py             ; corner.y (full-scale)
        jsr snap_score          ; candidate 1: the corner itself
                                ; (snap_score reads snap_px/py, never writes)

        ; --- candidate 2: this edge's axis-aligned projection ---
        ; Partner corner = the next one, wrapping 8 -> 0.  snap_dx is the only
        ; scratch: it holds the partner coordinate until snap_score is called
        ; (which clobbers snap_dx, by which point we are done with it).
        txa
        clc
        adc #2
        and #7
        tay
        iny                     ; -> partner.y
        lda (ZP_PTR2_LO),y
        cmp snap_py
        bne @snap_try_vert
        ; Horizontal edge (y0 == y1): project scaled_x onto [x0,x1], keep y.
        dey
        lda (ZP_PTR2_LO),y      ; partner.x
        sta snap_dx
        cmp snap_px
        beq @snap_edge_done     ; degenerate point — corner already scored
        jsr snap_clamp_x
        jsr snap_score
        jmp @snap_edge_done
@snap_try_vert:
        sta snap_dx             ; snap_dx = partner.y
        dey
        lda (ZP_PTR2_LO),y      ; partner.x
        cmp snap_px
.if GAME_WALK_SNAP
        beq :+
        jmp @snap_slanted
:
.else
        bne @snap_edge_done     ; slanted — endpoints only
.endif
        ; Vertical edge (x0 == x1): project scaled_y onto [y0,y1], keep x.
        lda snap_py
        cmp snap_dx
        beq @snap_edge_done     ; degenerate
        jsr snap_clamp_y
        jsr snap_score
@snap_edge_done:
        inx
        inx
        cpx #8
        bcs @corners_done
        jmp @snap_corner_loop
@corners_done:
@snap_skip_locked:
        clc
        lda ZP_PTR2_LO
        adc #BOX_SIZE
        sta ZP_PTR2_LO
        lda ZP_PTR2_HI
        adc #0
        sta ZP_PTR2_HI
        ldx snap_box_index
        inx
        jmp @snap_loop

@apply_best:
        ; Convert results back to full-scale game coords
        ; X: multiply by 2 (was half-scale)
        ; Y: already full-scale (no multiply)
        lda snap_best_x
        asl a               ; multiply by 2
        sta PARAM_X_LO
        lda #0
        rol a               ; capture carry from asl
        sta PARAM_X_HI
        lda snap_best_y     ; Y already full-scale
        sta PARAM_Y_LO
        lda #0
        sta PARAM_Y_HI

@done:
        rts

.if GAME_WALK_SNAP
        ; Slanted edge: halve it towards the nearer end, scoring each middle.
        ; It starts from this corner as the nearer one; a line box has the
        ; same edge again from its other end.
@snap_slanted:
        sta sl_far_x
        lda snap_dx
        sta sl_far_y
        lda snap_px
        sta sl_near_x
        lda snap_py
        sta sl_near_y
        lda sl_dist             ; the corner's, from candidate 1
        sta sl_near_dist
        ldy #6
@sl_loop:
        clc
        lda sl_near_x
        adc sl_far_x
        ror a
        sta snap_px
        clc
        lda sl_near_y
        adc sl_far_y
        ror a
        sta snap_py
        jsr snap_score
        lda sl_dist
        cmp sl_near_dist
        bcs @sl_far
        sta sl_near_dist        ; the middle is nearer: near -> far, middle -> near
        lda sl_near_x
        sta sl_far_x
        lda sl_near_y
        sta sl_far_y
        lda snap_px
        sta sl_near_x
        lda snap_py
        sta sl_near_y
        bcc @sl_next            ; always
@sl_far:
        lda snap_px
        sta sl_far_x
        lda snap_py
        sta sl_far_y
@sl_next:
        dey
        bne @sl_loop
        jmp @snap_edge_done
.endif

; ---------------------------------------------------------------------------
; snap_score — score the candidate in snap_px/snap_py against snap_best_*.
; Distance is Manhattan with |dx| taken to SCUMM units (x is stored at half
; width, y 1:1), so the two axes are weighed the way ScummVM's squared
; Euclidean weighs them.  Without the doubling x counts half, which is what
; made box 9's ledge beat box 3's edge for room 15's sun.
; Clobbers A; preserves X and Y.
; ---------------------------------------------------------------------------
snap_score:
        lda scaled_x
        sec
        sbc snap_px
        bcs @ss_dx_pos
        eor #$FF
        adc #1
@ss_dx_pos:
        asl a                   ; half-scale x -> SCUMM units
        bcs @ss_over            ; |dx| >= 128 half-scale: saturate
        sta snap_dx
        lda scaled_y
        sec
        sbc snap_py
        bcs @ss_dy_pos
        eor #$FF
        adc #1
@ss_dy_pos:
        clc
        adc snap_dx
        bcc @ss_test
        ; SATURATE on 8-bit overflow.  Without this the carry is discarded and
        ; a candidate exactly 256 away scores 0 — the best possible distance —
        ; so the FARTHEST candidate in the room wins and nothing can beat it.
        ; Room 33: ego spawns at the cliffside (13,75) = half-scale (6,75);
        ; box 9's corner (411,132) is half-scale (205,132), dx=199 dy=57, sum
        ; 256 -> 0, and ego teleported to x=410 before walking back left.
        ; $FF is safe as the overflow score: it never beats snap_best_dist,
        ; which starts at $FF and is only lowered (`bcs` treats equal as
        ; not-better).  Discarding a >=256 candidate can never lose the true
        ; minimum — any sub-256 candidate already beats it.  If EVERY candidate
        ; overflows, snap_best_{x,y} keep their initial value (the input
        ; point), i.e. "no snap", which is the safe outcome.
@ss_over:
        lda #$FF
@ss_test:
.if GAME_WALK_SNAP
        sta sl_dist
.endif
        cmp snap_best_dist
        bcs @ss_done
        sta snap_best_dist
        lda snap_px
        sta snap_best_x
        lda snap_py
        sta snap_best_y
        lda snap_box_index      ; winner's box — see @snap_need_search
        sta PARAM_RESULT
@ss_done:
        rts

; ---------------------------------------------------------------------------
; snap_clamp_x — snap_px = clamp(scaled_x, snap_px, snap_dx), bounds in either
; order.  snap_clamp_y does the same for snap_py against scaled_y/snap_dx.
; Clobbers A; preserves X and Y.
; ---------------------------------------------------------------------------
snap_clamp_x:
        lda snap_px
        cmp snap_dx
        bcc @cx_px_is_lo
        lda scaled_x            ; snap_dx = low bound, snap_px = high bound
        cmp snap_dx
        bcs @cx_hi_test
        lda snap_dx             ; below the span
        sta snap_px
        rts
@cx_hi_test:
        cmp snap_px
        bcc @cx_inside
        rts                     ; at/above the high end — snap_px already it
@cx_px_is_lo:
        lda scaled_x            ; snap_px = low bound, snap_dx = high bound
        cmp snap_px
        bcc @cx_done            ; below the span — snap_px already the low end
        cmp snap_dx
        bcc @cx_inside
        lda snap_dx             ; above the span
        sta snap_px
@cx_done:
        rts
@cx_inside:
        lda scaled_x
        sta snap_px
        rts

snap_clamp_y:
        lda snap_py
        cmp snap_dx
        bcc @cy_py_is_lo
        lda scaled_y
        cmp snap_dx
        bcs @cy_hi_test
        lda snap_dx
        sta snap_py
        rts
@cy_hi_test:
        cmp snap_py
        bcc @cy_inside
        rts
@cy_py_is_lo:
        lda scaled_y
        cmp snap_py
        bcc @cy_done
        cmp snap_dx
        bcc @cy_inside
        lda snap_dx
        sta snap_py
@cy_done:
        rts
@cy_inside:
        lda scaled_y
        sta snap_py
        rts



; ============================================================================
; _walk_snap_aabb_impl — AABB-clamp nearest-point snap (Bank-8 port of the
; former C rom_walk_snap in romcall.c, relocated here to reclaim ~1.2 KB MAIN).
;
; Faithful port: for the point (PARAM_X half-scaled, PARAM_Y full-scale), find
; the UNLOCKED box whose axis-aligned bounding box has the nearest Manhattan
; clamp-point, and write that clamp-point back to PARAM_X/PARAM_Y. This is the
; AABB-clamp behavior the 5 standalone callers want — DISTINCT from the
; corner-based _walk_snap_impl above.
;
; Input:  PARAM_X (i16, full-scale game x), PARAM_Y_LO (u8, full-scale game y),
;         walkdata ptr @ $CF1A, lock flags @ BOX_FLAGS ($186E+i bit7).
; Output: PARAM_X/PARAM_Y = snapped coords (unchanged if no walkdata / 0 boxes /
;         no unlocked box). Note: like the C original, X round-trips >>1 then <<1,
;         so an odd input X is rounded down to even — preserved deliberately.
; Clobbers: A, X, Y, ZP_PTR1/2, scaled_x/y, tmp_min/max_*, snap_best_x/y, aabb_*.
; ============================================================================
aabb_box_count    = $03EB
aabb_bx           = $03EC
aabb_by           = $03ED
aabb_dist_lo      = $03EE        ; dx, then dx+dy accumulator (lo)
aabb_dist_hi      = $03EF
aabb_best_dist_lo = $03F0
aabb_best_dist_hi = $03F1
; Slanted-edge scratch of _walk_snap_impl: the same bytes, as neither routine
; runs inside the other.
sl_far_x          = aabb_box_count
sl_far_y          = aabb_bx
sl_near_x         = aabb_by
sl_near_y         = aabb_dist_lo
sl_near_dist      = aabb_dist_hi
sl_dist           = aabb_best_dist_lo
; Save slots for the shared bounds temps tmp_min/max_* ($03D1-$03D4). The
; getDist path (vm_queries.s) stashes pos_a (thing_a) at $03D2-$03D4 and reads it
; back AFTER calling rom_walk_snap; get_quad_bounds writes those same bytes, so
; we save/restore them to keep this snap transparent to that region (the old
; C rom_walk_snap used cc65 locals and never touched $03D1-$03D4).
aabb_sav_d1       = $03F4
aabb_sav_d2       = $03F5
aabb_sav_d3       = $03F6
aabb_sav_d4       = $03F7

_walk_snap_aabb_impl:
        ; Bail if no walkdata.
        lda WALKDATA_PTR_LO
        ora WALKDATA_PTR_HI
        bne @have_wd
        rts
@have_wd:
        lda WALKDATA_PTR_LO
        sta ZP_PTR1_LO
        lda WALKDATA_PTR_HI
        sta ZP_PTR1_HI
        ldy #WD_BOX_COUNT
        lda (ZP_PTR1_LO),y
        sta aabb_box_count
        bne @have_boxes
        rts
@have_boxes:
        ; scaled_x = PARAM_X >> 1 (half-scale, 16-bit shift); scaled_y = PARAM_Y_LO
        lda PARAM_X_HI
        lsr a
        lda PARAM_X_LO
        ror a
        sta scaled_x
        lda PARAM_Y_LO
        sta scaled_y
        ; best = (scaled_x, scaled_y), best_dist = $7FFF
        lda scaled_x
        sta snap_best_x
        lda scaled_y
        sta snap_best_y
        lda #$FF
        sta aabb_best_dist_lo
        lda #$7F
        sta aabb_best_dist_hi
        ; ZP_PTR2 = boxes base
        ldy #WD_BOXES_LO
        lda (ZP_PTR1_LO),y
        sta ZP_PTR2_LO
        iny
        lda (ZP_PTR1_LO),y
        sta ZP_PTR2_HI

        ; Preserve the shared bounds temps across get_quad_bounds (see equates):
        ; getDist stashes pos_a in $03D2-$03D4 and reads it after we return.
        lda tmp_min_x
        sta aabb_sav_d1
        lda tmp_max_x
        sta aabb_sav_d2
        lda tmp_min_y
        sta aabb_sav_d3
        lda tmp_max_y
        sta aabb_sav_d4

        ldx #GAME_FIRST_VALID_BOX
@box_loop:
        cpx aabb_box_count
        bcc @in_range
        jmp @apply
@in_range:
        jsr box_locked
        bpl @not_locked                 ; bit7 = locked → skip (branch range: invert + jmp)
        jmp @skip
@not_locked:
        jsr get_quad_bounds             ; tmp_min/max_x/y; preserves X

        ; bx = clamp(scaled_x, min_x, max_x)
        lda scaled_x
        cmp tmp_min_x
        bcs @bx_ge_min
        lda tmp_min_x
@bx_ge_min:
        cmp tmp_max_x
        bcc @bx_set
        lda tmp_max_x
@bx_set:
        sta aabb_bx
        ; by = clamp(scaled_y, min_y, max_y)
        lda scaled_y
        cmp tmp_min_y
        bcs @by_ge_min
        lda tmp_min_y
@by_ge_min:
        cmp tmp_max_y
        bcc @by_set
        lda tmp_max_y
@by_set:
        sta aabb_by

        ; dx = |scaled_x - bx|
        lda scaled_x
        sec
        sbc aabb_bx
        bcs @dx_pos
        eor #$FF
        adc #1
@dx_pos:
        sta aabb_dist_lo
        ; dy = |scaled_y - by|
        lda scaled_y
        sec
        sbc aabb_by
        bcs @dy_pos
        eor #$FF
        adc #1
@dy_pos:
        ; dist16 = dx + dy
        clc
        adc aabb_dist_lo
        sta aabb_dist_lo
        lda #0
        adc #0
        sta aabb_dist_hi

        ; if dist16 < best_dist16 → update
        lda aabb_dist_hi
        cmp aabb_best_dist_hi
        bcc @better
        bne @skip
        lda aabb_dist_lo
        cmp aabb_best_dist_lo
        bcs @skip
@better:
        lda aabb_dist_lo
        sta aabb_best_dist_lo
        lda aabb_dist_hi
        sta aabb_best_dist_hi
        lda aabb_bx
        sta snap_best_x
        lda aabb_by
        sta snap_best_y
@skip:
        clc
        lda ZP_PTR2_LO
        adc #BOX_SIZE
        sta ZP_PTR2_LO
        bcc @no_carry
        inc ZP_PTR2_HI
@no_carry:
        inx
        jmp @box_loop

@apply:
        ; Restore the shared bounds temps we borrowed (keeps pos_a intact for
        ; the getDist caller).
        lda aabb_sav_d1
        sta tmp_min_x
        lda aabb_sav_d2
        sta tmp_max_x
        lda aabb_sav_d3
        sta tmp_min_y
        lda aabb_sav_d4
        sta tmp_max_y

        ; PARAM_X = best_x << 1 (16-bit), PARAM_Y = best_y (full-scale).
        ;
        ; When the clamp did not move x, hand back the caller's x UNCHANGED.
        ; The box grid is half game-x, so the >>1 / <<1 round trip quantises
        ; an odd x down to even and throws away a whole game unit for a point
        ; that was already inside the box.  _walk_snap_impl has always left an
        ; in-box point alone (it branches to @done without writing PARAM_X);
        ; this variant wrote the rounded value out unconditionally.
        ;
        ; svc_getdist MEASURES with this result, and a lost game unit is worth
        ; two SCUMM units there.  Room 3's fort walk point is x=59, sitting on
        ; box 16's corner: the clamp finds it at distance 0 and then returned
        ; 58, which put the arriving ego inside the poll's own `dist <= 2`
        ; trigger radius and made room 80 impossible to leave.
        lda snap_best_x
        cmp scaled_x
        beq @x_keep
        asl a
        sta PARAM_X_LO
        lda #0
        rol a
        sta PARAM_X_HI
@x_keep:
        lda snap_best_y
        sta PARAM_Y_LO
        lda #0
        sta PARAM_Y_HI
        rts

; ============================================================================
; _walk_adjust_pos_impl — ScummVM Actor::adjustXYToBeInBox + setBox, in one
; ROM call.
;
; SCUMM never leaves an actor standing outside every walkbox: Actor::putActor
; funnels through adjustActorPos(), which moves the actor INTO a box and then
; setBox()es it — and setBox() is what re-derives the actor's scale
; (setupActorScale).  SCUMM64's placement paths wrote _actor_x/_actor_y raw, so
; ego could stand off-box, and everything downstream that asks "which box is
; ego in?" got NO_BOX.
;
; _walk_snap_impl is already the faithful half: it runs the quad containment
; test first (point_in_box == ScummVM checkXYInBoxBounds) and leaves the point
; ALONE when it is already inside an unlocked box, otherwise moves it to the
; nearest box corner — corners are walkable by construction, so the re-find
; below cannot miss.  (The AABB variant is NOT usable here: a point inside a
; quad's bounding box but outside the quad itself gets distance 0 and is left
; where it is, i.e. still off-box.)
;
; Input:  PARAM_X (i16 full-scale), PARAM_Y (i16 full-scale).
; Output: PARAM_X/PARAM_Y = adjusted position, PARAM_RESULT = its box, or
;         NO_BOX when the room genuinely has no walkdata / no boxes.
; ============================================================================
_walk_adjust_pos_impl:
        jsr _walk_snap_impl
        jmp _walk_find_box_impl         ; sets PARAM_RESULT; tail-call

; ============================================================================
; _walk_npc_box_impl — the NPC slots' stored walkbox (ScummVM Actor::_walkbox).
;
; ScummVM keeps a walkbox on every actor: putActor -> adjustActorPos sets it
; (adjustXYToBeInBox), every walk step keeps it on the box the path is in, and
; _ignoreBoxes leaves it kInvalidBox.  getActorWalkBox returns it, the z-plane
; mask comes from it (getMaskFromBox) and so does the scale (setupActorScale).
;
; State in MAIN's VMSTATE (vm/vm_main_state.s, romcall.h NPC_BOX), which this
; bank and MAIN both reach with absolute addressing:
;   NPC_BOX[2]    stored box per NPC slot, $FF = none (empty slot, parked,
;                 IgnoreBoxes, no walkdata).  Derived: never saved.
;   NB_ACTOR/NB_ROOM/NB_WALKED[2], NB_XY[slot*4 + 0..2]: the key it was
;                 computed for, so a standing NPC costs a few compares.
;
; A slot is recomputed only when its key changed:
;   - walking, or walking at the last call (the step that ends a walk moves
;     the actor one last time): the walker slot's own WS_CURRENT_BOX, kept
;     across a mid-step NO_BOX, as the ego keeps its tier;
;   - otherwise (putActor, slot bind, room-entry seed): find_box keeping the
;     stored box while it still contains the point, so an actor moved by
;     putActor every frame pays one containment test; then the proximity snap
;     when no box holds it, as the ego's getActorWalkBox does.
; A new actor in the slot, or a new room, forgets the stored box first.
;
; Known divergence, shared with the ego: ScummVM's adjustXYToBeInBox scans
; boxes from the highest index down, so on an edge two boxes share it answers
; the higher one; find_box scans upward.
;
; In:  PARAM_SLOT = NPC slot 0/1, or 2 = both;
;      $CF04/$CF05 = the walker slot NPC slot 0/1 uses (npc_walk.s npc1/npc2_wslot,
;      staged by game/npc_box.s — cc65 data is not visible from here).
; Out: PARAM_RESULT = the stored box of the (last) slot.
; Clobbers PARAM_X/PARAM_Y and the find/snap temps.
; ============================================================================
NPC_BOX         = $415D         ; romcall.h; VMSTATE
NPC_BOX_KEY     = $415F         ; actor[2], room[2], walked[2], xy[8]
NB_ACTOR        = NPC_BOX_KEY
NB_ROOM         = NPC_BOX_KEY+2
NB_WALKED       = NPC_BOX_KEY+4
NB_XY           = NPC_BOX_KEY+6 ; 8 B, stride 4 like the position block
NPC_SLOT0_ACTOR = $02D8         ; romcall.h; slot 1 at +1
NPC1_X          = $0C00         ; NPC slot 0 {x lo, x hi, y lo, y hi}; slot 1 +4
NPC1_WALKING    = $0C10         ; slot 1 at +1
; The walker slot each NPC slot uses arrives in PARAM_AX_LO/+1 ($CF04/$CF05,
; staged by game/npc_box.s from npc_walk.s npc1_wslot/npc2_wslot).
_walk_npc_box_impl:
        lda PARAM_SLOT
        cmp #2
        bcc nb_one
        lda #0
        sta PARAM_SLOT
        jsr nb_one
        lda #1
        sta PARAM_SLOT
nb_one:
        ldx PARAM_SLOT
        ldy #0                          ; Y != 0: the key changed
        lda NPC_SLOT0_ACTOR,x
        bne @bound
        sta NB_ACTOR,x                  ; any actor bound later is new
        beq @none                       ; always
@bound: cmp NB_ACTOR,x
        beq :+
        sta NB_ACTOR,x
        ldy #$80
:       lda ACTOR_ROOM_TABLE            ; [0] = current room
        cmp NB_ROOM,x
        beq :+
        sta NB_ROOM,x
        ldy #$80
:       tya
        bpl :+
        lda #NO_BOX                     ; new actor or room: nothing carries over
        sta NPC_BOX,x
        lda #0
        sta NB_WALKED,x
:       lda NPC1_WALKING,x
        ora NB_WALKED,x
        sta tmp_box_count               ; walked flag (read before any find)
        lda NPC1_WALKING,x
        sta NB_WALKED,x
        txa
        asl a
        asl a
        tax                             ; X = position block offset
        lda NPC1_X,x
        cmp NB_XY,x
        beq :+
        sta NB_XY,x
        iny
:       lda NPC1_X+1,x
        cmp NB_XY+1,x
        beq :+
        sta NB_XY+1,x
        iny
:       lda NPC1_X+2,x
        cmp NB_XY+2,x
        beq :+
        sta NB_XY+2,x
        iny
:       tya
        bne @recompute
@keep:  ldx PARAM_SLOT
        lda NPC_BOX,x
        sta PARAM_RESULT
        rts
@none:  lda #NO_BOX
        jmp @store
@recompute:
        lda NPC1_X+1,x
        bmi @none                       ; x < 0: parked, not placed
        lda NPC1_X,x                    ; PARAM_X/PARAM_Y = the position
        sta PARAM_X_LO
        lda NPC1_X+1,x
        sta PARAM_X_HI
        lda NPC1_X+2,x
        sta PARAM_Y_LO
        lda NPC1_X+3,x
        sta PARAM_Y_HI
        ldx PARAM_SLOT
        lda NPC_SLOT0_ACTOR,x
        and #$0F
        tay
        lda VM_ACTOR_CLASS,y
        and #ACLASS_IGNOREBOXES
        bne @none                       ; IgnoreBoxes: kInvalidBox
        lda tmp_box_count
        beq @find
        ; Walking: the walker slot's box — its working set if loaded, else
        ; its backing record (block A saved in address order).
        ldy PARAM_AX_LO,x
        cpy ACTIVE_WALK_SLOT
        bne :+
        lda WS_CURRENT_BOX
        jmp @walked
:       cpy #MAX_WALKERS
        bcs @find
        lda ws_scalar_base_lo,y
        sta ZP_PTR1_LO
        lda ws_scalar_base_hi,y
        sta ZP_PTR1_HI
        ldy #(WS_CURRENT_BOX-WS_BLOCK_A_BASE)
        lda (ZP_PTR1_LO),y
@walked:
        cmp #NO_BOX
        beq @keep                       ; between boxes mid-step: keep the last
        bne @store                      ; always
@find:  lda NPC_BOX,x
        sta PARAM_RESULT                ; hint: the stored box
        jsr walk_find_box_hinted
        lda PARAM_RESULT
        cmp #NO_BOX
        bne @store
        lda WALKDATA_PTR_LO
        ora WALKDATA_PTR_HI
        beq @none                       ; no walkdata: nothing to snap to
        ; adjustXYToBeInBox on behalf of this actor: box_locked's
        ; kBoxPlayerOnly test reads WALK_ACTOR_ID; put the old one back so a
        ; walk in flight keeps its own (svc_getdist does the same).
        lda WALK_ACTOR_ID
        pha
        ldx PARAM_SLOT
        lda NPC_SLOT0_ACTOR,x
        sta WALK_ACTOR_ID
        jsr _walk_snap_impl
        pla
        sta WALK_ACTOR_ID
        lda PARAM_RESULT
@store: ldx PARAM_SLOT
        sta NPC_BOX,x
        sta PARAM_RESULT
        rts

; ============================================================================
; target_near_locked_box — return A=1 if (PARAM_X, PARAM_Y) sits within ±2
; of some LOCKED box's AABB, else A=0. Used at @bfs_failed to distinguish
; "find_box missed a locked box because the click lands just past its edge"
; (room-85 house at (137,107) vs box 42 LR at (136,107)) from "target is in
; open space, far from any lock" (room-33 Scumm Bar door in the gap between
; boxes 9 and 10). The former still needs walk_snap_to_reachable; the
; latter should fall through to the original @direct_walk.
; Input:   PARAM_X (i16 half-scale), PARAM_Y_LO (u8 full-scale).
; Output:  A = 1 (near) or 0 (not), Z reflects A.
; Clobbers: A, X, Y, ZP_PTR1/2, tmp_box_count, tmp_min/max_x/y, scaled_x/y.
; ============================================================================
TNL_TOL = 2
; Bits set in A on return: bit 0 = near an UNLOCKED box the failed BFS
; reached, bit 1 = near a LOCKED box, bit 2 = near an UNLOCKED box it did NOT
; reach (BFS_VISITED, so only meaningful after a _walk_find_path_impl run).
; 0 = target is >TNL_TOL from every walkbox's AABB.
tnl_result = $03EA
target_near_locked_box:
        ; scaled_x = PARAM_X >> 1 (bundle scale)
        lda PARAM_X_HI
        lsr a
        lda PARAM_X_LO
        ror a
        sta scaled_x
        lda PARAM_Y_LO
        sta scaled_y

        lda #0
        sta tnl_result                  ; clear accumulated flags

        lda WALKDATA_PTR_LO
        ora WALKDATA_PTR_HI
        bne :+
        jmp @tnl_done
:
        lda WALKDATA_PTR_LO
        sta ZP_PTR1_LO
        lda WALKDATA_PTR_HI
        sta ZP_PTR1_HI

        ldy #WD_BOX_COUNT
        lda (ZP_PTR1_LO),y
        sta tmp_box_count
        bne :+
        jmp @tnl_done
:

        ldy #WD_BOXES_LO
        lda (ZP_PTR1_LO),y
        sta ZP_PTR2_LO
        iny
        lda (ZP_PTR1_LO),y
        sta ZP_PTR2_HI

        ldx #0
@tnl_loop:
        cpx tmp_box_count
        bcs @tnl_done

        ; Compute AABB of the current box into tmp_min/max_x/y.
        jsr get_quad_bounds             ; preserves X

        ; scaled_x >= min_x - TOL  ⇔  scaled_x + TOL >= min_x
        lda scaled_x
        clc
        adc #TNL_TOL
        bcs @tnl_x_low_ok               ; overflow → always >= min_x
        cmp tmp_min_x
        bcc @tnl_next                   ; too far left
@tnl_x_low_ok:
        ; scaled_x <= max_x + TOL
        lda tmp_max_x
        clc
        adc #TNL_TOL
        bcs @tnl_x_hi_ok
        cmp scaled_x
        bcc @tnl_next                   ; too far right
@tnl_x_hi_ok:
        lda scaled_y
        clc
        adc #TNL_TOL
        bcs @tnl_y_low_ok
        cmp tmp_min_y
        bcc @tnl_next
@tnl_y_low_ok:
        lda tmp_max_y
        clc
        adc #TNL_TOL
        bcs @tnl_y_hi_ok
        cmp scaled_y
        bcc @tnl_next
@tnl_y_hi_ok:
        ; Within tolerance: record locked/unlocked bit.
        jsr box_locked
        bpl @tnl_hit_unlocked
        lda #2
        ora tnl_result
        sta tnl_result
        jmp @tnl_next
@tnl_hit_unlocked:
        lda BFS_VISITED,x               ; reachable from the walk's start box?
        beq @tnl_hit_unreach
        lda #1
        bne @tnl_or                     ; always
@tnl_hit_unreach:
        lda #4                          ; open, but the failed BFS never got there
@tnl_or:
        ora tnl_result
        sta tnl_result

@tnl_next:
        clc
        lda ZP_PTR2_LO
        adc #BOX_SIZE
        sta ZP_PTR2_LO
        bcc :+
        inc ZP_PTR2_HI
:       inx
        jmp @tnl_loop

@tnl_done:
        lda tnl_result
        rts

; ============================================================================
; walk_snap_to_reachable - Snap target to closest corner of a reachable box.
;
; Input:  PARAM_X/Y        = target position (full-scale game coords)
;         BFS_VISITED[i]   = non-zero for boxes reachable from the BFS start.
;                            Must have been populated by a prior
;                            _walk_find_path_impl call.
; Output: PARAM_X/Y        = corner of closest reachable unlocked box
;         PARAM_RESULT     = box index of that corner, or NO_BOX if nothing
;                            reachable (or no walkdata).
;
; Used by _walk_start_impl when BFS to the chosen end box fails (e.g. bridge
; boxes are LOCKED and cut off the destination). Instead of the old
; flag-ignoring direct walk, we route to the nearest reachable corner so
; the actor stops at the locked-region boundary.
; ============================================================================
; Frontier-tracking temps ($03E2-$03E5): the "frontier best" candidate is a
; corner of a reachable unlocked box that's shared with at least one
; BFS-unreachable adjacent box — i.e. a corner on the edge of the reachable
; region facing a locked area. Biasing the snap toward these makes ego stop
; at the natural lock-boundary on the walk path to the target, so when the
; target is past a bottleneck walkbox (e.g. Melee bridge box 33, whose only
; target-side neighbour is locked box 34), ego ends up AT the far endpoint
; of that bottleneck box — traversing it during the walk and letting
; LS_200's getDist poll intercept on the way. Without the bias, "closest
; Manhattan corner" picks the box nearest to the target coords, which may
; not route ego across the bottleneck (e.g. house click above the bridge).
snap_best_frontier_dist = $03E2
snap_best_frontier_x    = $03E3
snap_best_frontier_y    = $03E4
snap_best_frontier_box  = $03E5
fr_saved_outer_y        = $03E6
fr_adj_idx              = $03E7
; Local copy of the walkbox array base. bfs_boxes_lo/hi is NOT reliable
; when walk_snap_to_reachable runs after a BFS that failed its PARAM_B
; range check (e.g. end_box = NO_BOX), because that fails before BFS
; writes bfs_boxes_*.
snap_boxes_base_lo      = $03E8
snap_boxes_base_hi      = $03E9
; Max extra distance we're willing to pay to route ego through a frontier
; (lock-boundary) corner instead of the overall-closest corner.
; - house/lights clicks (target in a locked box past the bridge): overall
;   best sits ~74 away, frontier ~80 → within slop, frontier wins.
; - island/shore clicks (target outside every box, directly above the
;   walkpath): overall best sits ~13 away, frontier ~150 → far outside
;   slop, overall wins.
SNAP_FRONTIER_SLOP = 32
; The verb's SC_002 "I can't reach it" check is getDist(<=16), Chebyshev in
; full-scale X (max(|dx|,|dy|) <= 16). When the overall-closest reachable corner
; is already within that of the target, use it and skip the frontier override —
; ego lands close enough for the gate to pass. Only route to the frontier
; bottleneck when the target is genuinely far behind a lock (Melee bridge).
; The corner store is half-scale X, so the inline test at @snap_r_apply checks
; dx_half <= 8 (==> dx_full <= 16) AND dy <= 16.
; History: this was a Manhattan-half-X `< 17` test (SNAP_NEAR_TARGET) which
; over-counted dx+dy and missed the forest RIGHT exit's box-2 corner — Manhattan
; 17 but getDist 13 — by one, stranding ego 69px short of obj 668's off-screen
; (169,111) walk-point. The forest left exit (dx0/dy10) satisfies both tests.
SNAP_GETDIST_MAX = 16
walk_snap_to_reachable:
        ; ScummVM first: Actor::adjustXYToBeInBox picks the nearest point of
        ; any visible box, PROJECTING onto edges (getClosestPtOnBox), and
        ; _walk_snap_impl is SCUMM64's port of exactly that.  If its point lies in
        ; a box this walk can reach AND within the verb's getDist reach of the
        ; target, take it.  The corner-only search below cannot: room 39's
        ; caves sit 6 px above a zero-height ledge (walk y=47, ledge y=53), so
        ; the nearest CORNER is 30 px off and SC_002 said "I can't reach it" on
        ; a cave the ego could walk right under; and LS_202's seam walk to
        ; x=152 landed on box 26's corner at x=160, then waited for
        ; `x > 160` — off the left view's edge — forever.  Restricting the
        ; override to in-reach results leaves far-target behaviour (the
        ; frontier bias the Melee bridge relies on) untouched.
        ; Clobbers PARAM_X/Y, so everything below reads WS_FINAL_* (the caller
        ; reloads PARAM_X/Y from it before calling — same values).
        jsr _walk_snap_impl     ; -> snap_best_x/y, scaled_x/y, PARAM_RESULT
        ldx PARAM_RESULT
        inx                     ; NO_BOX ($FF) -> 0
        beq @snap_r_scumm_miss
        lda BFS_VISITED-1,x     ; reachable from the start box?
        beq @snap_r_scumm_miss
        jsr snap_r_near         ; C=0: within getDist reach of the target
        bcs @snap_r_scumm_miss
        jmp @snap_r_apply_overall ; PARAM_RESULT already names the box
@snap_r_scumm_miss:

        lda #NO_BOX
        sta PARAM_RESULT
        lda #$FF
        sta snap_best_dist
        sta snap_best_frontier_dist

        ; Default best to original target (half-scale X, full-scale Y)
        lda WS_FINAL_X_HI
        lsr a
        lda WS_FINAL_X_LO
        ror a
        sta snap_best_x
        lda WS_FINAL_Y_LO
        sta snap_best_y

        lda WALKDATA_PTR_LO
        ora WALKDATA_PTR_HI
        bne :+
        jmp @snap_r_done
:
        lda WALKDATA_PTR_LO
        sta ZP_PTR1_LO
        lda WALKDATA_PTR_HI
        sta ZP_PTR1_HI

        ldy #WD_BOX_COUNT
        lda (ZP_PTR1_LO),y
        sta snap_box_count
        bne :+
        jmp @snap_r_done
:

        ldy #WD_BOXES_LO
        lda (ZP_PTR1_LO),y
        sta ZP_PTR2_LO
        sta snap_boxes_base_lo
        iny
        lda (ZP_PTR1_LO),y
        sta ZP_PTR2_HI
        sta snap_boxes_base_hi

        ; Convert target to the corner coordinate system: X half-scale, Y full
        lda WS_FINAL_X_HI
        lsr a
        lda WS_FINAL_X_LO
        ror a
        sta scaled_x
        lda WS_FINAL_Y_LO
        sta scaled_y

        ldx #0
@snap_r_loop:
        cpx snap_box_count
        bcc @snap_r_in_range
        jmp @snap_r_apply
@snap_r_in_range:
        stx snap_box_index

        ; Must be reachable (BFS-visited) and unlocked.
        lda BFS_VISITED,x
        bne @snap_r_check_lock
        jmp @snap_r_skip_box
@snap_r_check_lock:
        jsr box_locked
        bpl @snap_r_unlocked        ; locked (defensive — BFS already filters)
        jmp @snap_r_skip_box
@snap_r_unlocked:

        ldy #0
@snap_r_corner:
        lda (ZP_PTR2_LO),y
        sta snap_px
        iny
        lda (ZP_PTR2_LO),y
        sta snap_py
        iny

        lda scaled_x
        sec
        sbc snap_px
        bcs @snap_r_dx_pos
        eor #$FF
        adc #1
@snap_r_dx_pos:
        sta snap_dx

        lda scaled_y
        sec
        sbc snap_py
        bcs @snap_r_dy_pos
        eor #$FF
        adc #1
@snap_r_dy_pos:
        clc
        adc snap_dx

        ; At this point A = Manhattan distance from current corner to target.
        ; Track TWO bests: overall closest, and closest among frontier
        ; corners (shared with a BFS-unreachable adj).
        pha                         ; save dist
        cmp snap_best_dist
        bcs @snap_r_not_overall
        sta snap_best_dist
        lda snap_px
        sta snap_best_x
        lda snap_py
        sta snap_best_y
        lda snap_box_index
        sta PARAM_RESULT
@snap_r_not_overall:
        pla                         ; restore dist in A
        sty fr_saved_outer_y        ; save corner-loop Y (reads snap_px/py)

        ; Check whether this corner (snap_px, snap_py) is a frontier corner:
        ; shared with any adj box whose BFS_VISITED bit is 0 (unreachable).
        ; Use fr_adj_idx as the inner loop counter so Y stays free for
        ; indirect loads on both X's adj bytes and adj_y's endpoint bytes.
        pha                         ; save dist for frontier compare
        lda #BOX_ADJ0
        sta fr_adj_idx
@fr_adj_loop:
        lda fr_adj_idx
        cmp #BOX_ADJ0+BOX_NUM_ADJ
        bcs @fr_end_of_adjs
        tay
        lda (ZP_PTR2_LO),y          ; X's adj[slot]
        cmp #NO_BOX
        beq @fr_next_slot
        cmp snap_box_count
        bcs @fr_next_slot
        tax                         ; X = adj_y
        lda BFS_VISITED,x
        bne @fr_next_slot           ; reachable → not a frontier adj
        ; Unreachable adj: compute its box pointer = boxes_base + adj_y * BOX_SIZE.
        lda snap_boxes_base_lo
        sta ZP_PTR1_LO
        lda snap_boxes_base_hi
        sta ZP_PTR1_HI
@fr_mul:
        cpx #0
        beq @fr_mul_done
        clc
        lda ZP_PTR1_LO
        adc #BOX_SIZE
        sta ZP_PTR1_LO
        lda ZP_PTR1_HI
        adc #0
        sta ZP_PTR1_HI
        dex
        bne @fr_mul
@fr_mul_done:
        ; Compare corner (snap_px, snap_py) with adj_y.ul / adj_y.lr.
        ldy #0                      ; BOX_UL_X
        lda (ZP_PTR1_LO),y
        cmp snap_px
        bne @fr_try_lr
        ldy #1                      ; BOX_UL_Y
        lda (ZP_PTR1_LO),y
        cmp snap_py
        beq @fr_match
@fr_try_lr:
        ldy #4                      ; BOX_LR_X
        lda (ZP_PTR1_LO),y
        cmp snap_px
        bne @fr_next_slot
        ldy #5                      ; BOX_LR_Y
        lda (ZP_PTR1_LO),y
        cmp snap_py
        beq @fr_match
@fr_next_slot:
        inc fr_adj_idx
        jmp @fr_adj_loop
@fr_match:
        ; Frontier corner! Update frontier best if closer.
        pla                         ; dist in A
        cmp snap_best_frontier_dist
        bcs @fr_exit
        sta snap_best_frontier_dist
        lda snap_px
        sta snap_best_frontier_x
        lda snap_py
        sta snap_best_frontier_y
        lda snap_box_index
        sta snap_best_frontier_box
        jmp @fr_exit
@fr_end_of_adjs:
        pla                         ; discard dist (no frontier match)
@fr_exit:
        ldy fr_saved_outer_y

@snap_r_not_better:
        cpy #8
        bcs @snap_r_corners_done
        jmp @snap_r_corner
@snap_r_corners_done:
@snap_r_skip_box:
        clc
        lda ZP_PTR2_LO
        adc #BOX_SIZE
        sta ZP_PTR2_LO
        lda ZP_PTR2_HI
        adc #0
        sta ZP_PTR2_HI
        ldx snap_box_index
        inx
        jmp @snap_r_loop

@snap_r_apply:
        ; Prefer the frontier best only when it's no worse than the overall
        ; best by more than SNAP_FRONTIER_SLOP. Frontier corners sit on the
        ; lock-boundary of the reachable region: routing ego there crosses
        ; the bottleneck box so on-walk proximity polls (LS_200 etc.) can
        ; intercept. When the target is just outside every box (no lock
        ; involved), overall-closest is much nearer and wins by a landslide.
        ; If the overall-closest reachable corner is already within the verb's
        ; getDist(<=16, Chebyshev full-X) reach of the target, use it — don't let
        ; the frontier bias pull ego to a lock-edge corner on the far side.
        ; Corner store is half-scale X, so getDist<=16 == dx_half<=8 AND dy<=16.
        ; (Forest left exit obj669: dx0/dy10. Forest RIGHT exit obj668: box2
        ; corner dx_half4/dy13 = getDist 13 — Manhattan 17 used to miss it.)
        jsr snap_r_near
        bcc @snap_r_apply_overall
@snap_r_try_frontier:
        lda snap_best_frontier_dist
        cmp #$FF
        beq @snap_r_apply_overall   ; no frontier match found
        ; Compute overall_best + SNAP_FRONTIER_SLOP, saturating at $FF.
        clc
        lda snap_best_dist
        adc #SNAP_FRONTIER_SLOP
        bcc :+
        lda #$FF                    ; saturate (anything < $FF beats this)
:       cmp snap_best_frontier_dist
        bcc @snap_r_apply_overall   ; frontier_dist > overall+slop → overall
        lda snap_best_frontier_x
        sta snap_best_x
        lda snap_best_frontier_y
        sta snap_best_y
        lda snap_best_frontier_box
        sta PARAM_RESULT
@snap_r_apply_overall:
        ; Convert best corner back: X half→full (×2), Y stays full
        lda snap_best_x
        asl a
        sta PARAM_X_LO
        lda #0
        rol a
        sta PARAM_X_HI
        lda snap_best_y
        sta PARAM_Y_LO
        lda #0
        sta PARAM_Y_HI

@snap_r_done:
        rts

; snap_r_near — C=0 if snap_best_x/y is within the verb's getDist reach of
; scaled_x/y (dx_half <= 8, i.e. dx_full <= 16, AND dy <= 16), else C=1.
; Clobbers A.
snap_r_near:
        lda scaled_x
        sec
        sbc snap_best_x
        bcs :+
        eor #$FF
        adc #1
:       cmp #(SNAP_GETDIST_MAX / 2 + 1)     ; dx_half > 8 -> dx_full > 16 -> far
        bcs @far
        lda scaled_y
        sec
        sbc snap_best_y
        bcs :+
        eor #$FF
        adc #1
:       cmp #(SNAP_GETDIST_MAX + 1)         ; dy <= 16 (& dx_half<=8) -> near
@far:
        rts

; ============================================================================
; walk_start_impl - Start walking to target (with pathfinding + fallback)
; Input: PARAM_X/Y = target position
;        Actor position pre-stored at saved_actor_* ($CFD3-$CFD6) by C caller
; ============================================================================
_walk_start_impl:
        ; Phase 1 of NPC walkbox-aware pathfinding: swap to PARAM_SLOT
        ; before touching any WS_* state. For slot 0 (ego) this is a
        ; no-op — ACTIVE_WALK_SLOT is initialised to 0 and Phase 1 has
        ; no other clients.
        jsr walk_swap_to

        ; Clear walk-truncated flag; set by the BFS-fail fallback if the
        ; end box is unreachable and we end up snapping the destination
        ; to the nearest reachable corner. Game.c reads it to suppress
        ; verb dispatch on truncated walks (ego didn't reach the target).
        lda #0
        sta _walk_truncated
        sta _walk_arrived_adj

        ; Destination box, adjusted as ScummVM's startWalkActor does for every
        ; walk: adjustXYToBeInBox moves a target that lies inside a LOCKED
        ; (kBoxInvisible) box to the nearest point on an unlocked one.
        ; walk_snap_impl is that function, but until 2026-10-19 it only ran for
        ; targets OUTSIDE every box, so a script walk into a locked box was
        ; taken as-is -- and since 2026-09-16 the search ignores locks outside
        ; the box-matrix rooms, so the walk then routed THROUGH locked boxes.
        ; The Damn Forest's EN walks the ego to (147,120) after it enters by
        ; the right path; in a cell that locks that lane (room 218: box 8) it
        ; went left to x=51, down and back, where the original snaps to
        ; (147,110) in the open box 5 and steps straight there.
        ; A target outside every box is still left alone here (NO_BOX): the
        ; frontier fallback at @bfs_failed owns that case (Melee house).
        ; orig_end_box keeps the box the RAW target was in, locked or not.
        ; An _ignoreBoxes actor skips all of it (comment at the second test).
        jsr walk_ignores_boxes
        bne @dest_done
        jsr _walk_find_box_impl ; PARAM_X/Y = target, handed back untouched
        ldx PARAM_RESULT
        stx orig_end_box
        cpx #NO_BOX
        beq @dest_done
        jsr box_locked
        bpl @dest_done
        jsr _walk_snap_impl     ; PARAM_X/Y moved; PARAM_RESULT = its box
@dest_done:

        lda PARAM_RESULT
        jsr set_walk_dest

        ; ScummVM Actor::startWalkActor: an actor with _ignoreBoxes never has
        ; its destination pulled into a walkbox — adjustXYToBeInBox is skipped
        ; and _walkbox goes invalid — so it walks straight at the raw target.
        ; MI1 uses that both to park actors off the walkable quads and to land
        ; one on an EXACT coordinate a script then polls: the cannibal
        ; village's three-headed monkey walks to x=270 with class 22 set, and
        ; SC_103 spins on `getActorX(8) == 270`.  Box-snapping the destination
        ; parked it on the nearest box corner (260) and wedged the cutscene
        ; forever.  The spawn-side twin of this test is drain_putact.s
        ; npc_snap_slotN / game_change_room.s _ego_adjust_pos.
        jsr walk_ignores_boxes
        beq @obey_boxes
        jmp @direct_walk
@obey_boxes:

        ; Find start box (use saved actor position from $CFD3-$CFD6): the
        ; walker's STORED box while it still contains the actor, else the
        ; geometric scan.  ScummVM walks from Actor::_walkbox.  A first-match
        ; scan answers the lower-numbered of two boxes sharing an edge, so a
        ; walk started on the edge it had just crossed flipped the stored box
        ; back: room 29's x=128 edge (box 1 | box 6) took the ego 6 -> 1 -> 6
        ; as LS_210 walked it on, LS_200 (`box > 4` starts the voodoo talk,
        ; `box < 4` re-arms it) restarted LS_210 a tick after its start, and
        ; the restart saved the dialogue's VAR_VERB_SCRIPT 14 as the one to
        ; put back: every verb dead after the talk.
        lda saved_actor_x_lo
        sta PARAM_X_LO
        lda saved_actor_x_hi
        sta PARAM_X_HI
        lda saved_actor_y_lo
        sta PARAM_Y_LO
        lda saved_actor_y_hi
        sta PARAM_Y_HI
        ; The ego goes through the ego lookup (stamp first, and a locked
        ; stored box after a put without the walker is dropped — MI2 room
        ; 66's monkey head, _walk_find_ego_box_impl); NPCs keep the hint.
        lda ACTIVE_WALK_SLOT
        bne @start_npc_hint
        jsr _walk_find_ego_box_impl
        jmp @start_have_box
@start_npc_hint:
        lda WS_CURRENT_BOX
        sta PARAM_RESULT
        jsr walk_find_box_hinted
@start_have_box:
        lda PARAM_RESULT
        sta start_start_box


        ; Check if start box found; snap actor position if not
        lda #0
        sta start_was_snapped
        lda start_start_box
        cmp #NO_BOX
        bne @start_found
        ; Snap actor position to nearest walkbox
        lda saved_actor_x_lo
        sta PARAM_X_LO
        lda saved_actor_x_hi
        sta PARAM_X_HI
        lda saved_actor_y_lo
        sta PARAM_Y_LO
        lda saved_actor_y_hi
        sta PARAM_Y_HI
        jsr _walk_snap_impl
        ; Cache snapped position as the first waypoint. Do NOT overwrite
        ; saved_actor_*: calc_movement_factor at @activate needs the real
        ; (pre-snap) actor position as its "from" point — otherwise
        ; diff = 0 and the stepper stalls (see fix for room 38 intro).
        lda PARAM_X_LO
        sta snap_wp_x_lo
        lda PARAM_X_HI
        sta snap_wp_x_hi
        lda PARAM_Y_LO
        sta snap_wp_y_lo
        lda PARAM_Y_HI
        sta snap_wp_y_hi
        lda #1
        sta start_was_snapped
        ; Re-find box at snapped position (still in PARAM_X/Y from snap_impl)
        jsr _walk_find_box_impl
        lda PARAM_RESULT
        sta start_start_box
        cmp #NO_BOX
        bne @start_found
        jmp @direct_walk        ; Still no box — give up
@start_found:
        ; No pre-BFS end-box snap. If find_box returned NO_BOX because the
        ; target sits outside every walkbox (e.g. the "house" hotspot past
        ; Melee's locked boxes 34-42), leave start_end_box = NO_BOX so the
        ; BFS call below fails cleanly and the fallback routes via
        ; walk_snap_to_reachable's frontier-biased search — routing ego to
        ; the last unlocked box adjacent to the blocked region (box 33)
        ; instead of the nearest Manhattan unlocked corner (box 26 NW),
        ; which would skip the bridge entirely.
@end_found:

        lda start_start_box
        sta WS_CURRENT_BOX

        ; Same box? Walk directly to target
        cmp start_end_box
        bne @different_boxes

        ; Direct walk within same box
        lda #1
        sta WS_PATH_LEN
        lda start_start_box
        sta WS_PATH
        lda #0
        sta WS_PATH_INDEX
        jmp @set_waypoint_final

@different_boxes:
        ; Find path between boxes
        jsr find_walk_path
        beq @bfs_failed
        jmp @path_ok
@bfs_failed:

        ; BFS failed: end box is unreachable from start. Three sub-cases:
        ;  (B1) orig_end_box is a real box (locked; find_box found it) —
        ;       target is behind a lock we can't cross (e.g. lights in
        ;       room-85 box 35). Snap to a reachable frontier corner.
        ;  (B2) orig_end_box == NO_BOX BUT the target sits within ±2 of
        ;       a locked box's AABB — find_box missed it because the
        ;       click lands just past the box's edge (e.g. room-85 "house"
        ;       at (137,107) vs box 42 LR at (136,107)). Same treatment
        ;       as B1 — snap.
        ;  (A)  orig_end_box == NO_BOX AND no locked box is anywhere near
        ;       the target (e.g. room-33 Scumm-Bar door sitting in the gap
        ;       between two open boxes, or the room-85 island click above
        ;       the walkpath). No lock involved — fall back to the
        ;       original @direct_walk so ego walks straight to the target
        ;       coord. Snapping would pick the closest box corner, which
        ;       for the door is box 10's LL 33 px PAST the door.
        ;  BFS_VISITED[] is populated from the failed run either way and
        ;  identifies every reachable box for snap's frontier check.
        ; Reload PARAM_X/Y from WS_FINAL — find_box/BFS clobbered them.
        lda WS_FINAL_X_LO
        sta PARAM_X_LO
        lda WS_FINAL_X_HI
        sta PARAM_X_HI
        lda WS_FINAL_Y_LO
        sta PARAM_Y_LO
        lda WS_FINAL_Y_HI
        sta PARAM_Y_HI
        ; (B1) find_box pinned the target in a box; BFS then failed, so it's
        ; a locked box — snap to a reachable frontier.
        lda orig_end_box
        cmp #NO_BOX
        bne @snap_target
.if GAME_WALK_SNAP
        ; Rooms in game.json walk_snap_rooms do as SCUMM does (Actor::
        ; adjustXYToBeInBox): the target becomes the nearest point ON a box,
        ; reached by the path.  Where the boxes are lines (Loom's cliff path)
        ; the straight walk below flies over the scenery.
        ldy #0
@ws_scan:
        lda walk_snap_rooms,y
        beq @ws_unlisted            ; 0 terminator
        iny
        cmp ACTOR_ROOM_TABLE
        bne @ws_scan
        jsr _walk_snap_impl
        lda PARAM_RESULT
        jsr set_walk_dest
        jsr find_walk_path
        bne :+
        jmp @give_up_walk
:       jmp @path_ok
@ws_unlisted:
.endif
        ; find_box missed. Ask target_near_locked_box for the box
        ; neighbourhood: bit 1 = near a locked box, bit 0 = near an unlocked
        ; box.  Locked-near (B2, room-85 house just past box 42's edge)
        ; wants snap.  Unlocked-near (C, room-33 Scumm-Bar door in the gap
        ; between boxes 9 and 10) wants @direct_walk so ego doesn't
        ; overshoot.  Zero (A, room-85 village below the walkpath, or
        ; island above it) wants snap so ego stops at the nearest corner
        ; instead of flying across non-walkable space.
        ; Exactly 4 (D, Loom room 10's lower ledge, box 5): the only box
        ; near the target is open but unreachable -- the climb-out chain
        ; 5->6->7->8 is one-way, and box 5 is wound inside-out, so find_box
        ; can never place the click in it.  ScummVM's adjustXYToBeInBox puts
        ; the destination in box 5, getNextBox finds no path, and the v3
        ; walker ends the walk where it stands (Actor_v3::walkActor,
        ; MF_LAST_LEG).  A direct walk here carried Bobbin onto the ledge, and
        ; his next walk out of it crossed box 7 and fired LS_200's climb-out,
        ; which "restored" the distaff from a save never made.
        jsr target_near_locked_box
        cmp #4                      ; 4 == only an unreachable open box near
        bne :+
        jmp @give_up_walk
:       and #3                      ; any other unreachable-open bit changes nothing
        cmp #1                      ; 1 == unlocked-near, no lock nearby
        bne @snap_target            ; 0 (nothing near), 2 (lock near), 3 (both) → snap
        ; Exactly 1: straight to the target, as for the Scumm-Bar door above.
        jmp @direct_walk
@snap_target:
        jsr walk_snap_to_reachable
        lda PARAM_RESULT
        cmp #NO_BOX
        bne @snap_ok
        jmp @give_up_walk
@snap_ok:
        jsr set_walk_dest
        ; Walk is truncated: ego will stop short of the original target.
        ; Game.c suppresses verb dispatch on truncated walks.
        lda #1
        sta _walk_truncated
        ; Check whether ego's stopping box (start_end_box) is adjacent to
        ; the ORIGINAL locked end box. If so, ego has gotten as close as
        ; the room geometry allows — treat this as "arrived near" so the caller
        ; can still fire the verb dispatch (e.g. obj 869's LDROOM room=57
        ; when clicking the bridge whose walk_xy is in locked box 33 and
        ; ego stops at the adjacent unlocked box 26). If the original
        ; locked box has no reachable neighbour at all (e.g. "lights" in
        ; box 35 whose only neighbours 34/36 are also locked), ego stops
        ; far away and this flag stays 0.
        ldx orig_end_box
        cpx #MAX_WALKBOXES
        bcs @adj_done           ; orig was NO_BOX (target outside rooms)
        lda WALKDATA_PTR_LO
        ora WALKDATA_PTR_HI
        beq @adj_done
        jsr walkbox_ptr         ; orig_end_box's walkbox
        ; Check the adjacency entries; if any equals start_end_box, mark.
        ldy #BOX_ADJ0
@adj_check:
        lda (ZP_PTR2_LO),y
        cmp start_end_box
        beq @adj_hit
        iny
        cpy #BOX_ADJ0+BOX_NUM_ADJ
        bcc @adj_check          ; more adj slots to check
        jmp @adj_done           ; out of slots, no adjacency match
@adj_hit:
        lda #1
        sta _walk_arrived_adj
@adj_done:
        ; Re-run BFS to the now-guaranteed-reachable end box.
        jsr find_walk_path
        bne @path_ok
@give_up_walk:
        ; Nothing reachable or safety net — do not walk.
        lda #1
        sta _walk_truncated
        ; A walk already under way must not head for the REFUSED target.
        ; WS_FINAL already holds it (stored at @dest_done), so with PATH_LEN
        ; zeroed the stepper's end-of-path test took @walk_to_final the moment
        ; the current waypoint was reached: a straight line to the target this
        ; very code had refused.  Loom room 10: a double-click on
        ; the log from the rocks -- the first click's walk (snapped to the
        ; dock) was running, the second had no route to the water, and Bobbin
        ; walked straight into it, past LS_200's box-3 slide, so LS_203 never
        ; made the log (obj 295) touchable and it could not be boarded.
        ; ScummVM: startWalkActor keeps MF_IN_LEG, Actor_v3::walkActor finds
        ; getNextBox < 0 and sets MF_LAST_LEG -- the current leg is finished,
        ; then the actor stops.  Same here: the leg's waypoint becomes the
        ; final target, on a one-box path in the box the actor is in.
        lda WS_ACTIVE
        beq @gu_idle
        lda WS_WAYPOINT_X_LO
        sta WS_FINAL_X_LO
        lda WS_WAYPOINT_X_HI
        sta WS_FINAL_X_HI
        lda WS_WAYPOINT_Y_LO
        sta WS_FINAL_Y_LO
        lda WS_WAYPOINT_Y_HI
        sta WS_FINAL_Y_HI
        lda WS_CURRENT_BOX
        sta WS_PATH
        lda #1
        sta WS_PATH_LEN
        lda #0
        sta WS_PATH_INDEX
        rts
@gu_idle:
        ; Idle walker: nothing to do; PATH_LEN=0 so update sees nothing.
        lda #0
        sta WS_PATH_LEN
        sta WS_PATH_INDEX
        rts

@path_ok:
        lda #0
        sta WS_PATH_INDEX

        ; Set first waypoint
        lda WS_PATH_LEN
        cmp #2
        bcc @set_waypoint_final

        ; If start was snapped, walk to snap point first (nearest path point).
        ; WS_WAYPOINT comes from the cached snap position, not saved_actor_*,
        ; which now stays as the real actor position so calc_movement_factor
        ; sees a non-zero diff at @activate.
        lda start_was_snapped
        beq @use_crossing
        lda snap_wp_x_lo
        sta WS_WAYPOINT_X_LO
        lda snap_wp_x_hi
        sta WS_WAYPOINT_X_HI
        lda snap_wp_y_lo
        sta WS_WAYPOINT_Y_LO
        lda snap_wp_y_hi
        sta WS_WAYPOINT_Y_HI
        jmp @activate

@use_crossing:
        ; Normal: crossing point between first two boxes
        ; Set reference = actor position (half-scale X, full-scale Y)
        lda saved_actor_x_hi
        lsr a                   ; x bit 8 -> carry
        lda saved_actor_x_lo
        ror a
        sta crossing_cx
        lda saved_actor_y_lo
        sta crossing_cy
        lda WS_PATH
        sta crossing_box_a
        lda WS_PATH+1
        sta crossing_box_b
        jsr get_crossing_point
        ; Convert crossing point: X from half-scale to full-scale (* 2), Y already full-scale
        lda crossing_cx
        asl a                   ; multiply X by 2
        sta WS_WAYPOINT_X_LO
        lda #0
        rol a                   ; capture carry from asl
        sta WS_WAYPOINT_X_HI
        lda crossing_cy         ; Y already full-scale, no multiply
        sta WS_WAYPOINT_Y_LO
        lda #0
        sta WS_WAYPOINT_Y_HI
        jmp @activate

@set_waypoint_final:
        jsr waypoint_final
        jmp @activate

@direct_walk:
        ; Fallback: can't find boxes or path, do direct walk to target
        ; No box is known for this walk: say so, rather than leave the last
        ; walk's box in WS_CURRENT_BOX and its first box in WS_PATH[0] (which
        ; arrival copies into WS_CURRENT_BOX).  walk_find_ego_box_impl trusts
        ; the walker's box for a standing ego (EGO_BOX_STAMP), so a stale one
        ; there answered getActorWalkBox wrongly: room 18's jungle exit
        ; (`getActorWalkBox(ego) <= 4`) never fired.  NO_BOX makes it look.
        lda #NO_BOX
        sta WS_CURRENT_BOX
        sta WS_PATH
        jsr waypoint_final
        lda #1
        sta WS_PATH_LEN
        lda #0
        sta WS_PATH_INDEX
        ; Fall through to @activate

@activate:
        ; Ensure PARAM_X/Y = actor position so calc_movement_factor can diff
        ; against WS_WAYPOINT. walk_start's earlier stages may have clobbered
        ; PARAM_X/Y while locating boxes; saved_actor_* is the source of truth.
        lda saved_actor_x_lo
        sta PARAM_X_LO
        lda saved_actor_x_hi
        sta PARAM_X_HI
        lda saved_actor_y_lo
        sta PARAM_Y_LO
        lda saved_actor_y_hi
        sta PARAM_Y_HI
        jsr calc_movement_factor
        lda #1
        sta WS_ACTIVE
        rts

; set_walk_dest - the walk ends at PARAM_X/Y, in box A.
set_walk_dest:
        sta start_end_box
        lda PARAM_X_LO
        sta WS_FINAL_X_LO
        lda PARAM_X_HI
        sta WS_FINAL_X_HI
        lda PARAM_Y_LO
        sta WS_FINAL_Y_LO
        lda PARAM_Y_HI
        sta WS_FINAL_Y_HI
        rts

; waypoint_final - the next waypoint is the walk's end.
waypoint_final:
        lda WS_FINAL_X_LO
        sta WS_WAYPOINT_X_LO
        lda WS_FINAL_X_HI
        sta WS_WAYPOINT_X_HI
        lda WS_FINAL_Y_LO
        sta WS_WAYPOINT_Y_LO
        lda WS_FINAL_Y_HI
        sta WS_WAYPOINT_Y_HI
        rts

; find_walk_path - path from start_start_box to start_end_box.
; A = its length, Z set = none.
find_walk_path:
        lda start_start_box
        sta PARAM_A
        lda start_end_box
        sta PARAM_B
        jsr _walk_find_path_impl
        lda PARAM_RESULT
        rts

; ============================================================================
; get_crossing_point - Clamp (crossing_cx,cy) into the edge between two boxes:
; their bounding-rectangle overlap, or the shared-edge table entry for the pair
; ============================================================================
get_crossing_point:
        lda WALKDATA_PTR_LO
        sta ZP_PTR1_LO
        lda WALKDATA_PTR_HI
        sta ZP_PTR1_HI

        ldy #WD_BOXES_LO
        lda (ZP_PTR1_LO),y
        sta crossing_boxes_lo
        iny
        lda (ZP_PTR1_LO),y
        sta crossing_boxes_hi

        ; Box A bounds
        ldx crossing_box_a
        jsr walkbox_ptr
        jsr get_quad_bounds
        lda tmp_min_x
        sta cross_a_min_x
        lda tmp_max_x
        sta cross_a_max_x
        lda tmp_min_y
        sta cross_a_min_y
        lda tmp_max_y
        sta cross_a_max_y

        ; Box B bounds
        ldx crossing_box_b
        jsr walkbox_ptr
        jsr get_quad_bounds

        ; Overlap
        lda cross_a_min_x
        cmp tmp_min_x
        bcs @x1_is_a
        lda tmp_min_x
@x1_is_a:
        sta cross_overlap_x1

        lda cross_a_max_x
        cmp tmp_max_x
        bcc @x2_is_a
        lda tmp_max_x
@x2_is_a:
        sta cross_overlap_x2

        lda cross_a_min_y
        cmp tmp_min_y
        bcs @y1_is_a
        lda tmp_min_y
@y1_is_a:
        sta cross_overlap_y1

        lda cross_a_max_y
        cmp tmp_max_y
        bcc @y2_is_a
        lda tmp_max_y
@y2_is_a:
        sta cross_overlap_y2

        ; Shared-edge table (build_room.py serialize_shared_edges), right
        ; behind the boxes: count, then (box_a, box_b, x1, x2, y1, y2).  For
        ; a pair listed there the overlap above is NOT the edge the boxes
        ; share -- a line box (the store's staircase) or a trapezoid wider
        ; than its edge -- and the entry replaces it with the edge ScummVM's
        ; findPathTowards aims at.  Table base = boxes + count * 17.
        ldy #WD_BOX_COUNT
        lda (ZP_PTR1_LO),y
        sta ZP_PTR2_LO          ; n
        lda #0
        sta ZP_PTR2_HI
        lda ZP_PTR2_LO
        asl a
        rol ZP_PTR2_HI
        asl a
        rol ZP_PTR2_HI
        asl a
        rol ZP_PTR2_HI
        asl a
        rol ZP_PTR2_HI          ; n * 16
        clc
        adc ZP_PTR2_LO          ; + n
        bcc :+
        inc ZP_PTR2_HI
:       clc
        adc crossing_boxes_lo
        sta ZP_PTR2_LO
        lda ZP_PTR2_HI
        adc crossing_boxes_hi
        sta ZP_PTR2_HI
        ldy #0
        lda (ZP_PTR2_LO),y
        beq @edge_done
        tax                     ; entries left
        iny                     ; Y = first entry
@edge_scan:
        lda (ZP_PTR2_LO),y
        cmp crossing_box_a
        bne @edge_next
        iny
        lda (ZP_PTR2_LO),y
        dey
        cmp crossing_box_b
        bne @edge_next
        iny
        iny                     ; Y = x1
        ldx #0
@edge_copy:
        lda (ZP_PTR2_LO),y
        sta cross_overlap_x1,x  ; x1, x2, y1, y2 are consecutive
        iny
        inx
        cpx #4
        bne @edge_copy
        jmp @edge_done
@edge_next:
        tya
        clc
        adc #6
        tay
        dex
        bne @edge_scan
@edge_done:

        ; Clamp reference position (crossing_cx/cy) to overlap range
        ; Caller sets crossing_cx/cy to actor position before calling
        lda crossing_cx
        cmp cross_overlap_x1
        bcs :+
        lda cross_overlap_x1    ; clamp to min
:       cmp cross_overlap_x2
        bcc :+
        beq :+
        lda cross_overlap_x2    ; clamp to max
:       sta crossing_cx

        lda crossing_cy
        cmp cross_overlap_y1
        bcs :+
        lda cross_overlap_y1
:       cmp cross_overlap_y2
        bcc :+
        beq :+
        lda cross_overlap_y2
:       sta crossing_cy
        rts

; ============================================================================
; walk_update_impl - Move actor toward waypoint, advance path as needed
; Input: PARAM_X/Y = actor position (16-bit)
; Output: PARAM_X/Y = updated position, PARAM_RESULT = 1 if still walking, 0 if done
; ============================================================================
_walk_update_impl:
        ; Phase 1 of NPC walkbox-aware pathfinding: swap to PARAM_SLOT
        ; before reading WS_ACTIVE. For slot 0 (ego) this is a no-op.
        jsr walk_swap_to

        ; Check if walking is active
        lda WS_ACTIVE
        sta EGO_BOX_STAMP+6                ; did the walker step? (stamp gate)
        bne @active
        lda #0
        sta PARAM_RESULT
        rts

@active:
        ; Phase 2: fractional-slope step.
        ; Conceptually maintain 32-bit fixed-point (pos << 16) | frac; add
        ; ws_dxf / ws_dyf each frame. Slope is exact because at leg start
        ; calc_movement_factor set dxf:dyf == diffX:diffY.

        ; --- Advance X: {xfrac, PARAM_X} += ws_dxf (i32 add) ---
        clc
        lda ws_xfrac
        adc ws_dxf
        sta ws_xfrac
        lda ws_xfrac+1
        adc ws_dxf+1
        sta ws_xfrac+1
        lda PARAM_X_LO
        adc ws_dxf+2
        sta PARAM_X_LO
        lda PARAM_X_HI
        adc ws_dxf+3
        sta PARAM_X_HI

        ; --- Advance Y: {yfrac, PARAM_Y} += ws_dyf ---
        clc
        lda ws_yfrac
        adc ws_dyf
        sta ws_yfrac
        lda ws_yfrac+1
        adc ws_dyf+1
        sta ws_yfrac+1
        lda PARAM_Y_LO
        adc ws_dyf+2
        sta PARAM_Y_LO
        lda PARAM_Y_HI
        adc ws_dyf+3
        sta PARAM_Y_HI

        ; --- Overshoot snap X (SIGNED comparisons) ---
        ; dxf >= 0: snap if pos_x >= waypoint_x. dxf < 0: snap if pos_x <= waypoint_x.
        ; These MUST be signed: when ego walks toward a left-edge waypoint
        ; (waypoint_x == 0, as every forest exit has after walk_x clamps to 0),
        ; a step can overshoot 0 to -1 (0xFFFF). An unsigned compare reads that
        ; as +65535, so "pos_x <= waypoint_x" never becomes true and ego walks
        ; off-screen forever (the sprite's 9-bit X then wraps mod 512 and
        ; reappears on the right — the "teleported to the right edge" symptom).
        ; Signed-less-than after the 16-bit sbc is (N xor V); correct N via
        ; `bvc/eor #$80` then test bit 7.
        lda ws_dxf+3
        bmi @ovx_neg
        lda PARAM_X_LO
        cmp WS_WAYPOINT_X_LO
        lda PARAM_X_HI
        sbc WS_WAYPOINT_X_HI
        bvc @ovx_rp
        eor #$80
@ovx_rp:
        bmi @x_done             ; signed pos_x < waypoint_x → not reached yet
        jmp @ovx_snap
@ovx_neg:
        lda WS_WAYPOINT_X_LO
        cmp PARAM_X_LO
        lda WS_WAYPOINT_X_HI
        sbc PARAM_X_HI
        bvc @ovx_np
        eor #$80
@ovx_np:
        bmi @x_done             ; signed waypoint_x < pos_x → not yet passed
@ovx_snap:
        lda WS_WAYPOINT_X_LO
        sta PARAM_X_LO
        lda WS_WAYPOINT_X_HI
        sta PARAM_X_HI
        lda #0
        sta ws_xfrac
        sta ws_xfrac+1
@x_done:

        ; --- Overshoot snap Y (SIGNED comparisons; see X block above) ---
        lda ws_dyf+3
        bmi @ovy_neg
        lda PARAM_Y_LO
        cmp WS_WAYPOINT_Y_LO
        lda PARAM_Y_HI
        sbc WS_WAYPOINT_Y_HI
        bvc @ovy_rp
        eor #$80
@ovy_rp:
        bmi @y_done             ; signed pos_y < waypoint_y → not reached yet
        jmp @ovy_snap
@ovy_neg:
        lda WS_WAYPOINT_Y_LO
        cmp PARAM_Y_LO
        lda WS_WAYPOINT_Y_HI
        sbc PARAM_Y_HI
        bvc @ovy_np
        eor #$80
@ovy_np:
        bmi @y_done             ; signed waypoint_y < pos_y → not yet passed
@ovy_snap:
        lda WS_WAYPOINT_Y_LO
        sta PARAM_Y_LO
        lda WS_WAYPOINT_Y_HI
        sta PARAM_Y_HI
        lda #0
        sta ws_yfrac
        sta ws_yfrac+1
@y_done:

        ; Check if arrived at waypoint (exact match on both axes)
        lda PARAM_X_LO
        cmp WS_WAYPOINT_X_LO
        beq :+
        jmp @still_walking
:       lda PARAM_X_HI
        cmp WS_WAYPOINT_X_HI
        beq :+
        jmp @still_walking
:       lda PARAM_Y_LO
        cmp WS_WAYPOINT_Y_LO
        beq :+
        jmp @still_walking
:       lda PARAM_Y_HI
        cmp WS_WAYPOINT_Y_HI
        beq :+
        jmp @still_walking
:

        ; Arrived at waypoint - advance to next path segment
        inc WS_PATH_INDEX
        ; Update WS_CURRENT_BOX to the box we just entered (path[index-1]).
        ; Never past the path's end: after the last crossing the walk takes a
        ; final leg to the exact target (@walk_to_final), and arriving there
        ; runs this block once more.  Unclamped, that read WS_PATH[len] -- a
        ; byte left by an EARLIER walk -- so the ego ended every such walk
        ; "in" a stale box.  Harmless while every reader re-checked the box
        ; by containment; EGO_BOX_STAMP trusts it, and room 18's jungle exit
        ; (`getActorWalkBox(ego) <= 4`) read box 7 at the end of path
        ; [4,3,2,1,0] (cart 2 replay, event 228).
        ldx WS_PATH_LEN
        beq :+                          ; (no path: leave it as it was)
        cpx WS_PATH_INDEX
        bcs :+                          ; index <= len: in range
        stx WS_PATH_INDEX               ; clamp: the last box of the path
:       ldx WS_PATH_INDEX
        dex
        lda WS_PATH,x
        sta WS_CURRENT_BOX
        lda WS_PATH_INDEX
        cmp WS_PATH_LEN
        bcc @set_next_waypoint

        ; At end of path - check if at final destination
        lda PARAM_X_LO
        cmp WS_FINAL_X_LO
        bne @walk_to_final
        lda PARAM_X_HI
        cmp WS_FINAL_X_HI
        bne @walk_to_final
        lda PARAM_Y_LO
        cmp WS_FINAL_Y_LO
        bne @walk_to_final
        lda PARAM_Y_HI
        cmp WS_FINAL_Y_HI
        bne @walk_to_final

        ; Arrived at final destination
        lda #0
        sta WS_ACTIVE
        sta PARAM_RESULT
        rts

@walk_to_final:
        ; Set waypoint to final destination
        jsr waypoint_final
        jsr calc_movement_factor
        jmp @still_walking

@set_next_waypoint:
        ; Set reference = actor position (half-scale X, full-scale Y)
        lda PARAM_X_HI
        lsr a                   ; x bit 8 -> carry
        lda PARAM_X_LO
        ror a
        sta crossing_cx
        lda PARAM_Y_LO
        sta crossing_cy
        ; Get crossing point to next box in path
        ldx WS_PATH_INDEX
        dex                      ; Current box = path[index-1]
        lda WS_PATH,x
        sta crossing_box_a
        inx                      ; Next box = path[index]
        lda WS_PATH,x
        sta crossing_box_b
        jsr get_crossing_point
        ; Convert crossing point: X from half-scale to full-scale (* 2), Y already full-scale
        lda crossing_cx
        asl a                   ; multiply X by 2
        sta WS_WAYPOINT_X_LO
        lda #0
        rol a                   ; capture carry from asl
        sta WS_WAYPOINT_X_HI
        lda crossing_cy         ; Y already full-scale, no multiply
        sta WS_WAYPOINT_Y_LO
        lda #0
        sta WS_WAYPOINT_Y_HI

        ; Check if this is the last segment - go to final instead
        lda WS_PATH_INDEX
        clc
        adc #1
        cmp WS_PATH_LEN
        bcc @snw_factor
        ; ...unless the two boxes meet at a single point.  ScummVM only walks
        ; straight at the destination once the actor is IN its box; until
        ; then findPathTowards aims at the shared edge.  For boxes sharing a
        ; real edge the straight leg crosses it anyway, so the shortcut is
        ; harmless — but where the overlap is one point (the 1-pixel line
        ; boxes of the map screens) the straight leg leaves the path, and
        ; on the Melee map it cut past the bridge's getDist trigger.
        lda cross_overlap_x1
        cmp cross_overlap_x2
        bne @snw_final
        lda cross_overlap_y1
        cmp cross_overlap_y2
        beq @snw_factor         ; point junction: walk through it
@snw_final:
        ; Last segment - use final destination as waypoint
        jsr waypoint_final
@snw_factor:
        jsr calc_movement_factor

@still_walking:
        ; The last leg runs straight to the target, so no waypoint marks the
        ; crossing into the target's box: take that box as the walker's as
        ; soon as it contains him, as ScummVM's actorWalkStep does.  Left on
        ; the box before it, a click during the leg routed from THERE, and he
        ; walked back to the edge he had already crossed before going on.
        ldx WS_PATH_INDEX
        inx
        cpx WS_PATH_LEN
        bne @sw_done            ; not the last leg
        lda WS_PATH-1,x         ; path[index]: the target's box
        cmp WS_CURRENT_BOX
        beq @sw_done            ; already in it (or no box at all)
        tax
        jsr walkbox_ptr
        jsr point_in_box        ; preserves X
        beq @sw_done
        stx WS_CURRENT_BOX
@sw_done:
        lda #1
        sta PARAM_RESULT
        rts

; actor_find_npc_obj_impl removed — actor→obj mapping now in bundle

; ============================================================================
; SCUMM-faithful walkbox containment
;
; Scratch at $0340, shared with that buffer's other transient users: nothing
; here survives the call.
; ============================================================================

pb_corners      = $0340     ; 12 bytes: 4 corners × (x_lo, x_hi, y_full)
                            ; offsets: UL=0, UR=3, LR=6, LL=9
pb_px           = $034C     ; point X, full-scale i16
pb_py           = $034E     ; point Y, full-scale u8 (high implicit 0)
; $034F reserved
mul_a           = $0350     ; signed mul input A (i16)
mul_b           = $0352     ; signed mul input B (i16)
mul_res         = $0354     ; signed mul output (i32)
cs_p1           = $0358     ; saved product / scratch accumulator (i32)
cs_a_idx        = $035C     ; edge-start corner offset into pb_corners
cs_b_idx        = $035D     ; edge-end corner offset
mul_sign        = $035E     ; negation flag for signed_mul
; $035F reserved
deg_len2        = $0360     ; degenerate line length² (i32)
deg_dx          = $0364     ; degenerate dx = lr.x - ul.x (i16)
deg_dy          = $0366     ; degenerate dy = lr.y - ul.y (i16)
pib_saved_x     = $0368     ; saves caller X across point_in_box

PB_UL           = 0
PB_UR           = 3
PB_LR           = 6
PB_LL           = 9

; ============================================================================
; unsigned_mul_16x16_32 — mul_a (u16) * mul_b (u16) → mul_res (u32)
; Shift-and-add; 16 iterations. Clobbers A, X, mul_b (consumed).
; ============================================================================
unsigned_mul_16x16_32:
        lda #0
        sta mul_res
        sta mul_res+1
        sta mul_res+2
        sta mul_res+3
        ldx #16
@umul_loop:
        lsr mul_b+1
        ror mul_b
        bcc @umul_no_add
        clc
        lda mul_res+2
        adc mul_a
        sta mul_res+2
        lda mul_res+3
        adc mul_a+1
        sta mul_res+3
@umul_no_add:
        ror mul_res+3
        ror mul_res+2
        ror mul_res+1
        ror mul_res
        dex
        bne @umul_loop
        rts

; ============================================================================
; signed_mul_16x16_32 — signed wrapper around unsigned_mul_16x16_32.
; Clobbers A, X, mul_a, mul_b, mul_sign.
; ============================================================================
signed_mul_16x16_32:
        lda #0
        sta mul_sign
        lda mul_a+1
        bpl @smul_a_pos
        sec
        lda #0
        sbc mul_a
        sta mul_a
        lda #0
        sbc mul_a+1
        sta mul_a+1
        lda mul_sign
        eor #1
        sta mul_sign
@smul_a_pos:
        lda mul_b+1
        bpl @smul_b_pos
        sec
        lda #0
        sbc mul_b
        sta mul_b
        lda #0
        sbc mul_b+1
        sta mul_b+1
        lda mul_sign
        eor #1
        sta mul_sign
@smul_b_pos:
        jsr unsigned_mul_16x16_32
        lda mul_sign
        beq @smul_done
        sec
        lda #0
        sbc mul_res
        sta mul_res
        lda #0
        sbc mul_res+1
        sta mul_res+1
        lda #0
        sbc mul_res+2
        sta mul_res+2
        lda #0
        sbc mul_res+3
        sta mul_res+3
@smul_done:
        rts

; ============================================================================
; compare_slope — ScummVM compareSlope(a, b, p).
; Inputs: cs_a_idx / cs_b_idx (offsets into pb_corners), pb_px, pb_py.
; Output: A=1 if (b.y-a.y)*(p.x-a.x) <= (p.y-a.y)*(b.x-a.x), else A=0.
; Clobbers: A, X, Y, mul_a/b/res/sign, cs_p1.
; ============================================================================
compare_slope:
        ; mul_a = b.y - a.y (i16, sign-extended)
        ldx cs_a_idx
        ldy cs_b_idx
        lda pb_corners+2,y
        sec
        sbc pb_corners+2,x
        sta mul_a
        lda #0
        bcs @cs_ya_pos
        lda #$FF
@cs_ya_pos:
        sta mul_a+1

        ; mul_b = p.x - a.x (i16)
        lda pb_px
        sec
        sbc pb_corners+0,x
        sta mul_b
        lda pb_px+1
        sbc pb_corners+1,x
        sta mul_b+1

        jsr signed_mul_16x16_32

        ; cs_p1 = product1
        lda mul_res
        sta cs_p1
        lda mul_res+1
        sta cs_p1+1
        lda mul_res+2
        sta cs_p1+2
        lda mul_res+3
        sta cs_p1+3

        ; mul_a = p.y - a.y (i16, sign-extended)
        ldx cs_a_idx
        lda pb_py
        sec
        sbc pb_corners+2,x
        sta mul_a
        lda #0
        bcs @cs_yb_pos
        lda #$FF
@cs_yb_pos:
        sta mul_a+1

        ; mul_b = b.x - a.x (i16)
        ldy cs_b_idx
        lda pb_corners+0,y
        sec
        sbc pb_corners+0,x
        sta mul_b
        lda pb_corners+1,y
        sbc pb_corners+1,x
        sta mul_b+1

        jsr signed_mul_16x16_32

        ; cs_p1 = cs_p1 - mul_res (i32)
        sec
        lda cs_p1
        sbc mul_res
        sta cs_p1
        lda cs_p1+1
        sbc mul_res+1
        sta cs_p1+1
        lda cs_p1+2
        sbc mul_res+2
        sta cs_p1+2
        lda cs_p1+3
        sbc mul_res+3
        sta cs_p1+3

        ; Return 1 if cs_p1 <= 0, else 0.
        lda cs_p1+3
        bmi @cs_inside
        ora cs_p1
        ora cs_p1+1
        ora cs_p1+2
        beq @cs_inside
        lda #0
        rts
@cs_inside:
        lda #1
        rts

; ============================================================================
; degen_line_contains — distance-to-segment test for degenerate walkboxes.
; Treats line from pb_corners[UL] to pb_corners[LR]; returns A=1 if
; squared distance from P to segment is <= 4, else A=0.
; Clobbers: A, X, Y, all mul/cs scratch, deg_*.
; ============================================================================
degen_line_contains:
        ; deg_dx = lr.x - ul.x (i16)
        lda pb_corners+PB_LR
        sec
        sbc pb_corners+PB_UL
        sta deg_dx
        lda pb_corners+PB_LR+1
        sbc pb_corners+PB_UL+1
        sta deg_dx+1

        ; deg_dy = lr.y - ul.y (i16, sign-extended)
        lda pb_corners+PB_LR+2
        sec
        sbc pb_corners+PB_UL+2
        sta deg_dy
        lda #0
        bcs @dg_dy_pos
        lda #$FF
@dg_dy_pos:
        sta deg_dy+1

        ; deg_len2 = dx*dx + dy*dy
        lda deg_dx
        sta mul_a
        lda deg_dx+1
        sta mul_a+1
        lda deg_dx
        sta mul_b
        lda deg_dx+1
        sta mul_b+1
        jsr signed_mul_16x16_32
        lda mul_res
        sta deg_len2
        lda mul_res+1
        sta deg_len2+1
        lda mul_res+2
        sta deg_len2+2
        lda mul_res+3
        sta deg_len2+3

        lda deg_dy
        sta mul_a
        lda deg_dy+1
        sta mul_a+1
        lda deg_dy
        sta mul_b
        lda deg_dy+1
        sta mul_b+1
        jsr signed_mul_16x16_32
        clc
        lda deg_len2
        adc mul_res
        sta deg_len2
        lda deg_len2+1
        adc mul_res+1
        sta deg_len2+1
        lda deg_len2+2
        adc mul_res+2
        sta deg_len2+2
        lda deg_len2+3
        adc mul_res+3
        sta deg_len2+3

        ; len2 == 0 → line is a single point; use dist-to-ul
        lda deg_len2
        ora deg_len2+1
        ora deg_len2+2
        ora deg_len2+3
        bne @dg_len2_nonzero
        jmp @dg_near_ul
@dg_len2_nonzero:

        ; proj_num = px*dx + py*dy → cs_p1
        lda pb_px
        sec
        sbc pb_corners+PB_UL
        sta mul_a
        lda pb_px+1
        sbc pb_corners+PB_UL+1
        sta mul_a+1
        lda deg_dx
        sta mul_b
        lda deg_dx+1
        sta mul_b+1
        jsr signed_mul_16x16_32
        lda mul_res
        sta cs_p1
        lda mul_res+1
        sta cs_p1+1
        lda mul_res+2
        sta cs_p1+2
        lda mul_res+3
        sta cs_p1+3

        lda pb_py
        sec
        sbc pb_corners+PB_UL+2
        sta mul_a
        lda #0
        bcs @dg_pynum_pos
        lda #$FF
@dg_pynum_pos:
        sta mul_a+1
        lda deg_dy
        sta mul_b
        lda deg_dy+1
        sta mul_b+1
        jsr signed_mul_16x16_32
        clc
        lda cs_p1
        adc mul_res
        sta cs_p1
        lda cs_p1+1
        adc mul_res+1
        sta cs_p1+1
        lda cs_p1+2
        adc mul_res+2
        sta cs_p1+2
        lda cs_p1+3
        adc mul_res+3
        sta cs_p1+3

        ; proj_num < 0 → nearest is ul
        lda cs_p1+3
        bmi @dg_near_ul

        ; proj_num > len2 → nearest is lr (unsigned compare; both non-negative)
        lda cs_p1
        cmp deg_len2
        lda cs_p1+1
        sbc deg_len2+1
        lda cs_p1+2
        sbc deg_len2+2
        lda cs_p1+3
        sbc deg_len2+3
        bcs @dg_after_ul_nearlr  ; cs_p1 >= len2 → near lr
        jmp @dg_perp
@dg_after_ul_nearlr:
        jmp @dg_near_lr

@dg_near_ul:
        ; sqrDist = px² + py² ≤ 4?
        lda pb_px
        sec
        sbc pb_corners+PB_UL
        sta mul_a
        lda pb_px+1
        sbc pb_corners+PB_UL+1
        sta mul_a+1
        lda mul_a
        sta mul_b
        lda mul_a+1
        sta mul_b+1
        jsr signed_mul_16x16_32
        lda mul_res
        sta cs_p1
        lda mul_res+1
        sta cs_p1+1
        lda mul_res+2
        sta cs_p1+2
        lda mul_res+3
        sta cs_p1+3

        lda pb_py
        sec
        sbc pb_corners+PB_UL+2
        sta mul_a
        lda #0
        bcs @dg_py_ul_pos
        lda #$FF
@dg_py_ul_pos:
        sta mul_a+1
        lda mul_a
        sta mul_b
        lda mul_a+1
        sta mul_b+1
        jsr signed_mul_16x16_32
        clc
        lda cs_p1
        adc mul_res
        sta cs_p1
        lda cs_p1+1
        adc mul_res+1
        sta cs_p1+1
        lda cs_p1+2
        adc mul_res+2
        sta cs_p1+2
        lda cs_p1+3
        adc mul_res+3
        sta cs_p1+3
        jmp @dg_dist_le_4

@dg_near_lr:
        ; sqrDist to lr = (px - dx)² + (py - dy)² ≤ 4?
        lda pb_px
        sec
        sbc pb_corners+PB_LR
        sta mul_a
        lda pb_px+1
        sbc pb_corners+PB_LR+1
        sta mul_a+1
        lda mul_a
        sta mul_b
        lda mul_a+1
        sta mul_b+1
        jsr signed_mul_16x16_32
        lda mul_res
        sta cs_p1
        lda mul_res+1
        sta cs_p1+1
        lda mul_res+2
        sta cs_p1+2
        lda mul_res+3
        sta cs_p1+3

        lda pb_py
        sec
        sbc pb_corners+PB_LR+2
        sta mul_a
        lda #0
        bcs @dg_py_lr_pos
        lda #$FF
@dg_py_lr_pos:
        sta mul_a+1
        lda mul_a
        sta mul_b
        lda mul_a+1
        sta mul_b+1
        jsr signed_mul_16x16_32
        clc
        lda cs_p1
        adc mul_res
        sta cs_p1
        lda cs_p1+1
        adc mul_res+1
        sta cs_p1+1
        lda cs_p1+2
        adc mul_res+2
        sta cs_p1+2
        lda cs_p1+3
        adc mul_res+3
        sta cs_p1+3
        jmp @dg_dist_le_4

@dg_perp:
        ; cross = px*dy - py*dx
        ; inside iff cross² ≤ 4*len2 (guard: |cross| must fit in i16)
        lda pb_px
        sec
        sbc pb_corners+PB_UL
        sta mul_a
        lda pb_px+1
        sbc pb_corners+PB_UL+1
        sta mul_a+1
        lda deg_dy
        sta mul_b
        lda deg_dy+1
        sta mul_b+1
        jsr signed_mul_16x16_32
        lda mul_res
        sta cs_p1
        lda mul_res+1
        sta cs_p1+1
        lda mul_res+2
        sta cs_p1+2
        lda mul_res+3
        sta cs_p1+3

        lda pb_py
        sec
        sbc pb_corners+PB_UL+2
        sta mul_a
        lda #0
        bcs @dg_perp_py_pos
        lda #$FF
@dg_perp_py_pos:
        sta mul_a+1
        lda deg_dx
        sta mul_b
        lda deg_dx+1
        sta mul_b+1
        jsr signed_mul_16x16_32
        sec
        lda cs_p1
        sbc mul_res
        sta cs_p1
        lda cs_p1+1
        sbc mul_res+1
        sta cs_p1+1
        lda cs_p1+2
        sbc mul_res+2
        sta cs_p1+2
        lda cs_p1+3
        sbc mul_res+3
        sta cs_p1+3

        ; Guard: cross must fit in i16 (bytes +2/+3 are sign-extension of +1 bit7)
        lda cs_p1+1
        asl a
        lda #0
        bcc @dg_perp_ext_zero
        lda #$FF
@dg_perp_ext_zero:
        cmp cs_p1+2
        bne @dg_outside
        cmp cs_p1+3
        bne @dg_outside

        ; mul_res = cross * cross (i32)
        lda cs_p1
        sta mul_a
        lda cs_p1+1
        sta mul_a+1
        lda cs_p1
        sta mul_b
        lda cs_p1+1
        sta mul_b+1
        jsr signed_mul_16x16_32

        ; deg_len2 <<= 2 (×4)
        asl deg_len2
        rol deg_len2+1
        rol deg_len2+2
        rol deg_len2+3
        asl deg_len2
        rol deg_len2+1
        rol deg_len2+2
        rol deg_len2+3

        ; unsigned compare: cross² ≤ 4*len2 ? inside : outside
        ; Compute deg_len2 - mul_res; C set iff deg_len2 >= mul_res → inside.
        lda deg_len2
        cmp mul_res
        lda deg_len2+1
        sbc mul_res+1
        lda deg_len2+2
        sbc mul_res+2
        lda deg_len2+3
        sbc mul_res+3
        bcs @dg_inside
        lda #0
        rts

@dg_dist_le_4:
        ; cs_p1 is non-negative sum of squares
        lda cs_p1+3
        bne @dg_outside
        lda cs_p1+2
        bne @dg_outside
        lda cs_p1+1
        bne @dg_outside
        lda cs_p1
        cmp #5
        bcs @dg_outside
        ; fallthrough

@dg_inside:
        lda #1
        rts

@dg_outside:
        lda #0
        rts

; ============================================================================
; Phase 2 — fractional-slope walk stepper
; ============================================================================
; Additional scratch aliased with BFS_VISITED ($1B20-$1B4F); BFS never runs
; during walk_update or calc_movement_factor, so temporal reuse is safe.

cmf_dx          = $1B20     ; diffX (i16)
cmf_dy          = $1B22     ; diffY (i16)
cmf_abs_dx      = $1B24     ; |diffX| (u16)
cmf_abs_dy      = $1B26     ; |diffY| (u16)
cmf_sign_x      = $1B28     ; 0=+, 1=-
cmf_sign_y      = $1B29
div_rem         = $1B2C     ; division remainder (u16)

; ============================================================================
; unsigned_div_32_16_32 — dividend (u32 in mul_res) / divisor (u16 in mul_a)
; Quotient overwrites mul_res; remainder left in div_rem.
; Caller must ensure mul_a != 0 (caller handles divide-by-zero).
; ============================================================================
unsigned_div_32_16_32:
        lda #0
        sta div_rem
        sta div_rem+1
        ldx #32
@udiv_loop:
        asl mul_res
        rol mul_res+1
        rol mul_res+2
        rol mul_res+3
        rol div_rem
        rol div_rem+1

        lda div_rem
        sec
        sbc mul_a
        tay
        lda div_rem+1
        sbc mul_a+1
        bcc @udiv_skip
        sta div_rem+1
        sty div_rem
        inc mul_res
@udiv_skip:
        dex
        bne @udiv_loop
        rts

; ============================================================================
; calc_movement_factor — port of ScummVM actor.cpp calcMovementFactor().
; Computes ws_dxf, ws_dyf from (PARAM_X, PARAM_Y) → (WS_WAYPOINT_X, WS_WAYPOINT_Y).
; X-dominant unless its dy step would exceed speedy (ScummVM's rule), with
; speedx in SCUMM x units and speedy in game y units — see @cmf_x_dom_test.
; Resets xfrac, yfrac.
; ============================================================================
calc_movement_factor:
        ; diffX = waypoint_x - pos_x
        sec
        lda WS_WAYPOINT_X_LO
        sbc PARAM_X_LO
        sta cmf_dx
        lda WS_WAYPOINT_X_HI
        sbc PARAM_X_HI
        sta cmf_dx+1

        ; diffY = waypoint_y - pos_y
        sec
        lda WS_WAYPOINT_Y_LO
        sbc PARAM_Y_LO
        sta cmf_dy
        lda WS_WAYPOINT_Y_HI
        sbc PARAM_Y_HI
        sta cmf_dy+1

        ; Reset fractional accumulators
        lda #0
        sta ws_xfrac
        sta ws_xfrac+1
        sta ws_yfrac
        sta ws_yfrac+1

        ; |diffX| + sign
        lda cmf_dx+1
        bpl @cmf_dxp
        sec
        lda #0
        sbc cmf_dx
        sta cmf_abs_dx
        lda #0
        sbc cmf_dx+1
        sta cmf_abs_dx+1
        lda #1
        sta cmf_sign_x
        jmp @cmf_dxd
@cmf_dxp:
        lda cmf_dx
        sta cmf_abs_dx
        lda cmf_dx+1
        sta cmf_abs_dx+1
        lda #0
        sta cmf_sign_x
@cmf_dxd:

        ; |diffY| + sign
        lda cmf_dy+1
        bpl @cmf_dyp
        sec
        lda #0
        sbc cmf_dy
        sta cmf_abs_dy
        lda #0
        sbc cmf_dy+1
        sta cmf_abs_dy+1
        lda #1
        sta cmf_sign_y
        jmp @cmf_dyd
@cmf_dyp:
        lda cmf_dy
        sta cmf_abs_dy
        lda cmf_dy+1
        sta cmf_abs_dy+1
        lda #0
        sta cmf_sign_y
@cmf_dyd:

        ; Dominance, the way ScummVM calcMovementFactor decides it: start
        ; X-dominant (dx step = speedx) and switch to Y-dominant only if the
        ; resulting dy step would exceed speedy — tested in @cmf_x_dom_test
        ; once the X-dominant branch has computed that step.  This used to be
        ; a fixed `|dx| > 4*|dy|`, which only matched the (4,1) default.
        jmp @cmf_xdom

@cmf_ydom:
        ; --- Y-dominant ---
        ; dyf = sign_y * speedy in 16.16
        ; dxf = sign_y * (abs_dx * speedy << 16) / abs_dy
        ;
        ; mul_res = (abs_dx * speedy) << 16. Build via repeated-add of abs_dx
        ; into the hi-16-bit half of mul_res, once per unit of speedy. Cheap
        ; for the small walk speeds MI1 uses (typically 1, 2, 4, or 8).
        lda #0
        sta mul_res
        sta mul_res+1
        sta mul_res+2
        sta mul_res+3
        ldx _ego_walk_speed_y
        beq @cmf_y_dxdiv        ; speedy=0 → dxf becomes 0
@cmf_y_dxmul:
        clc
        lda mul_res+2
        adc cmf_abs_dx
        sta mul_res+2
        lda mul_res+3
        adc cmf_abs_dx+1
        sta mul_res+3
        dex
        bne @cmf_y_dxmul
@cmf_y_dxdiv:
        lda cmf_abs_dy
        sta mul_a
        lda cmf_abs_dy+1
        sta mul_a+1
        jsr unsigned_div_32_16_32

        lda cmf_sign_x
        beq @cmf_y_dxstore
        sec
        lda #0
        sbc mul_res
        sta mul_res
        lda #0
        sbc mul_res+1
        sta mul_res+1
        lda #0
        sbc mul_res+2
        sta mul_res+2
        lda #0
        sbc mul_res+3
        sta mul_res+3
@cmf_y_dxstore:
        lda mul_res
        sta ws_dxf
        lda mul_res+1
        sta ws_dxf+1
        lda mul_res+2
        sta ws_dxf+2
        lda mul_res+3
        sta ws_dxf+3

        ; dyf = sign_y * speedy in 16.16
        lda #0
        sta ws_dyf
        sta ws_dyf+1
        lda cmf_sign_y
        beq @cmf_y_dyp
        ; Negative: dyf = -speedy << 16 = 0xFFFF_xxxx where xxxx is
        ; (0 - speedy) sign-extended. Compute as 32-bit 0 - (speedy<<16).
        sec
        lda #0
        sbc _ego_walk_speed_y   ; low byte of -(speedy) — e.g. speedy=2 → 0xFE
        sta ws_dyf+2
        lda #0
        sbc #0                  ; 0 - 0 - (1-C) = 0xFF (borrow extends into hi)
        sta ws_dyf+3
        rts                     ; Y-dom: dxf/dyf are already game px/frame
@cmf_y_dyp:
        lda _ego_walk_speed_y
        sta ws_dyf+2
        lda #0
        sta ws_dyf+3
        ; Y-dom: dxf = |dx|*speedy/|dy| and dyf = speedy are both already in
        ; game pixels per frame (speedy is a y speed, and y is 1:1), so NO
        ; halving here.  Halving dxf (as this did from 71687853) walked x at
        ; half its share: diagonals bent, reaching the target row first and
        ; sliding the rest of the way.  On the 1-pixel line walkboxes of the
        ; map screens that took the ego off the path and 3 rows clear of the
        ; Melee bridge's getDist trigger.
        rts

@cmf_xdom:
        ; --- X-dominant ---
        ; dxf = sign_x * speedx in 16.16
        ; dyf = sign_y * (abs_dy * speedx << 16) / abs_dx
        lda #0
        sta ws_dxf
        sta ws_dxf+1
        lda cmf_sign_x
        beq @cmf_x_dxp
        ; Negative: dxf = -speedx << 16. Sign-extend via 32-bit 0 - (speedx<<16).
        sec
        lda #0
        sbc _ego_walk_speed_x
        sta ws_dxf+2
        lda #0
        sbc #0
        sta ws_dxf+3
        jmp @cmf_x_dxd
@cmf_x_dxp:
        lda _ego_walk_speed_x
        sta ws_dxf+2
        lda #0
        sta ws_dxf+3
@cmf_x_dxd:

        lda cmf_abs_dx
        ora cmf_abs_dx+1
        bne @cmf_x_dycomp
        lda cmf_abs_dy          ; vertical walk -> Y-dominant
        ora cmf_abs_dy+1
        bne @cmf_to_ydom
        ; abs_dx == abs_dy == 0 → no motion; dyf = 0. dxf was set above; halve it
        ; for X = half-pixel semantics. (dyf is 0; halving it is a no-op.)
        lda #0
        sta ws_dyf
        sta ws_dyf+1
        sta ws_dyf+2
        sta ws_dyf+3
        jmp halve_dxf_rts

@cmf_x_dycomp:
        ; mul_res = (abs_dy * speedx) << 16 via repeated-add.
        lda #0
        sta mul_res
        sta mul_res+1
        sta mul_res+2
        sta mul_res+3
        ldx _ego_walk_speed_x
        beq @cmf_x_dydiv
@cmf_x_dymul:
        clc
        lda mul_res+2
        adc cmf_abs_dy
        sta mul_res+2
        lda mul_res+3
        adc cmf_abs_dy+1
        sta mul_res+3
        dex
        bne @cmf_x_dymul
@cmf_x_dydiv:
        lda cmf_abs_dx
        sta mul_a
        lda cmf_abs_dx+1
        sta mul_a+1
        jsr unsigned_div_32_16_32

        ; @cmf_x_dom_test: mul_res = |dy|*speedx/|dx| (16.16), i.e. the dy
        ; step in units where speedx is SCUMM x — so twice the game-y step.
        ; Y-dominant iff that exceeds 2*speedy.
        lda mul_res+3
        bne @cmf_to_ydom
        lda _ego_walk_speed_y
        asl a
        cmp mul_res+2
        bcc @cmf_to_ydom        ; 2*speedy < int part
        bne @cmf_x_keep         ; 2*speedy > int part
        lda mul_res             ; equal: any fraction exceeds it
        ora mul_res+1
        beq @cmf_x_keep
@cmf_to_ydom:
        jmp @cmf_ydom
@cmf_x_keep:
        lda cmf_sign_y
        beq @cmf_x_dyp
        sec
        lda #0
        sbc mul_res
        sta mul_res
        lda #0
        sbc mul_res+1
        sta mul_res+1
        lda #0
        sbc mul_res+2
        sta mul_res+2
        lda #0
        sbc mul_res+3
        sta mul_res+3
@cmf_x_dyp:
        lda mul_res
        sta ws_dyf
        lda mul_res+1
        sta ws_dyf+1
        lda mul_res+2
        sta ws_dyf+2
        lda mul_res+3
        sta ws_dyf+3
        jmp halve_dxf_dyf_rts   ; X-dom: halve both (preserves dy/dx ratio)

; ============================================================================
; halve_dxf_rts / halve_dxf_dyf_rts — Phase 5b of NPC walkbox plan.
; Walker stores X speed in HALF-game-pixel units (Y stays full-pixel) so
; the screen rate is symmetric on both axes despite SCUMM64's game-X being
; half-scale (1 game-X = 2 screen-X). This subroutine arithmetically halves
; ws_dxf (and ws_dyf in X-dominant mode where dyf is proportional to dxf,
; so it must halve too to preserve the path's dy/dx ratio).  X-dominant only:
; the Y-dominant factors are derived from speedy and are already game px.
; ============================================================================
halve_dxf_dyf_rts:
        lda ws_dyf+3
        asl a                   ; carry = sign bit
        ror ws_dyf+3            ; arithmetic shift right (sign-preserving)
        ror ws_dyf+2
        ror ws_dyf+1
        ror ws_dyf
        ; fall through to halve_dxf_rts
halve_dxf_rts:
        lda ws_dxf+3
        asl a
        ror ws_dxf+3
        ror ws_dxf+2
        ror ws_dxf+1
        ror ws_dxf
        rts


; ============================================================================
; walk_stamp_ego_box - after a slot-0 walk_update: record where the walker put
; the ego (PARAM_X/PARAM_Y, as written back to actor_x/actor_y) and the box it
; had him in, for walk_find_ego_box_impl.  Slot 0 is in the working set here
; (walk_update swapped it in), so WS_CURRENT_BOX is the ego's.
; ============================================================================
walk_stamp_ego_box:
        lda ACTIVE_WALK_SLOT               ; the slot walk_update just ran
        bne @wse_done                      ; an NPC step: not the ego
        lda EGO_BOX_STAMP+6
        beq @wse_done                      ; no walk in flight: nothing moved
        lda PARAM_X_LO
        sta EGO_BOX_STAMP
        lda PARAM_X_HI
        sta EGO_BOX_STAMP+1
        lda PARAM_Y_LO
        sta EGO_BOX_STAMP+2
        lda PARAM_Y_HI
        sta EGO_BOX_STAMP+3
        lda WS_CURRENT_BOX
        sta EGO_BOX_STAMP+4
        lda ACTOR_ROOM_TABLE
        sta EGO_BOX_STAMP+5
@wse_done:
        rts
