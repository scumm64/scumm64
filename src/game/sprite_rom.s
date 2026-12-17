; =============================================================================
; sprite_rom.s — LOWCODE helpers: copy data from Bank 3 ROMH
;
; Must be in LOWCODE (below $8000) because 16K cart mode shadows $8000-$9FFF
; with ROML.
;
; Bank 3 ROMH layout at $A000:
;   $A000: sprite data        (256 bytes) — actor/NPC sprites
;   $A100: fullscreen_loader   (249 bytes) — machine code blobs for load_view
;   $A1F9: rom_copier           (62 bytes)
;   $A237: screen_mover         (35 bytes)
;   $A25A: color_mover          (35 bytes)
; =============================================================================

.export _copy_sprite_from_rom
.export _load_ego_frame
.export ego_spr_saved, ego_spr_def    ; game/lc_draw.s latches the colour too
.export _load_npc_costume_frame
.export _ra_lookup_nth
.import apos_pos                ; actor_pos.s (CODE): a slotless actor's position
.export _anim_seq_player
.export _anim_new_chore
.export _ego_planted_tick
.export _anim_npc_tick
.export _anim_repaint_column, _anim_text_repaint
.import apos_slot_clear          ; game/actor_pos.s (HICODE)
.import _npc_seed_room_slots     ; drain_putact.s (HICODE)
.export _anim_planted_begin, _anim_planted_end, _anim_repaint_erased
.export _actor_is_planted
.export _talk_line_post, _talk_line_end, _talk_anim_actor
.include "game_limits.inc"      ; GAME_ACTOR_PALETTE
.include "ego_bound.inc"        ; EGO_*: the actor the ego object represents
.if GAME_EGO_SILHOUETTE
.export _ego_silhouette
.endif
.if GAME_SPR_PAIRS
.export ink_lower                ; game/npc_masks.s: the lower sprite's ink
.endif
.import _current_room
.import _npc_costume_frame
.import _npc_costume_id
.import _npc_base_frame             ; npc_masks.s: the frame before a chore override
.import _anim_state
.import _anim_seen, _anim_seeded    ; game.c: anim_new_chore bookkeeping
.import _ego_costume
.import _ego_facing, _ego_anim_frame
.import _ego_tier
.import rs_tier_mapped          ; game/actor_scale.s (bank 8 already mapped)
.import _walking
.import _objimg_draw_object
.import _objimg_draw_object_col
.import _objimg_erase_object
.import _obj_get_state_val          ; presence gate (fastcall: A=lo/X=hi -> A)

.segment "LOWCODE"

; ZP pointers — BASIC workspace area, safe from cc65 runtime ($02-$1B, $F0-$FF)
; Also used by name_helper at $0281, but never concurrent (both run with SEI)
SRC_PTR = $22       ; 2-byte ZP pointer for source
DST_PTR = $24       ; 2-byte ZP pointer for destination

ROMH_BANK    = 3
EASYFLASH_BANK = $DE00
EASYFLASH_CTRL = $DE02

; Actor/costume rendering: per-frame ego sprite cells live in Bank 3 ROMH at a
; fixed region (the "costume region"), 128 bytes/frame (upper64 + lower64),
; frame 0 = stand, 1.. = walk cycle.  build_crt.py packs them here and asserts
; obj_table never reaches it.  Must match COSTUME_BASE there.
COSTUME_BASE_HI = $AC        ; costume region at $AC00 in Bank 3 ROMH
EGO_TEMP_UP     = $0340      ; TEMP_UPPER (same buffers apply_actor_mask masks)
; Per-actor chore table (romcall.h ACTOR_CHORE_BASE / ACTOR_CHORE_SER_BASE):
; under the KERNAL, read here at the MAIN steady state $01=$35 — never inside a
; SEI'd $01=$37 bank-mapping window.
ACTOR_CHORE      = $FA20
ACTOR_CHORE_SER  = $FA30
ACTOR_CHORE_NONE = $FF
CP_TABLE         = $A400     ; bank 8 ROMH: costume pool index (build_crt CP_INDEX_OFF)
AC_TABLE         = $BD00     ; bank 8 ROMH: (room,actor)->costume (build_crt AC_INDEX_OFF)
CI_TABLE         = $BF08     ; bank 8 ROMH: curated costume index (build_crt CI_INDEX_OFF)
EGO_TEMP_LO     = $0380      ; TEMP_LOWER

; -----------------------------------------------------------------------------
; copy_sprite_from_rom: copy 64 bytes from Bank 3 ROMH to any destination
;
; Input: A = source offset (0, 64, 128, 192), X = dst lo, Y = dst hi
; -----------------------------------------------------------------------------
_copy_sprite_from_rom:
        stx DST_PTR
        sty DST_PTR+1

        ; Build source pointer: $A000 + A
        clc
        adc #<$A000
        sta SRC_PTR
        lda #>$A000
        adc #0
        sta SRC_PTR+1

        ; Bank-switch with interrupts disabled
        php                     ; preserve caller's I flag (naked-CLI audit)
        sei
        lda $01
        pha
        lda #$37
        sta $01
        lda #ROMH_BANK
        sta EASYFLASH_BANK
        lda #$07
        sta EASYFLASH_CTRL      ; 16K mode (ROMH visible at $A000)

        ; Copy 64 bytes via ZP indirect indexed
        ldy #63
@sloop: lda (SRC_PTR),y
        sta (DST_PTR),y
        dey
        bpl @sloop

        ; Restore: cart off, $01, interrupts
        lda #$04
        sta EASYFLASH_CTRL
        pla
        sta $01
        plp                     ; restore caller's I flag (was cli)
        rts

; -----------------------------------------------------------------------------
; load_ego_frame: copy one ego costume frame (upper+lower, 2x64 B) from the
; Bank 3 ROMH costume region into TEMP_UPPER/TEMP_LOWER, ready for the existing
; apply_actor_mask path to z-mask and blit into the sprite cells.
;
; void: the frame is the ego's current one, ego_facing*EGO_FRAMES_PER_DIR
; (9) + ego_anim_frame — the only frame either C caller ever passed (it was a
; __fastcall__ arg until 2026-10-19; the C-side *9 pulled in cc65's mulax9).
; src = $AC00 + frame*128.
;
; COSTUME-AWARE: only the PRIMARY
; costume lives in the fixed Bank-3 region.  When a script has put the ego in
; another costume (_ego_costume, from ACTOROPS_COSTUME — e.g. the map/overview
; figures), the frame is resolved through the shared NPC costume POOL instead,
; so those costumes need no ego-specific bake.  The primary path below is
; untouched, and a costume that is not in the pool falls back to it, so the ego
; can never vanish.  EGO_PRIMARY_COSTUME is a BAKE-LAYOUT fact (build_crt.py
; bakes exactly this costume into the Bank-3 region and game.c boots
; _ego_costume to it), not game knowledge: which costume the ego wears when is
; entirely script data.
; -----------------------------------------------------------------------------
EGO_PRIMARY_COSTUME = 1
VIC_SPR1_COL = $D028            ; ego upper/lower sprite colours ($D028/$D029)
.if GAME_TALL
.include "tall.inc"
.endif

; Primary-costume sprite colour, latched on the first switch to a pooled costume
; (or to a composited one: game/lc_draw.s, whose bank writes $D028/$D029)
; and restored on the way back (game.c only sets the ego colour at init, so the
; live value IS the primary one).  LOWCODE RAM (main-loop state).
ego_spr_saved: .byte 0          ; 1 = ego_spr_def holds the primary colour
ego_spr_def:   .byte 0

.if GAME_SPR_PAIRS
; ink_lower: A = a pool ink byte (build_crt build_cp_index) -> A = the LOWER
; sprite's ink.  The byte is upper | lower << 4, lower 0 = "same as upper"
; (0 is black, a shared ink, never a per-sprite one), so a one-ink costume's
; byte is unchanged and comes back as is.  The VIC colour registers ignore
; bits 4-7, so the caller stores the raw byte as the UPPER ink first.
; docs/plans/plan_sprite_budget_fourth_colour.md.  Clobbers flags only.
ink_lower:
        cmp #$10
        bcc @same
        lsr a
        lsr a
        lsr a
        lsr a
@same:  rts
.endif

; A = ego_facing*EGO_FRAMES_PER_DIR (9) + ego_anim_frame.  Clobbers flags.
ego_cur_frame:
        lda _ego_facing
        asl a
        asl a
        asl a                   ; facing*8
        clc
        adc _ego_facing         ; facing*9
        clc
        adc _ego_anim_frame
        rts

_load_ego_frame:
.if GAME_TALL
        jsr ego_t_frame
        cmp #$FF
        beq @not_t              ; no T: the path below
        sta VIC_SPR1_COL        ; the costume's ink on all three cells
        sta VIC_SPR1_COL+1
        sta VIC_SPR1_COL+2
        ldx #GAME_EGO_SPR       ; a later primary frame restores its own
        stx ego_spr_def
        stx ego_spr_saved
        ldx #0
        rts
@not_t:
.endif
        jsr ego_cur_frame       ; A = frame index
        ldx _ego_costume        ; read BEFORE any banking (cc65 DATA may sit in
        cpx #EGO_PRIMARY_COSTUME  ;   the $E000 high-RAM image)
        bne @pooled             ; another costume entirely -> pool by its id
        ldx _ego_tier
        bne @pooled
        ldx ec_chore            ; full size: a curated chore of the primary
        cpx #$FF                ;   costume (room 38's head turns) lives in
        beq @restore_col        ;   the pool; else the Bank-3 fast path
@pooled:
        jsr ego_pool_frame      ; A = costume colour, or $FF when not pooled
        cmp #$FF
        beq @pool_miss
        ldx _ego_costume        ; a TIER of the primary costume is the same
        cpx #EGO_PRIMARY_COSTUME  ;   character, just smaller — colour follows
        beq @keep_col           ;   costume identity, not size
        ldx ego_spr_saved       ; latch the primary colour once, so leaving the
        bne :+                  ;   costume can restore it
        ldx VIC_SPR1_COL
        stx ego_spr_def
        ldx #1
        stx ego_spr_saved
:       sta VIC_SPR1_COL        ; wear the pooled costume's own colour
.if GAME_SPR_PAIRS
        jsr ink_lower           ;   (its lower sprite may carry its own ink)
.endif
        sta VIC_SPR1_COL+1
@keep_col:
        ldx #0
        rts
@pool_miss:
        ; Costume not in the pool: fall back to the primary region.  Rebuild its
        ; frame index (facing*EGO_FRAMES_PER_DIR + anim) — the caller's A was
        ; consumed above.
        jsr ego_cur_frame
@restore_col:
        ldx ego_spr_saved       ; back in the primary costume: restore its colour
        beq @primary
.if GAME_SPR_PAIRS
        ; Two inks: the latch holds $D028 alone, so restore the primary pair
        ; from game.json ego.spr (game.c sets exactly these at init and
        ; nothing else recolours the primary costume).
        ldx #GAME_EGO_SPR
        stx VIC_SPR1_COL
        ldx #GAME_EGO_SPR_LO
.else
        ldx ego_spr_def
        stx VIC_SPR1_COL
.endif
        stx VIC_SPR1_COL+1
        ldx #0
        stx ego_spr_saved
@primary:
        ; SRC = COSTUME_BASE + frame*128.  frame*128 = (frame*256) >> 1, so put
        ; frame in the high byte, lo=0, then shift the 16-bit value right once.
        sta $26                 ; $26 = frame  (high byte of frame*256)
        lda #0
        sta SRC_PTR             ; lo = 0
        lsr $26                 ; $26 = frame>>1 ; C = frame&1
        ror SRC_PTR             ; SRC lo = (frame&1)<<7
        lda $26
        clc
        adc #COSTUME_BASE_HI
        sta SRC_PTR+1           ; hi = COSTUME_BASE_HI + frame>>1

        php                     ; preserve caller's I flag (naked-CLI audit)
        sei
        lda $01
        pha
        lda #$37
        sta $01
        lda #ROMH_BANK
        sta EASYFLASH_BANK
        lda #$07
        sta EASYFLASH_CTRL      ; 16K mode (ROMH at $A000)

        ; upper 64 B -> TEMP_UPPER
        ldy #63
@uloop: lda (SRC_PTR),y
        sta EGO_TEMP_UP,y
        dey
        bpl @uloop

        ; advance SRC by 64 for the lower cell
        lda SRC_PTR
        clc
        adc #64
        sta SRC_PTR
        bcc @noinc
        inc SRC_PTR+1
@noinc:
        ; lower 64 B -> TEMP_LOWER
        ldy #63
@lloop: lda (SRC_PTR),y
        sta EGO_TEMP_LO,y
        dey
        bpl @lloop

        lda #$04
        sta EASYFLASH_CTRL
        pla
        sta $01
        plp                     ; restore caller's I flag (was cli)
        rts

.if GAME_EGO_SILHOUETTE
; -----------------------------------------------------------------------------
; ego_silhouette: after load_ego_frame, before the z-mask.  While the
; VM's ego palette maps every listed costume colour to one colour (romcall.h
; VM_EGO_SIL+3 = $80 | C64 colour; Loom room 65's shadow boxes, SC_32), every
; opaque pixel of the loaded frame moves to the sprite's own ink (%10) and
; that ink becomes the silhouette colour: a solid figure, as ScummVM draws
; the remapped costume.  When it clears (SC_33), the ink colours latched on
; the way in are put back; the next frame load brings the normal pixels.
; MAIN (CODE): main loop only.
; -----------------------------------------------------------------------------
VM_EGO_SIL = $4171              ; romcall.h (vm/vm_main_state.s asserts it)
sil_on:   .byte 0               ; 1 = drawn as a silhouette last frame
sil_col:  .byte 0, 0            ; the ego's $D028/$D029 before it

_ego_silhouette:
        lda VM_EGO_SIL+3
        bne @on
        lda sil_on
        beq @rts
        lda #0                  ; leaving: the normal inks back
        sta sil_on
        lda sil_col
        sta VIC_SPR1_COL
        lda sil_col+1
        sta VIC_SPR1_COL+1
@rts:   rts
@on:    ldx sil_on
        bne :+
        ldx VIC_SPR1_COL        ; entering: latch the normal inks
        stx sil_col
        ldx VIC_SPR1_COL+1
        stx sil_col+1
        ldx #1
        stx sil_on
:       sta VIC_SPR1_COL        ; (bits 4-7 ignored by the VIC)
        sta VIC_SPR1_COL+1
        ldy #63
@px:    lda EGO_TEMP_UP,y       ; each opaque 2-bit pixel -> %10
        lsr a
        ora EGO_TEMP_UP,y
        and #$55
        asl a
        sta EGO_TEMP_UP,y
        lda EGO_TEMP_LO,y
        lsr a
        ora EGO_TEMP_LO,y
        and #$55
        asl a
        sta EGO_TEMP_LO,y
        dey
        bpl @px
        rts
.endif

; -----------------------------------------------------------------------------
; load_npc_costume_frame: render an NPC slot's actor costume frame (selected by
; the C-side state machine) into TEMP_UPPER/TEMP_LOWER, ready for the existing
; apply_npc_masks path.
;
; Zero persistent RAM: resolves entirely from ROM tables in bank 8 ROMH —
;   AC ($BD00): "AC" | count | rows{room,actor,costume}     (room,actor)->costume
;   CP ($A400): "CP" | count | rows{costume,spr,bank,off_lo,off_hi}
; Reads the slot's actor ($02D8+slot, low RAM) and _current_room (LATCHED to ZP
; before mapping — it is cc65 BSS in the $A000-$BFFF cart shadow), scans AC for
; (room,actor)->costume, scans CP for costume->(bank,off,spr), maps the costume
; bank and copies frame `_npc_costume_frame` at $8000+off+frame*128 into
; TEMP_UPPER/LOWER.  The C caller picks the frame index as
; npc0_facing*7 + npc0_anim_frame (pool layout = 4 dir x {stand + 6 walk}).
; `_npc_costume_frame` is latched to ZP before mapping (it may live in the
; $A000-$BFFF cart shadow like _current_room).
;
; __fastcall__: A = slot (0 or 1).  Returns A = per-sprite colour ($D027 value)
; on success, or $FF if the slot has no actor / no AC or CP match (caller then
; falls back to the placeholder sprite).  X = 0.
; -----------------------------------------------------------------------------
NPC_ACTOR   = $26
NPC_ROOM    = $27
NPC_COSTUME = $28
NPC_CNT     = $29
NPC_SPR     = $2A
NPC_BANK    = $2B
NPC_OFF_LO  = $2C
NPC_OFF_HI  = $2D
NPC_FRAME   = $2E       ; latched copy of _npc_costume_frame (survives bank-map)
NPC_OVR     = $2F       ; latched copy of _npc_costume_id (dynamic-costume override)
ACTOR_COSTUME_NONE = $FF ; romcall.h: per-actor costume table, setCostume(0) = hidden
ACTOR_SPRCOL       = $FFD3 ; romcall.h: per-actor Palette override, $80 | C64 colour
; NPC costume frame lands in the SAME temp buffers the ego frame and the
; placeholder pirate use (EGO_TEMP_UP/LO above) — apply_npc_masks masks+blits
; from there.  Reuse those symbols (do not alias new ones — the preflight
; collision check rejects duplicate same-address symbols).

; -----------------------------------------------------------------------------
; ego_pool_frame: render the ego's CURRENT (non-primary) costume through the
; shared costume pool — the SAME CP scan / frame-directory / copy path the NPC
; slots use, entered at pool_find_cp with the costume and logical frame staged.
; Returns A = the costume's sprite colour, or $FF when it is not pooled.
;
; The pool grid is 4 dirs x NPC_FRAMES_PER_DIR (stand + 6 walk) and has no talk
; frames, so an ego talk frame folds to stand.  A pooled costume with fewer
; distinct cells (a 1-cell map figure) resolves through its directory to that
; one cell for every facing — no special case needed.
; -----------------------------------------------------------------------------
NPC_FRAMES_PER_DIR = 7          ; must match npc_masks.s
TT_BASE            = $AE00      ; costume -> scale-tier pool ids (bank 8 ROMH)
EGO_TIER           = $30        ; latched _ego_tier (survives the bank map)
TT_TIER            = EGO_TIER   ; tt_tier_id's tier: the ego stores the same
                                ;   value; an NPC's is computed in the mapping
NPC_SLOT           = $31        ; _load_npc_costume_frame's slot (0/1)
NPC_BASE           = $32        ; latched _npc_base_frame (stand/walk frame)
EC_ALT             = NPC_BASE   ; ego_pool_frame's chore-frame latch: the NPC
                                ;   path's byte, dead while the ego resolves
; rs_tier_mapped's inputs (actor_scale.s AST_*): room = NPC_ROOM ($27) as
; latched; box/y share NPC_OFF_LO/HI, which hold nothing until the CP scan.
NPC_TBOX           = $2C
NPC_TY             = $2D
NPC_BOX            = $415D       ; [slot] stored walkbox (romcall.h; game/npc_box.s)
VM_ACTOR_CLASS     = $414D       ; [actor] class byte (romcall.h); bits 5-6 = script size tier
ACLASS_TIER_MASK   = $60
NPC1_Y             = $0C02       ; slot 0 feet y (int); slot 1 at +4

.if GAME_TALL
; Full size and no curated chore: the frame of the costume's T blob, pool id
; costume | $80 (tools/graphics/tall_sprites.py: the ego's own 36-frame grid, talk
; frames included).  A = its colour, $FF = none baked (or nothing to draw).
ego_t_frame:
        lda _ego_tier
        bne @none
        lda ec_chore
        cmp #$FF
        bne @none
        lda _ego_costume
        bmi @none               ; $FF: nothing drawn
        ora #$80
        sta NPC_COSTUME
        jsr ego_cur_frame
        sta NPC_FRAME
        lda #0
        sta EGO_TIER
        jmp ego_pool_map        ; its tail returns to our caller
@none:  lda #$FF
        rts
.endif

ego_pool_frame:
        lda _ego_costume        ; setCostume(0) ($FF): draw nothing, as for an
        cmp #ACTOR_COSTUME_NONE ;   NPC (npc_pool_body); A = 0, a colour, not
        bne :+                  ;   the $FF miss that draws the primary
        ldy #127
        lda #0
@blank: sta EGO_TEMP_UP,y
        dey
        bpl @blank
        rts
:       lda _ego_tier           ; read BEFORE mapping (cc65 BSS/DATA may sit in
        sta EGO_TIER            ;   the $E000 high-RAM image)
        lda _ego_anim_frame
        cmp #NPC_FRAMES_PER_DIR
        bcc :+
        lda #0                  ; talk frame -> stand
:       sta NPC_FRAME
        lda _ego_facing
        asl a
        asl a
        asl a                   ; facing*8
        sec
        sbc _ego_facing         ; facing*7
        clc
        adc NPC_FRAME
        sta NPC_FRAME           ; logical = facing*7 + anim
        lda #$FF                ; EC_ALT: the chore frame kept aside for an
        sta EC_ALT              ;   UNTIERED costume drawn smaller (@ego_full)
        lda ec_chore            ; a curated chore playing (ego_chore_tick)?
        cmp #$FF                ;   Read HERE: ec_chore/ec_frame are HICODE
        beq :++                 ;   bytes ($F1xx), under the KERNAL once the
        lda ec_frame            ;   bank is mapped below.
        ldx EGO_TIER
        beq :+                  ; full size: the chore frame now
        sta EC_ALT              ; smaller: a TIER blob carries no curated
        bne :++                 ;   frames, so only the untiered path uses it
:       sta NPC_FRAME
:       lda _ego_costume
        sta NPC_COSTUME

.if GAME_TALL
ego_pool_map:                   ; NPC_COSTUME, NPC_FRAME, EGO_TIER staged
.endif
        php                     ; preserve caller's I flag
        sei
        lda $01
        pha
        lda #$37
        sta $01
        lda #8
        sta EASYFLASH_BANK
        lda #$07
        sta EASYFLASH_CTRL      ; bank 8, 16K mode -> CP/TT at $A400/$AE00
        lda EGO_TIER
        bne :+
        jmp pool_find_cp        ; full size: the costume itself
:       jsr tt_find             ; tiered costume?
        bcs @ego_full           ; not tiered: its full-size blob, like
                                ;   npc_pick_size (room 18's far ledge is a
                                ;   140/95 scale box; the tiny CO_079 has no
                                ;   tiers, and "not found" here put the
                                ;   full-size PRIMARY figure on it)
        lda EGO_TIER
        jsr tt_tier_id          ; NPC_COSTUME = that tier's pool id
        bcs @ego_nf
        jmp pool_find_cp        ; shared tail returns to OUR caller
@ego_full:                      ; untiered: the one blob also carries the
        lda EC_ALT              ;   curated frames, so a playing chore shows
        cmp #$FF                ;   at any tier (room 18's far ledge is tier
        beq :+                  ;   1, where the ego throws the second rope
        sta NPC_FRAME           ;   and climbs up).  Latched above, before
:       jmp pool_find_cp        ;   the bank map hid ec_frame.
@ego_nf:
        jmp pool_notfound       ; the caller falls back to the primary

; -----------------------------------------------------------------------------
; tt_find / tt_tier_id — costume -> reduced-size pool id, through TT ($AE00,
; bank 8 ROMH; caller has bank 8 mapped in 16K mode).  A reduced tier is a
; SEPARATE pooled blob (a 28-frame walker cannot stack 4 sizes inside one
; 63-frame blob).  TT = 'TT' ver n | rows of {costume, first tier-1 id, tiers}.
;
; tt_find: In NPC_COSTUME.  Out: C=0 and SRC_PTR -> its row, or C=1 (no row).
; tt_tier_id: In A = tier 1..3, SRC_PTR -> row.  Out: C=0 and NPC_COSTUME =
;   that tier's id, or C=1 when the tier is not baked.  Uses TT_TIER.
; Clobber A, Y, NPC_CNT.
; -----------------------------------------------------------------------------
tt_find:
        ; 'T','T' magic, compared as RAW ASCII — ca65 maps #'T' to PETSCII $D4.
        lda TT_BASE
        cmp #$54                ; 'T'
        bne @miss
        lda TT_BASE+1
        cmp #$54                ; 'T'
        bne @miss
        lda TT_BASE+3           ; row count
        sta NPC_CNT
        lda #<(TT_BASE+4)
        sta SRC_PTR
        lda #>(TT_BASE+4)
        sta SRC_PTR+1
@loop:  lda NPC_CNT
        beq @miss
        dec NPC_CNT
        ldy #0
        lda (SRC_PTR),y         ; costume
        cmp NPC_COSTUME
        beq @hit
        clc
        lda SRC_PTR
        adc #3
        sta SRC_PTR
        bcc @loop
        inc SRC_PTR+1
        bne @loop               ; always: the table is at $AExx
@hit:   clc
        rts
@miss:  sec
        rts

tt_tier_id:
        sta TT_TIER
        ldy #2
        lda (SRC_PTR),y         ; how many tiers exist
        cmp TT_TIER
        bcc @no                 ; tier not baked for this costume
        dey
        lda (SRC_PTR),y         ; first pool id (tier 1)
        clc
        adc TT_TIER
        sta NPC_COSTUME
        dec NPC_COSTUME         ; id = first + tier - 1
        clc
        rts
@no:    sec
        rts

_load_npc_costume_frame:
        tax                         ; X = slot
        stx NPC_SLOT                ; for the tier pick (npc_pick_size)
.if GAME_XNPC
        jsr nc_actor_x              ; slot actor (X = 2, 3: the painted extra NPCs)
.else
        lda $02D8,x                 ; slot actor ($02D8 slot0, $02D9 slot1)
.endif
        sta NPC_ACTOR
        bne :+
        ldx #0                      ; empty slot
        lda #$FF
        rts
:
        lda _current_room           ; latch BEFORE mapping (cart-shadow BSS)
        sta NPC_ROOM
        lda _npc_costume_frame      ; latch BEFORE mapping (may be cart-shadow)
        sta NPC_FRAME
        lda _npc_base_frame         ; latch BEFORE mapping (cart-shadow BSS)
        sta NPC_BASE
        lda _npc_costume_id         ; latch dynamic-costume override (cart-shadow)
        sta NPC_OVR
        cmp #ACTOR_COSTUME_NONE     ; setCostume(0): draw NOTHING — ScummVM's
        bne :+                      ;   drawActorCostume returns for _costume 0
        ldy #127                    ;   (room 58's fireflies between flashes).
        lda #0                      ; Blank both cells: TEMP_UPPER/TEMP_LOWER
@blank: sta EGO_TEMP_UP,y           ;   are contiguous ($0340-$03BF), and the
        dey                         ;   caller masks + blits them as usual.
        bpl @blank
        tax                         ; A = X = 0: a colour, NOT the $FF miss
        rts                         ;   (which would draw the placeholder)
:
.if GAME_ACTOR_PALETTE
        ; actorOps Palette: a remap of the costume's main spr-code colour
        ; replaces the per-sprite colour the pool row carries (romcall.h
        ; ACTOR_SPRCOL; the VM decides whether the remap can show).  Read
        ; under the KERNAL: the only caller, npc_masks.s, runs with $01 = $35
        ; and the body below restores it before returning here.
        jsr npc_pool_body           ; A = spr colour or $FF (miss)
        cmp #$FF
        beq @pal_out                ; miss: the caller draws the placeholder
        ldx NPC_ACTOR
        ldy ACTOR_SPRCOL,x          ; $80 | C64 colour, or 0 = no remap
        bpl @pal_x0
        tya                         ; bit 7 is ignored by the VIC colour regs
.if GAME_SPR_PAIRS
        and #$0F                    ; ...but ink_lower would read it as a lower
.endif                              ;   ink: a remap inks both halves
@pal_x0:
        ldx #0
@pal_out:
        rts
npc_pool_body:
.endif

        php                     ; preserve caller's I flag (naked-CLI audit)
        sei
        lda $01
        pha
        lda #$37
        sta $01
        lda #8
        sta EASYFLASH_BANK
        lda #$07
        sta EASYFLASH_CTRL          ; bank 8, 16K mode → AC/CP at $BD00/$A400

        ; Dynamic costume: if the C side set an override (script setCostume),
        ; use it directly and skip the (room,actor)->costume AC lookup.
        lda NPC_OVR
        beq @ac_scan
        sta NPC_COSTUME
        jmp npc_pick_size
@ac_scan:
        ; --- scan AC table at $BD00 for (room, actor) ---
        lda AC_TABLE+2              ; count
        sta NPC_CNT
        lda #<(AC_TABLE+3)
        sta SRC_PTR
        lda #>(AC_TABLE+3)
        sta SRC_PTR+1
@ac_loop:
        lda NPC_CNT
        bne :+
        jmp pool_notfound
:       dec NPC_CNT
        ldy #0
        lda (SRC_PTR),y             ; room
        cmp NPC_ROOM
        bne @ac_next
        iny
        lda (SRC_PTR),y             ; actor
        cmp NPC_ACTOR
        bne @ac_next
        iny
        lda (SRC_PTR),y             ; costume
        sta NPC_COSTUME
        jmp npc_pick_size
@ac_next:
        clc
        lda SRC_PTR
        adc #3
        sta SRC_PTR
        bcc @ac_loop
        inc SRC_PTR+1
        jmp @ac_loop

; -----------------------------------------------------------------------------
; npc_pick_size — the NPC's perspective size.
; ScummVM sizes every actor from its own box and Y (setupActorScale ->
; getScale(_walkbox, x, y)); the ego's tier lives in game.c, an NPC slot's is
; worked out here, where bank 8 (RS + TT) is mapped anyway.  NPC_COSTUME is
; the full-size costume; leave it, or swap in its tier blob, then fall into
; the CP scan.  A costume with no TT row (every untiered NPC) costs one short
; scan and draws exactly as before.
; -----------------------------------------------------------------------------
npc_pick_size:
        jsr tt_find
        bcs pool_find_cp            ; not tiered: full size
        ; A size the SCRIPT set (actorOps Scale, ScummVM _scalex: the vista's
        ; flying rock) outranks the room's perspective: romcall.h
        ; ACLASS_TIER_MASK, written by vm/conv_actor_scale.s, 0 = none.
        lda NPC_ACTOR
        and #$0F                    ; the class table holds actors 0..15
        tax
        lda VM_ACTOR_CLASS,x
        and #ACLASS_TIER_MASK
        beq @room_tier
        lsr a
        lsr a
        lsr a
        lsr a
        lsr a                       ; A = tier 1..3, never 0
        bne @have_tier
@room_tier:
        ldx NPC_SLOT
.if GAME_XNPC
        cpx #2                      ; the painted extra NPCs: full size only
        bcs pool_find_cp
.endif
        lda NPC_BOX,x               ; the slot's stored box ($FF = none)
        sta NPC_TBOX
        txa
        asl a
        asl a
        tax                         ; X = slot*4: npc_x/npc_y stride
        lda NPC1_Y+1,x              ; the FEET y, not the draw y (npc_dy): the
        beq @ylo                    ;   ramp is a ground-plane function
        asl a                       ; C = sign
        lda #0
        bcs @ysto                   ; y < 0 -> 0
        lda #$FF                    ; y > 255 -> 255
        bne @ysto
@ylo:   lda NPC1_Y,x
@ysto:  sta NPC_TY
        jsr rs_tier_mapped          ; A = tier, Z for 0
        beq pool_find_cp
@have_tier:
        jsr tt_tier_id              ; NPC_COSTUME = the tier blob
        ; (tier not baked: C set, full size, frame as is -- falls through.)
        ; A tier blob usually holds only the 28-frame stand/walk grid, no
        ; curated chore or talk frames; the directory lookup below then shows
        ; the slot's stand/walk frame (NPC_BASE) at the tier's size instead (the
        ; ego's rule).  A tier baked WITH
        ; the curated frames (actor_config scale_tier_chores) covers them.

        ; --- scan CP table at CP_TABLE for costume ---
pool_find_cp:
        lda CP_TABLE+2              ; count
        sta NPC_CNT
        lda #<(CP_TABLE+3)
        sta SRC_PTR
        lda #>CP_TABLE
        sta SRC_PTR+1
@cp_loop:
        lda NPC_CNT
        bne :+
        jmp pool_notfound
:       dec NPC_CNT
        ldy #0
        lda (SRC_PTR),y             ; costume id
        cmp NPC_COSTUME
        beq @cp_found
        clc
        lda SRC_PTR
        adc #5
        sta SRC_PTR
        bcc @cp_loop
        inc SRC_PTR+1
        jmp @cp_loop
@cp_found:
        ldy #1
        lda (SRC_PTR),y             ; spr colour
        sta NPC_SPR
        iny
        lda (SRC_PTR),y             ; bank
        sta NPC_BANK
        iny
        lda (SRC_PTR),y             ; off lo
        sta NPC_OFF_LO
        iny
        lda (SRC_PTR),y             ; off hi
        sta NPC_OFF_HI

        ; --- map costume bank; SRC = $8000 + off + frame*128.
        ;     frame*128: lo = (frame&1)<<7, hi = frame>>1.  Fold the $8000 base
        ;     into the hi byte (+$80).  off (<=~$3200) + frame*128 (<=27*128=$0D80)
        ;     stays < $8000, so off_hi + (frame>>1 + $80) never carries. ---
        ;     NPC_BANK carries the blob FORMAT in bits 6-7 (build_cp_index): the
        ;     EF bank is 0..$3F, so MASK before selecting or it maps a wrong bank.
        lda NPC_BANK
        and #$3F
        sta EASYFLASH_BANK          ; still 16K mode
        ; Frame directory (v3): if bit7 set,
        ; NPC_FRAME is a LOGICAL index — resolve it to a physical slot through
        ; dir[] at $8000+off+6 (FD header = 'FD' ver flags n_phys dir_len, dir at
        ; +6).  The frame*128 arithmetic below is then IDENTICAL to v1: physical
        ; slot s sits at off+s*128 (slot 0 is the header).  Bank already mapped.
        bit NPC_BANK                ; N = bit7 (has directory)
        bpl @nofd
        clc
        lda NPC_OFF_LO
        adc #5                      ; off + 5 -> dir_len, dir[] right after
        sta SRC_PTR
        lda NPC_OFF_HI
        adc #$80                    ; fold $8000 base into hi
        sta SRC_PTR+1
        ldy #0
        lda NPC_FRAME               ; logical index
        cmp (SRC_PTR),y             ; C = frame >= dir_len: not in this blob
        bcc @indir
        ; Only a reduced-tier NPC blob without curated frames gets here (a
        ; chore frame of the full costume): draw the slot's stand/walk frame
        ; at this size.  The ego path never does -- its tier frames are grid
        ; frames and its chore frames index the blob that carries them.
        lda NPC_BASE
@indir: tay
        iny                         ; dir[i] is at off + 6 + i
        lda (SRC_PTR),y             ; dir[logical] = physical slot (1-based)
        sta NPC_FRAME
        jmp @haveframe
@nofd:
        ; fmt 2 (chore-only prop, bank bit6): the blob is header + curated
        ; frames — there is NO 28-slot stand/walk grid.  When the chore tick is
        ; driving, NPC_FRAME is already a physical slot.  When it is not (room
        ; entry, or the frame npc_masks computed as facing*7 + anim_frame), that
        ; index addresses slots the prop does not have, which would blit
        ; whatever follows the blob.  Clamp to the first frame.
        bvc @haveframe              ; V = bank bit6 from the BIT above
        lda NPC_OFF_LO
        clc
        adc #4                      ; off + 4 -> n_phys in the FD header
        sta SRC_PTR
        lda NPC_OFF_HI
        adc #$80                    ; fold the $8000 base into the hi byte
        sta SRC_PTR+1
        ldy #0
        lda (SRC_PTR),y             ; n_phys
        cmp NPC_FRAME               ; C set when n_phys >= frame
        bcc @clampone
        lda NPC_FRAME
        bne @haveframe              ; 1..n_phys is a real slot
@clampone:
        lda #1                      ; slot 0 is the header; first frame is 1
        sta NPC_FRAME
@haveframe:
        ; compute frame*128 into NPC_CNT (lo) / NPC_ROOM (hi) — both unused by now
        lda NPC_FRAME
        sta NPC_ROOM                ; temp = frame (high byte of frame*256)
        lda #0
        sta NPC_CNT                 ; foff_lo = 0
        lsr NPC_ROOM                ; C = frame&1 ; NPC_ROOM = frame>>1
        ror NPC_CNT                 ; foff_lo = (frame&1)<<7
.if GAME_TALL
        bit NPC_BANK                ; both format bits: a T blob, 192 B a slot
        bpl @std
        bvc @std
        lda NPC_ROOM
        lsr a
        tax
        lda NPC_CNT
        ror a                       ; X:A = frame*64
        clc
        adc NPC_CNT
        sta NPC_CNT
        txa
        adc NPC_ROOM
        sta NPC_ROOM
@std:
.endif
        lda NPC_ROOM
        clc
        adc #$80                    ; foff_hi = frame>>1 + $80 ($8000 base)
        sta NPC_ROOM
        ; SRC = off + frame*128 + $8000
        clc
        lda NPC_OFF_LO
        adc NPC_CNT
        sta SRC_PTR
        lda NPC_OFF_HI
        adc NPC_ROOM
        sta SRC_PTR+1

        ldy #63                     ; upper 64 B → TEMP_UPPER
@uloop: lda (SRC_PTR),y
        sta EGO_TEMP_UP,y
        dey
        bpl @uloop
        lda SRC_PTR                 ; advance 64 for lower cell
        clc
        adc #64
        sta SRC_PTR
        bcc @lo
        inc SRC_PTR+1
@lo:
        ldy #63                     ; lower 64 B → TEMP_LOWER
@lloop: lda (SRC_PTR),y
        sta EGO_TEMP_LO,y
        dey
        bpl @lloop

.if GAME_TALL
        bit NPC_BANK
        bpl @two
        bvc @two
        lda SRC_PTR                 ; the T's third cell
        clc
        adc #64
        sta SRC_PTR
        bcc :+
        inc SRC_PTR+1
:       ldy #63
@tloop: lda (SRC_PTR),y
        sta TEMP_THIRD,y
        dey
        bpl @tloop
@two:
.endif
        lda NPC_SPR
        sta NPC_COSTUME             ; reuse as result holder
        jmp pool_done
pool_notfound:
        lda #$FF
        sta NPC_COSTUME
pool_done:
        lda #$04
        sta EASYFLASH_CTRL
        pla
        sta $01
        plp                     ; restore caller's I flag (was cli)
        lda NPC_COSTUME             ; A = spr or $FF
        ldx #0
        rts

; -----------------------------------------------------------------------------
; npc_pool_chore_range(slot): resolve a curated sprite chore to its frame range.
;
; Given a sprite slot (A),
; the desired chore (_npc_cx_chore — the chore N of `animate(a, N)`), resolve the
; slot's actor -> costume -> curated-frame range and return the frame COUNT in A
; (0 = no curated range for this chore); the starting frame INDEX is written to
; _npc_cx_first and the row's info byte (facing | tick<<2 | loop<<7,
; pool_blob.cx_info) to _npc_cx_info.  The row drawn for the slot's facing wins;
; else the chore's first row (another facing only was curated).  The C driver then plays frames
; first .. first+count-1 through the SAME pool loader as stand/walk (an appended
; frame's index k still resolves at $8000+off+k*128, since 28*128 == 3584).
;
; ROM tables (bank 8 ROMH), all resolved with a single SEI-guarded map:
;   AC ($BD00): (room,actor)->costume        (dynamic override _npc_costume_id wins)
;   CP ($A400): costume->{spr,bank,off}       (we take the BANK)
;   CI ($BF08): costume->cx_off               ($8000+cx_off = the CX header)
;   CX (in the costume's own bank at $8000+cx_off):
;       'CX' | ver u8 | n u8 | { chore u8, info u8, first u8, count u8 } * n
; An absent CI region (no 'CI' magic, i.e. $FF padding) means no costume is
; curated -> miss; the legacy stand/walk path is unaffected.
;
; Latches actor/room/chore/facing/override to ZP BEFORE mapping (they are cc65
; BSS/DATA, possibly in the $A000-$BFFF cart shadow) exactly like
; _load_npc_costume_frame.  cc65 __fastcall__: A = slot (0/1); A = count, X = 0.
; -----------------------------------------------------------------------------
.export _npc_pool_chore_range
.export _npc_chore_tick
.export _npc0_chore_active, _npc0_chore_frame
.export _npc2_chore_active, _npc2_chore_frame
.import _npc0_facing, _npc2_facing
; _npc_cx_chore/_facing/_first are LOWCODE bytes defined below (chore-tick block),
; not C globals — the resolve helper and the tick are both in this file.

CXR_ACTOR = $26
CXR_ROOM  = $27
CXR_COST  = $28
CXR_CNT   = $29
CXR_BANK  = $2A
CXR_CHORE = $2B
CXR_FACE  = $2C
CXR_OVR   = $2D
CXR_CXLO  = $2E
CXR_CXHI  = $2F
CXR_FIRST = $30
CXR_COUNT = $31
CXR_INFO  = $32

_npc_pool_chore_range:
        tax
.if GAME_XNPC
        jsr nc_actor_x              ; slot actor (X = 2, 3: the painted extra NPCs)
.else
        lda $02D8,x                 ; slot actor
.endif
        sta CXR_ACTOR
        bne :+
        lda #0                      ; empty slot -> miss
        sta _npc_cx_first
        ldx #0
        rts
:
        lda _current_room           ; latch BEFORE mapping (cart-shadow)
        sta CXR_ROOM
        lda _npc_cx_chore
        sta CXR_CHORE
.if GAME_XNPC
        lda _npc0_facing,x          ; the slot's facing (npc_walk.s _npc_facing)
.else
        lda _npc0_facing            ; the slot's facing (X = slot)
        cpx #0
        beq :+
        lda _npc2_facing
:
.endif
        sta CXR_FACE
        lda _npc_costume_id         ; dynamic-costume override (0 = none)
        sta CXR_OVR
cxr_map:                            ; ego_chore_range enters here, CXR_* latched
        php
        sei
        lda $01
        pha
        lda #$37
        sta $01
        lda #8
        sta EASYFLASH_BANK
        lda #$07
        sta EASYFLASH_CTRL          ; bank 8, 16K -> AC/CP/CI mapped

        ; --- resolve costume: override, else AC (room,actor) scan ---
        lda CXR_OVR
        beq @ac
        sta CXR_COST
        jmp @cp
@ac:
        lda AC_TABLE+2              ; AC count
        sta CXR_CNT
        lda #<(AC_TABLE+3)
        sta SRC_PTR
        lda #>(AC_TABLE+3)
        sta SRC_PTR+1
@acl:
        lda CXR_CNT
        bne :+
        jmp @miss
:       dec CXR_CNT
        ldy #0
        lda (SRC_PTR),y             ; room
        cmp CXR_ROOM
        bne @acn
        iny
        lda (SRC_PTR),y             ; actor
        cmp CXR_ACTOR
        bne @acn
        iny
        lda (SRC_PTR),y             ; costume
        sta CXR_COST
        jmp @cp
@acn:
        clc
        lda SRC_PTR
        adc #3
        sta SRC_PTR
        bcc @acl
        inc SRC_PTR+1
        jmp @acl

        ; --- CP scan: costume -> bank (row = costume,spr,bank,off_lo,off_hi) ---
@cp:
        lda CP_TABLE+2              ; CP count
        sta CXR_CNT
        lda #<(CP_TABLE+3)
        sta SRC_PTR
        lda #>CP_TABLE
        sta SRC_PTR+1
@cpl:
        lda CXR_CNT
        bne :+
        jmp @miss
:       dec CXR_CNT
        ldy #0
        lda (SRC_PTR),y             ; costume
        cmp CXR_COST
        beq @cpf
        clc
        lda SRC_PTR
        adc #5
        sta SRC_PTR
        bcc @cpl
        inc SRC_PTR+1
        jmp @cpl
@cpf:
        ldy #2
        lda (SRC_PTR),y             ; bank
        sta CXR_BANK

        ; --- CI scan: costume -> cx_off (miss if no 'CI' magic) ---
        lda CI_TABLE
        cmp #$43                    ; 'C'
        beq :+
        jmp @miss
:       lda CI_TABLE+1
        cmp #$49                    ; 'I'
        beq :+
        jmp @miss
:       lda CI_TABLE+2              ; CI count
        sta CXR_CNT
        lda #<(CI_TABLE+3)
        sta SRC_PTR
        lda #>(CI_TABLE+3)
        sta SRC_PTR+1
@cil:
        lda CXR_CNT
        bne :+
        jmp @miss
:       dec CXR_CNT
        ldy #0
        lda (SRC_PTR),y             ; costume
        cmp CXR_COST
        beq @cif
        clc
        lda SRC_PTR
        adc #3
        sta SRC_PTR
        bcc @cil
        inc SRC_PTR+1
        jmp @cil
@cif:
        ldy #1
        lda (SRC_PTR),y             ; cx_off lo
        sta CXR_CXLO
        iny
        lda (SRC_PTR),y             ; cx_off hi
        sta CXR_CXHI

        ; --- map the costume's bank; SRC = $8000 + cx_off ---
        ;     CP bank byte carries fmt in bits 6-7 (build_cp_index) — MASK it, or
        ;     a v3 costume (bit7 set) selects a wrong bank.  The CX resolution is
        ;     fmt-agnostic: fmt 1 CX `first` is a logical index, fmt 2 a physical
        ;     slot, and _npc_pool_chore_range returns it verbatim either way.
        lda CXR_BANK
        and #$3F
        sta EASYFLASH_BANK          ; still 16K mode
        lda CXR_CXLO
        sta SRC_PTR
        lda CXR_CXHI
        clc
        adc #$80                    ; fold $8000 base into hi
        sta SRC_PTR+1
        ; verify 'CX' magic
        ldy #0
        lda (SRC_PTR),y
        cmp #$43                    ; 'C'
        beq :+
        jmp @miss
:       iny
        lda (SRC_PTR),y
        cmp #$58                    ; 'X'
        beq :+
        jmp @miss
:       ldy #3
        lda (SRC_PTR),y             ; n_chores (version at +2, ignored)
        sta CXR_CNT
        lda #0
        sta CXR_COUNT               ; no fallback row yet
        clc                         ; advance SRC to first row (+4)
        lda SRC_PTR
        adc #4
        sta SRC_PTR
        bcc @rows
        inc SRC_PTR+1
@rows:
        lda CXR_CNT
        bne :+
        lda CXR_COUNT               ; end of rows: a fallback row of the chore?
        bne @hit
        jmp @miss
:       dec CXR_CNT
        ; NPC_CX_ANY matches the FIRST row whatever it holds — this is how a
        ; chore-only prop finds its idle loop when no script posts it a chore.
        lda CXR_CHORE
        cmp #NPC_CX_ANY
        beq @take
        ldy #0
        lda (SRC_PTR),y             ; row key = the posted chore
        cmp CXR_CHORE
        bne @rown
        iny
        lda (SRC_PTR),y             ; info: bits 0-1 = the facing it is drawn for
        and #3
        cmp CXR_FACE
        beq @take                   ; the slot's facing -> done
        lda CXR_COUNT
        bne @rown                   ; keep the chore's FIRST row as the fallback
        jsr @copy
        jmp @rown
@take:
        jsr @copy
        jmp @hit
@copy:  ldy #1
        lda (SRC_PTR),y             ; info
        sta CXR_INFO
        iny
        lda (SRC_PTR),y             ; first
        sta CXR_FIRST
        iny
        lda (SRC_PTR),y             ; count
        sta CXR_COUNT
        rts
@rown:
        clc
        lda SRC_PTR
        adc #4
        sta SRC_PTR
        bcc @rows
        inc SRC_PTR+1
        jmp @rows
@hit:
        lda #$04
        sta EASYFLASH_CTRL
        pla
        sta $01
        plp
        lda CXR_BANK                ; publish the raw CP bank byte; the caller
        sta _npc_cx_bank            ;   tests bit6 (chore-only prop) with BIT,
                                    ;   which is cheaper than decoding a number
        lda CXR_INFO
        sta _npc_cx_info
        lda CXR_FIRST
        sta _npc_cx_first
        lda CXR_COUNT
        ldx #0
        rts
@miss:
        lda #$04
        sta EASYFLASH_CTRL
        pla
        sta $01
        plp
        lda #0
        sta _npc_cx_first
        ldx #0
        rts

; -----------------------------------------------------------------------------
; npc_chore_tick(): drain the chore mailbox into both sprite slots.  Ported to
; LOWCODE (like
; anim_chore_mapped) because MAIN is the scarce segment.
;
; Per slot (state below, indexed by slot 0/1):
;   nc_chore  = the chore currently playing (0xFF = none)
;   nc_first/nc_count/nc_pos/nc_tick = the resolved range + playback cursor
; A NEW post for the slot's actor (per-actor chore table, romcall.h ACTOR_CHORE*;
; nc_seen/nc_seeded track what this slot has seen) that resolves to a curated
; range (npc_pool_chore_range) (re)starts it, as startAnimActor restarts the
; anim; the row's info byte gives the pacing (passes per frame) and whether it
; loops or holds the last frame.  WALKING ends the chore: SCUMM's walk plays the
; walk chore and arrival the stand chore, so a gesture never survives a walk.
;
; Publishes flat per-slot outputs read by npc_masks.s: _npcN_chore_active (use the
; override) and _npcN_chore_frame (the pool frame index).  cc65 void(void).
; -----------------------------------------------------------------------------
NC_PROBE_RETRY = 30             ; passes between prop-probe retries while a
                                ;   slot is unarmed (bounds the resolve's
                                ;   bank mapping to ~1 in 30 passes)
nc_actor:       .byte 0         ; scratch (LOWCODE RAM; survives the resolve jsr)
nc_chore:       .byte $FF, $FF  ; active chore per slot (0xFF = none)
.if GAME_XNPC
                .byte $FF, $FF
.endif
nc_first:       .byte 0, 0
.if GAME_XNPC
                .byte 0, 0
.endif
nc_count:       .byte 0, 0
.if GAME_XNPC
                .byte 0, 0
.endif
nc_pos:         .byte 0, 0
.if GAME_XNPC
                .byte 0, 0
.endif
nc_tick:        .byte 0, 0
.if GAME_XNPC
                .byte 0, 0
.endif
nc_loop:        .byte 0, 0      ; 1 = the slot shows a chore-only PROP costume
.if GAME_XNPC
                .byte 0, 0
.endif
nc_wrap:        .byte 0, 0      ; 1 = wrap at the end (CX loop bit), 0 = hold
.if GAME_XNPC
                .byte 0, 0
.endif
nc_rate:        .byte 1, 1      ; passes per frame (CX info bits 2-6)
.if GAME_XNPC
                .byte 1, 1
.endif
nc_probe:       .byte 0, 0      ; passes left before the next prop probe on an
.if GAME_XNPC
                .byte 0, 0
.endif
                                ;   UNARMED slot (nc_loop is the armed flag)
nc_last:        .byte 0, 0      ; actor the slot held last tick (probe reset)
.if GAME_XNPC
                .byte 0, 0
.endif
nc_seen:        .byte 0, 0      ; ACTOR_CHORE_SER of the slot actor at the last look
.if GAME_XNPC
                .byte 0, 0
.endif
nc_seeded:      .byte 0, 0      ; 0 = not looked at this occupant yet
.if GAME_XNPC
                .byte 0, 0
.endif
nc_cost:        .byte 0, 0      ; costume the slot's actor wore last tick
.if GAME_XNPC
                .byte 0, 0
.endif
nc_post:        .byte 0         ; the chore being resolved (survives the jsr)
nc_talk:        .byte 0         ; 1 = that post is a talk post
_npc0_chore_active: .byte 0
_npc0_chore_frame:  .byte 0
_npc2_chore_active: .byte 0
_npc2_chore_frame:  .byte 0
.if GAME_XNPC
                .byte 0, 0, 0, 0        ; the painted extra NPCs' pairs
NC_TABLES = 13                          ; nc_chore..nc_cost, 4 bytes each
.assert nc_cost + 4 = nc_chore + NC_TABLES * 4, error, "nc_* tables moved: npc_extra.s swaps them as one block"
.export nc_chore
.exportzp NC_TABLES
.endif
_npc_cx_chore:  .byte 0         ; resolve inputs/outputs (see npc_pool_chore_range)
_npc_cx_first:  .byte 0
_npc_cx_info:   .byte 0         ; info byte of the resolved row (pool_blob.cx_info)
_npc_cx_bank:   .byte 0         ; CP bank byte of the resolved costume: bit7 =
                                ;   has a frame directory, bit6 = chore-only
                                ;   prop.  Lets the tick tell a prop (which must
                                ;   auto-loop, as no script posts it a chore)
                                ;   from an NPC (which must not gesture unbidden).
NPC_CX_ANY  = $FF               ; wildcard chore: match the FIRST CX row.  A
                                ;   prop's first row is its idle loop.

_npc_chore_tick:
        ldx #0
        jsr nc_step
        ldx #1
        jsr nc_step
.if GAME_XNPC
        ldx #2
        jsr nc_step
        ldx #3
        jsr nc_step
.endif
        jmp ego_chore_tick          ; HICODE: the ego's own chore (below)

; nc_step: advance slot X's chore state.  Reads $02D8,x (actor), $0C10,x
; (walking); per-slot facing/outputs are non-array C/asm symbols so slot 1 is
; branched.  Preserves nothing across the resolve jsr except the slot (stack).
nc_step:
.if GAME_XNPC
        jsr nc_actor_x
.else
        lda $02D8,x                 ; slot actor
.endif
        bne @have
        lda #$FF                    ; empty slot -> no chore, inactive
        sta nc_chore,x
        lda #0
        sta nc_probe,x              ; re-probe whoever lands here next
        sta nc_loop,x
        sta nc_last,x
        sta nc_seeded,x             ; whoever lands here is looked at afresh
        ldy #0
        jmp nc_out
@have:
        ; A slot is reused across rooms and actors. When its actor changes, the
        ; latched prop loop and the "already probed" flag belong to the previous
        ; occupant — drop them, or a fire's loop would play on whoever inherits
        ; the slot.
        cmp nc_last,x
        beq :+
        sta nc_last,x
        pha
        lda #0
        sta nc_probe,x
        sta nc_loop,x
        sta nc_seeded,x             ; a new occupant: first look acts on its chore
        lda #$FF
        sta nc_chore,x
        pla
:
        sta nc_actor
        ; A costume change ends the chore (ScummVM setActorCostume resets the
        ; limbs): its frame index means nothing in the new costume's blob, and
        ; a prop's latched idle loop belongs to the old one.  A post in the
        ; same tick (actorOps Costume + animate) is taken just below.
        jsr nc_costume
        cmp nc_cost,x
        beq :+
        sta nc_cost,x
        lda #0
        sta nc_probe,x
        sta nc_loop,x
        lda #$FF
        sta nc_chore,x
:       lda nc_actor
        ; A NEW post for the slot's actor (romcall.h ACTOR_CHORE*): its serial
        ; differs from nc_seen, or this is the first look at this occupant (then
        ; whatever chore it has — posted in this room, game_change_room clears
        ; the table).  A re-post of the playing chore restarts it.
        tay                         ; Y = actor
        cpy #16
        bcs @nomail                 ; no table entry
        lda nc_seeded,x
        beq @first
        lda ACTOR_CHORE_SER,y
        cmp nc_seen,x
        beq @nomail                 ; nothing posted since the last look
        bne @take                   ; (always)
@first: lda #1
        sta nc_seeded,x
        lda ACTOR_CHORE_SER,y
@take:  sta nc_seen,x
        lda #0
        sta nc_talk
        lda ACTOR_CHORE_SER,y
        cmp talk_post_ser           ; a talk post (talk_line_post)?
        bne :+
        cpy talk_post_act
        bne :+
.if GAME_SPRITE_TALK
        inc nc_talk                 ; yes: a miss must not end a gesture
.else
        jmp @nomail                 ; sprites ignore talk posts (game.json
                                    ;   "sprite_talk_anims" off, plan §4.6)
.endif
:       lda ACTOR_CHORE,y
        cmp #ACTOR_CHORE_NONE
        beq @nomail
        sta nc_post
        sta _npc_cx_chore           ; the row key is the chore; the resolve
                                    ;   prefers the row for the slot's facing
        jsr nc_costume              ; the costume it WEARS (0 = the AC default):
        sta _npc_costume_id         ;   the monkey's CO_074 is not the room's CO_006
        txa
        pha                         ; save slot across the resolve jsr
        txa                         ; A = slot (fastcall arg)
        jsr _npc_pool_chore_range   ; A = count, _npc_cx_first set, X = 0
        tay                         ; Y = count
        pla
        tax                         ; restore slot
        tya
        beq @notcur                 ; count 0 -> not curated
        jsr nc_arm                  ; range + pacing + loop + prop flag
        lda nc_post
        sta nc_chore,x
        jmp @nomail
@notcur:
.if GAME_SPRITE_TALK
        ; An uncurated talk chore leaves the body as it is (a talk anim moves
        ; only the head limb, ScummVM costumeDecodeData) — except that an
        ; uncurated talk STOP still ends a curated talk START loop.
        lda nc_talk
        beq @clear
        ldy nc_actor
        lda ACTOR_TALK_START,y
        cmp nc_chore,x
        bne @nomail
@clear:
.endif
        lda #$FF
        sta nc_chore,x
        lda #0
        sta nc_loop,x               ; a prop re-probes its idle loop
        sta nc_probe,x
@nomail:
.if GAME_XNPC
        cpx #2                      ; the painted extra NPC never walks
        bcs @notwalk
.endif
        lda $0C10,x                 ; walking? (npc1/npc2_walking)
        beq @notwalk
        lda #$FF                    ; walking ends any chore (SCUMM: walk chore,
        sta nc_chore,x              ;   then the stand chore on arrival)
        lda #0
        ldy #0
        jmp nc_out
@notwalk:
        lda nc_chore,x
        cmp #$FF
        bne @active
        ; No chore posted.  An ordinary NPC falls back to stand/walk — but a
        ; chore-only PROP has no stand/walk grid to fall back to (its blob is
        ; header + curated frames), and nothing ever posts it a chore.  Try the
        ; wildcard resolve once: if this costume is fmt 2, its first CX row is
        ; the idle loop and we play it forever.
        jsr nc_try_prop
        beq @nochore                ; not a prop / not curated -> stand/walk
        jmp @active
@nochore:
        lda #0                      ; no chore -> stand/walk
        ldy #0
        jmp nc_out
@active:
        inc nc_tick,x               ; frame timer
        lda nc_tick,x
        cmp nc_rate,x
        bcc @noadv
        lda #0
        sta nc_tick,x
        lda nc_pos,x                ; pos+1 < count ? advance : WRAP for a
        clc                         ;   looping anim, hold for a play-once one
        adc #1
        cmp nc_count,x
        bcc @setpos
        ldy nc_wrap,x
        beq @noadv                  ; play-once -> hold the last frame
        lda #0                      ; looping prop -> back to frame 0
@setpos:
        sta nc_pos,x
@noadv:
        lda nc_first,x              ; frame = first + pos
        clc
        adc nc_pos,x
        tay                         ; Y = frame
        lda #1                      ; active
        jmp nc_out                  ; NOT a fall-through: nc_try_prop was later
                                    ;   inserted between here and nc_out, so the
                                    ;   active path fell into it, hit its rts and
                                    ;   returned without ever publishing the
                                    ;   outputs — nc_pos advanced while
                                    ;   chore_active stayed 0 and the fire sat on
                                    ;   the clamp's frame 1.

; nc_costume: A = the costume slot X's actor wears (ACTOR_COSTUME: 0 = the AC
; default).  Preserves X; the same read as npc_masks' draw path.
nc_costume:
.if GAME_XNPC
        jsr nc_actor_x
.else
        lda $02D8,x
.endif
        and #$0F
        tay
        lda ACTOR_COSTUME_BASE,y
        rts

; nc_try_prop: slot X has no chore.  Resolve the costume's FIRST CX row with the
; NPC_CX_ANY wildcard; if the costume is a chore-only prop (fmt 2) latch that
; range as a LOOPING chore.  Returns A/Z: nonzero = a prop loop was armed (or is
; already armed), zero = ordinary costume, fall back to stand/walk.
;
; Probed once per (slot, actor): the resolve maps banks, so running it every
; tick for every ordinary NPC would be pure waste.  nc_probe is cleared when the
; slot's actor changes (nc_step) and when the room changes (npc_chore_reset).
nc_try_prop:
        lda nc_loop,x               ; already armed -> keep the running loop
        bne @armed                  ;   (re-arming would reset pos every tick)
        lda nc_probe,x              ; else: ticks to wait before retrying
        beq @doprobe
        dec nc_probe,x
        lda #0
@armed:
        rts
@doprobe:
        lda #NPC_CX_ANY
        sta _npc_cx_chore           ; the wildcard ignores facing, so leave it
        jsr nc_costume
        sta _npc_costume_id         ; what it wears, as the chore post resolves
        txa
        pha                         ; save slot across the resolve jsr
        txa                         ; A = slot (fastcall arg)
        jsr _npc_pool_chore_range   ; A = count, _npc_cx_first / _npc_cx_bank set
        tay                         ; Y = count
        pla
        tax                         ; restore slot
        tya
        beq @none                   ; no CX rows -> not curated
        bit _npc_cx_bank            ; ONLY a chore-only prop (bit6) auto-plays;
        bvc @none                   ;   a curated NPC must not gesture unbidden
        tya
        jsr nc_arm                  ; sets nc_loop (prop)
        lda #1
        sta nc_wrap,x               ; a prop's idle loop wraps
        lda #$FE                    ; a sentinel chore that no mailbox posts, so
        sta nc_chore,x              ;   a real post still overrides the loop
        lda #1
        rts
@none:
        ; NOT a prop — *for now*.  This must not latch: the tick runs on every
        ; main-loop pass, including during room entry, when the slot's actor or
        ; _current_room have not settled and the AC lookup legitimately misses.
        ; Latching that single early failure left the campfire permanently
        ; unarmed, so it rendered the clamp's frame 1 forever — a fire in the
        ; right place that never moved.  Retry on a countdown instead.
        lda #NC_PROBE_RETRY
        sta nc_probe,x
        lda #0
        sta nc_loop,x
        rts

; nc_arm: A = count of the row just resolved for slot X -> start it at frame 0
; with its pacing and loop bit (_npc_cx_info), and flag a chore-only prop
; costume (_npc_cx_bank bit6: npc_masks.s blits it through dialogue).
nc_arm:
        sta nc_count,x
        lda _npc_cx_first
        sta nc_first,x
        lda #0
        sta nc_pos,x
        sta nc_tick,x
        sta nc_loop,x
        bit _npc_cx_bank
        bvc :+
        inc nc_loop,x
:       lda _npc_cx_info
        and #$7C                    ; bits 2-6: passes per frame
        lsr
        lsr
        sta nc_rate,x
        lda _npc_cx_info
        rol                         ; bit 7 -> C
        lda #0
        rol
        sta nc_wrap,x
        rts

; nc_out: A = active (0/1), Y = frame, X = slot -> write the slot's flat outputs.
nc_out:
.if GAME_XNPC
        pha                         ; outputs: {active, frame} per slot
        txa
        asl a
        tax
        pla
        sta _npc0_chore_active,x
        tya
        sta _npc0_chore_frame,x
        rts

; nc_actor_x: X = slot -> A = its actor, Z.  X, Y kept.
nc_actor_x:
        cpx #2
        bcs :+
        lda $02D8,x
        rts
:       lda VM_XN_ACTOR-2,x
        rts
.else
        cpx #0
        bne @o1
        sta _npc0_chore_active
        sty _npc0_chore_frame
        rts
@o1:
        sta _npc2_chore_active
        sty _npc2_chore_frame
        rts
.endif

; render_class_lookup was here — removed as dead code (no caller in the
; chore-mapped planted-animation design).  The build-time RC table (bank 8 ROMH
; $A800, build_crt.build_render_class_table) is still emitted; re-add this scanner
; when the sprite-suppression path (a sprite-capable actor switching to a
; planted bitmap, e.g. the ego throw; not built yet) needs the runtime
; (costume,chore)->class lookup.

; -----------------------------------------------------------------------------
; ra_lookup_nth(n): find the n-th (0-based, n in A) planted-bitmap animation
; entry whose room == current_room in the "RA" table (bank 8 ROMH at GAME_RA_ADDR: $AA00, or $B000 on a cart whose OG index moved; built
; by build_crt.build_render_anim_table) and stage its 15-byte config into
; EGO_TEMP_UP ($0340) for the planted player (anim_tick -> anim_npc_tick /
; ego_planted_tick).  Returns 1 in A if found, else 0.
;
; n = $FF stages the EGO's kind-2 row for the room instead (actor EGO_ACTOR):
; the ego's player slot (EGO_SLOT) is not an index into the room's rows, so
; ego_planted_tick and the repaint paths (anim_repaint_column, rc_delta) find
; its row by actor — which is what lets an ego row be `delta`.
;
; EGO_TEMP_UP ($0340) is low RAM (NOT in the $A000-$BFFF ROMH shadow), so the
; stage lands correctly even while bank 8 ROMH is mapped, and the C driver reads
; it right after this returns (bank unmapped) — no persistent cache buffer needed
; (the per-frame re-read costs zero RAM, which is why the dog driver generalised
; to N concurrent animations without new state).
;
; RA entry (16 B): room u8 | costume u8 | actor u8 | kind u8 | payload (12 B).
;   kind 2 (sequences, the only kind since M7): sq_addr u16 | sq_count u8 |
;     rest u8 | presence_obj u16 | listen u8 | flags u8 | init u8 |
;     spot x lo u8 | spot x hi u8 | spot y u8  (flags bit3 RA_SPOT rows only)
;
; SPOT GROUPS: consecutive rows of the room with
; flags bit3 and the same actor are ONE group — they count as one n, so they
; share one player slot.  Each is the actor at one place (spot x/y, game px);
; anim_npc_tick plays the member whose spot matches the actor's position.
; ra_lookup_member stages member ra_member (0-based) of group n;
; ra_lookup_nth stages member 0.
; Staged: entry offsets 1..15 -> EGO_TEMP_UP[0..14] (room dropped; costume/actor/
;   kind kept so the C driver can route).  ACFG() indices in game.c follow.
; Reuses the SEI-guarded sprite-scan ZP temps (non-concurrent).
; -----------------------------------------------------------------------------
RA_ROOM  = $26
RA_FOUND = $27
RA_CNT   = $28
RA_SKIP  = $29
RA_SPOT  = $08                      ; flags bit3: a spot row (group member)

_ra_lookup_nth:
        ldx #0
        stx ra_member
ra_lookup_member:                   ; A = n, ra_member = k
        sta RA_SKIP                 ; n = groups to skip ($FF: the ego's row)
        lda _current_room           ; latch BEFORE mapping (cart-shadow)
        sta RA_ROOM
        lda _ego_costume            ; (cc65 DATA may sit under bank 8's ROMH)
        sta ra_ecos
        lda #0
        sta RA_FOUND
        sta ra_pspot                ; the previous room row was no spot row
        sta ra_fbh                  ; A = 0: no fallback ego row yet
        lda #$FF
        sta ra_g                    ; group index of the current row
        lda ra_member
        sta ra_k

        jsr b8_map                  ; bank 8 ROMH in (RA table, GAME_RA_ADDR)

        lda GAME_RA_ADDR+2          ; entry count
        sta RA_CNT
        lda #<(GAME_RA_ADDR+3)      ; first entry
        sta SRC_PTR
        lda #>(GAME_RA_ADDR+3)
        sta SRC_PTR+1
@loop:
        lda RA_CNT
        bne :+
        jmp @done
:       dec RA_CNT
        ldy #0
        lda (SRC_PTR),y             ; room
        cmp RA_ROOM
        bne @next
        lda RA_SKIP                 ; room matches — is this group n?
        bmi @ego
        ldy #2                      ; an ego row is never an NPC group: the
        lda (SRC_PTR),y             ;   NPC slots skip it (anim_tick), and
        EGO_CMP              ;   counting it cost a room one of its
        bne :+                      ;   MAX_ANIMS places (room 59's three
        iny                         ;   part-4 ego costumes)
        lda (SRC_PTR),y
        cmp #2
        beq @next
:       ldy #11                     ; flags
        lda (SRC_PTR),y
        and #RA_SPOT
        tax                         ; X = this row's spot bit
        beq @newg
        lda ra_pspot                ; a spot row after a spot row of the
        beq @newg                   ;   same actor AND costume continues
        ldy #2                      ;   its group: one actor may have a
        lda (SRC_PTR),y             ;   group per costume (MI1 room 59:
        cmp ra_pact                 ;   LeChuck's punch spots, CO_095, and
        bne @newg                   ;   his squeeze spots, CO_115, share
        dey                         ;   places; the costume gate picks)
        lda (SRC_PTR),y
        cmp ra_pcos
        beq @cont
@newg:  inc ra_g
@cont:  stx ra_pspot
        ldy #2
        lda (SRC_PTR),y
        sta ra_pact
        dey
        lda (SRC_PTR),y
        sta ra_pcos
        lda ra_g
        cmp RA_SKIP
        bcc @next                   ; an earlier group
        bne @gone                   ; past group n: no member k
        lda ra_k                    ; group n: its k-th row
        beq @found
        dec ra_k
@next:
        clc                         ; advance to next entry (16 bytes)
        lda SRC_PTR
        adc #16
        sta SRC_PTR
        bcc @loop
        inc SRC_PTR+1
        jmp @loop
@ego:   ldy #2                      ; n = $FF: the ego's kind-2 row
        lda (SRC_PTR),y             ; actor
        EGO_CMP
        bne @next
        iny
        lda (SRC_PTR),y             ; kind
        cmp #2
        bne @next
        ; A room can hold an ego row per costume (each costume-gated): stage
        ; the one the ego wears.  Wearing none of them (its sprite costume),
        ; stage the row that played last in this room, so its absent path
        ; erases ITS frame (a delta run erases through its own key), else
        ; the room's first ego row.
        ldy #1
        lda (SRC_PTR),y             ; costume
        cmp ra_ecos
        beq @egok
        lda ra_fbh
        bne @next                   ; a fallback is already noted
        lda SRC_PTR
        sta ra_fbl
        lda SRC_PTR+1
        sta ra_fbh
        bne @next                   ; (always: RA is above $0100)
@egok:  lda SRC_PTR
        sta ra_egl
        lda SRC_PTR+1
        sta ra_egh
        lda RA_ROOM
        sta ra_egr
@found:
        ldy #1                      ; stage offsets 1..15 -> EGO_TEMP_UP[0..14]
        ldx #0
@cp:
        lda (SRC_PTR),y
        sta EGO_TEMP_UP,x
        iny
        inx
        cpx #15
        bne @cp
        lda #1
        sta RA_FOUND
@gone:
@done:
        lda RA_FOUND
        bne @out
        lda RA_SKIP
        cmp #$FF
        bne @out                    ; an NPC group lookup: nothing to fall to
        lda ra_egr
        cmp RA_ROOM
        bne :+
        lda ra_egl                  ; the row that played last here
        ldx ra_egh
        bne @fb
:       lda ra_fbl                  ; else the room's first ego row
        ldx ra_fbh
        beq @out
@fb:    sta SRC_PTR
        stx SRC_PTR+1
        jmp @found
@out:
        jsr b8_unmap
        lda RA_FOUND
        ldx #0
        rts
ra_member: .byte 0                  ; member to stage (ra_lookup_member)
ra_k:      .byte 0
ra_g:      .byte 0
ra_pspot:  .byte 0
ra_pact:   .byte 0
ra_pcos:   .byte 0
ra_fbl:    .byte 0                  ; first ego row of the room (fallback)
ra_fbh:    .byte 0
ra_egl:    .byte 0                  ; the ego row that played last ...
ra_egh:    .byte 0
ra_egr:    .byte 0                  ; ... and its room
ra_ecos:   .byte 0                  ; _ego_costume, latched before b8_map

; -----------------------------------------------------------------------------
; Talk animation posts —
; ScummVM actorTalk / stopTalk / runActorTalkScript (actor.cpp).
;
; talk_line_post(A = speaker): a message line is going up.  First stopTalk for
; a talk-anim line still up (a new line replaces it); then, for an actor
; speaker (< 16), post its ACTOR_TALK_START chore and remember it in
; _talk_anim_actor (ScummVM _useTalkAnims + the talking actor).  A narrator
; line (speaker >= 16: $FF or $E0|colour) only does the stopTalk.
; talk_line_end(): the line is gone — post the speaker's ACTOR_TALK_STOP.
; game_change_room forgets _talk_anim_actor without posting (startScene's
; stopTalk runs in the OLD room; its post would leak into the new one).
;
; A post is skipped when the actor's current chore already IS that chore
; (runActorTalkScript's `_frame == f`); otherwise it is a normal chore post
; (romcall.h ACTOR_CHORE*), seen by every chore consumer.  talk_post_ser /
; talk_post_act name the latest talk post so the sprite consumer can ignore
; talk posts until curated sprite talk frames exist (plan §4.6, M5).
; Main loop only ($01=$35: the tables are under the KERNAL).  cc65 fastcall.
; -----------------------------------------------------------------------------
ACTOR_TALK_START = $FA00
ACTOR_TALK_STOP  = $FA10
CHORE_SERIAL     = $1FCD
_talk_anim_actor: .byte $FF     ; actor whose talk anims are up ($FF = none)
talk_post_ser:    .byte 0       ; CHORE_SERIAL of the latest talk post
talk_post_act:    .byte $FF     ; its actor

_talk_line_post:
        pha
        jsr _talk_line_end
        pla
        cmp #16
        bcs tlp_rts                 ; narrator: no talk anims
        tax
        stx _talk_anim_actor
        lda ACTOR_TALK_START,x
        bcc tlp_post                ; (always: C clear from the cmp)
_talk_line_end:
        ldx _talk_anim_actor
        bmi tlp_rts                 ; no talk-anim line up
        lda #$FF
        sta _talk_anim_actor
        lda ACTOR_TALK_STOP,x
tlp_post:                           ; X = actor, A = chore
        cmp ACTOR_CHORE,x
        beq tlp_rts                 ; already that chore (ScummVM _frame == f)
        sta ACTOR_CHORE,x
        inc CHORE_SERIAL
        lda CHORE_SERIAL
        sta ACTOR_CHORE_SER,x
        sta talk_post_ser
        stx talk_post_act
.if GAME_LIMB_COMP
        and #7                      ; limb compositor post ring (romcall.h
        tay                         ; LC_RING_*), at CHORE_SERIAL & 7
        txa
        sta $FFE3,y                 ; LC_RING_ACT
        lda ACTOR_CHORE,x
        sta $FFEB,y                 ; LC_RING_CHORE
.endif
tlp_rts:
        rts

; -----------------------------------------------------------------------------
; anim_new_chore(slot) -> A = the chore posted for the staged entry's actor
; ($0341, CFG_ACTOR) since this slot last looked, else ACTOR_CHORE_NONE.
;
; "Since it last looked" is the actor's ACTOR_CHORE_SER against the slot's
; copy in _anim_seen.  The FIRST look after a room change (_anim_seeded bit
; clear) returns whatever chore is already there — game_change_room cleared
; the table before the entry script ran, so that is a post from this room's
; entry script, never a leftover from an earlier visit.  An actor >= 16 (no
; table entry) never has a post.  Called once per slot per pass by anim_tick,
; right after ra_lookup_nth staged the entry, at $01=$35.
; Input: A = slot (cc65 __fastcall__).  Output: A = chore, X = 0.
; -----------------------------------------------------------------------------
_anim_new_chore:
        tax                         ; X = slot
        ldy $0341                   ; Y = staged CFG_ACTOR
        cpy #16
        bcs @none
        lda _anim_seeded
        and cm_bittab,x
        beq @first                  ; first look in this room
        lda ACTOR_CHORE_SER,y
        cmp _anim_seen,x
        beq @none                   ; nothing posted since the last look
        bne @take                   ; (always)
@first: lda _anim_seeded
        ora cm_bittab,x
        sta _anim_seeded
        lda ACTOR_CHORE_SER,y
@take:  sta _anim_seen,x
        lda ACTOR_CHORE,y
        ldx #0
        rts
@none:  lda #ACTOR_CHORE_NONE
        ldx #0
        rts

; -----------------------------------------------------------------------------
; anim_seq_player(slot): the kind-2 planted-actor player (game.c anim_tick).
; A planted (bitmap) actor
; plays the frame SEQUENCE baked for each script-posted animate(actor, chore)
; — looping, once-and-hold, or once-then-rest, one costume step per `tick`
; main-loop passes — and otherwise its REST sequence.  Replaces the kind-1
; handler anim_chore_mapped (one held frame per chore + a looping idle); the
; build emits every NPC chore_map entry as kind 2, so the pirate, the guard
; dogs and the bar pirates play unchanged through this.
;
; Reads the RA row STAGED at $0340 by ra_lookup_nth (kind-2 layout:
;   $0341 actor | $0343/4 sq_addr | $0345 sq_count | $0346 rest (SQ index,
;   $FF none) | $0347/8 presence_obj | $0349 listen | $034A flags)
; and stages one SQ row at a time at $0370 (sq_stage / sq_find):
;   $0370 chore | $0371/2 obj | $0373 frames (bit7 single-blit) | $0374 tick |
;   $0375 mode (bits0-1: 0 loop 1 once-hold 2 once-rest 3 once-clear;
;   bit2 overlay).
; Per-slot state in _anim_state (BSS, X = slot): AS_SEQ = SQ index+1 of the
; playing sequence (0 none), AS_FRAME, AS_TICK, AS_DLO/DHI = the object on
; screen (0 none), AS_DSEQ = the sequence that drew it (+1, bit7 = overlay).
;
; Rest frame 0 is on screen before the player ever draws: the room entry
; draw paints it (default-ON) or the presence hook does (presence_obj IS
; rest frame 0, drain_putact.s).  So the first start of
; the rest sequence is SILENT — it only records what is there — except for a
; room-gated row (flags bit1) the player itself erased when the actor left.
; An overlay frame is baked as a diff against rest frame 0, so erasing it
; restores the rest pose: the player then treats rest frame 0 as drawn.
;
; ZP-FREE across the draw calls (registers + LOWCODE scratch + $034x/$035x),
; like anim_chore_mapped was: _objimg_draw/erase_object clobber ZP $22-$32,
; and the music IRQ may land anywhere.  SRC_PTR is used only under the bank
; map in sq_stage/sq_find.  Input: A = slot (cc65 __fastcall__).
; -----------------------------------------------------------------------------
ACTOR_ROOM_TABLE = $CEE6            ; romcall.h: actor -> room
ACTOR_COSTUME_BASE = $FFC3          ; romcall.h: actor -> costume (0 = never set)
; (the ego is EGO_* of ego_bound.inc: actor 1, or VM_EGO_BOUND)
ANIM_SLOTS = 7                      ; game.c ANIM_SLOTS: 6 NPC slots + the ego's
EGO_SLOT   = 6                      ; ego_planted_tick's slot
AS_SEQ   = _anim_state + 1 + ANIM_SLOTS*2   ; game.c layout (1 + slots*2,
AS_FRAME = AS_SEQ + ANIM_SLOTS              ;   then six arrays of
AS_TICK  = AS_FRAME + ANIM_SLOTS            ;   ANIM_SLOTS bytes)
AS_DLO   = AS_TICK + ANIM_SLOTS
AS_DHI   = AS_DLO + ANIM_SLOTS
AS_DSEQ  = AS_DHI + ANIM_SLOTS
SQ_NO_REST   = $FF
SQ_MODE_OVL  = $04
SQ_MODE_DELTA = $08                 ; a key frame + per-frame deltas run
RA_FLAG_COSTUME = $01
RA_FLAG_ROOM = $02
RA_FLAG_UNIFY = $04
MSG_GUARD_LO = $09D6                ; romcall.h: first text row, $FF = no message
SQ_ROW   = $0370                    ; staged SQ row: EGO_TEMP_UP scratch
SQ_OBJ   = $0371                    ;   ($0340-$037E; the RA row sits at
SQ_FRAMES = $0373                   ;   $0340-$034E, the walkbox temps that
SQ_TICK  = $0374                    ;   share the page are never live here)
SQ_MODE  = $0375

_anim_seq_player:
        sta sp_slot
        lda sp_force                ; anim_npc_tick's spot verdict: the
        beq :+                      ;   actor stands at none of its group's
        jmp @absent                 ;   spots (or a member is handing over)
:       ; --- presence gate ($0347/8; 0 = ungated) ------------------------
        jsr has_pres
        beq @gates
        lda $0347
        ldx $0348
        jsr _obj_get_state_val
        cmp #0                      ; (the helper ends `ldx #0`: Z is stale)
        bne @gates
        jmp @absent
@gates: ; --- room gate (flags bit1): actor_room[actor] == current room --
        lda $034A
        and #RA_FLAG_ROOM
        beq @cgate
        ldx $0341
        lda ACTOR_ROOM_TABLE,x
        cmp _current_room
        beq @cgate
        jmp @absent
@cgate: ; --- costume gate (flags bit0): the actor wears the row's costume
        ; ($0340) — the ego's throw costume (design_sprite_bitmap_actor_
        ; switch.md 5e).  The ego's costume is _ego_costume; an NPC's is the
        ; per-actor table, where 0 = never set = the AC default (the row's).
        lda $034A
        and #RA_FLAG_COSTUME
        beq @present
        ldx $0341
        lda _ego_costume
        EGO_CPX
        beq :+
        lda ACTOR_COSTUME_BASE,x
        beq @present
:       cmp $0340
        beq @present
        jmp @absent
@present:
        lda #1
        sta _anim_present
        ldx sp_slot
        lda _anim_seeded            ; first look in this room? (sampled
        and cm_bittab,x             ;   before anim_new_chore sets the bit)
        sta sp_first
        lda $0349                   ; listen: another actor's chores drive
        beq :+                      ;   this row (the meat follows the ego)
        sta $0341
:       lda AS_SEQ,x
        bne @have
        ; nothing playing: establish the rest sequence first, so a chore
        ; posted this very pass erases the rest pose before drawing.  The
        ; start is SILENT (rest frame 0 is already on screen: default-ON at
        ; room entry, or hook-drawn) unless the row is room-gated and this is
        ; not the first look — then we erased it ourselves and show() draws.
        lda $0346
        cmp #SQ_NO_REST
        beq @have
        jsr has_pres
        bne @up                     ; the presence hook drew it
        lda sp_first
        bne @hidden                 ; not the first look: we erased it
        lda $034A
        and #RA_FLAG_ROOM
        beq @up                     ; not room-gated: default-ON
@hidden:                            ; rest frame 0 is NOT on screen.  A baked
        jsr full_post               ;   full-figure chore posted this pass
        bcs @have                   ;   (dressed and animated in one slice)
        jsr rest0                   ;   replaces it undrawn: drawn, it would
        jmp @drawrest               ;   flash for one pass
@up:    jsr rest0
        jsr set_drawn               ; record it as drawn; show() then
@drawrest:                          ;   finds the target on screen
        jsr show
@have:  ; --- a new post for the watched actor? ---------------------------
        lda sp_slot
        jsr _anim_new_chore
        cmp #ACTOR_CHORE_NONE
        beq @advance
        jsr sq_find                 ; A = SQ index+1 with that chore, or 0
        bne @start
        ; Unbaked chore: hold what is shown — unless it is the row's INIT
        ; chore (RA byte 12, staged at $034B; $FF = none, always $FF when
        ; the row has no rest): the rest sequence IS the init chore's anim
        ; (ScummVM startAnimActor(_initFrame)), so it restarts.  The
        ; room-28 pirates' TalkAnimNr(7,1) ends every line on chore 1.
        lda sp_tmp                  ; the posted chore (sq_find)
        cmp $034B
        bne @advance
        lda $0346
        clc
        adc #1
@start: jsr start_seq
        jmp @show
@advance:
        ldx sp_slot
        lda AS_SEQ,x
        bne :+
        sta _anim_present           ; nothing playing and no rest: nothing of
        rts                         ;   this row is on screen, so the actor is
                                    ;   not planted (the ego stays a sprite
                                    ;   until a baked chore is posted)
:       sec
        sbc #1
        jsr sq_stage                ; the playing row
        lda SQ_FRAMES
        and #$7F
        sta sp_frames
        cmp #2
        bcs :+
        lda SQ_MODE                 ; one frame: a looping one (a rest) has
        and #3                      ;   nothing to advance; a once-run (a
        bne :+                      ;   group walk's blank) still ends after
        rts                         ;   its tick, as a longer run would
:       ldx sp_slot
        inc AS_TICK,x
        lda AS_TICK,x
        cmp SQ_TICK
        bcs :+
        rts
:       lda #0
        sta AS_TICK,x
        inc AS_FRAME,x
        lda AS_FRAME,x
        cmp sp_frames
        bcc @show
        ; end of the run
        lda SQ_MODE
        and #3
        bne :+
        sta AS_FRAME,x              ; loop: frame 0
        beq @show
:       cmp #1
        beq @hold
        cmp #3
        bne @torest
        ; once-then-clear: the costume anim's last step draws nothing (the
        ; ego vanishing into the cannon, the smoke gone): hold the end with
        ; this row's frame off the screen.  The actor stays planted (AS_SEQ
        ; is kept), so a sprite actor does not reappear.  Re-run every pass
        ; like the hold; once cleared it is a no-op.
        dec AS_FRAME,x
        lda AS_DLO,x
        ora AS_DHI,x
        beq @cret
        lda AS_DSEQ,x
        bpl :+
        jmp drop_overlay            ; an overlay's erase leaves the rest pose
:       jsr erase_drawn
        ldx sp_slot
        lda #0
        sta AS_DLO,x
        sta AS_DHI,x
        sta AS_DSEQ,x
@cret:  rts
@torest:
        lda $0346                   ; once-then-rest
        cmp #SQ_NO_REST
        beq @hold
        clc
        adc #1
        jsr start_seq
        jmp @show
@hold:  dec AS_FRAME,x              ; once-and-hold: stay on the last frame
        rts
@show:
        ldx sp_slot
        lda AS_FRAME,x
        jsr obj_of
        jmp show

; --- the actor is out of the room: take our frame off the screen ----------
; The presence object is the hook's to erase (it already did, through the
; state pipeline); anything else we drew goes here, an overlay first (its
; erase leaves rest frame 0, which then goes too unless it is the hook's).
@absent:
        ldx sp_slot
        lda #0
        sta _anim_present
        sta AS_SEQ,x
        lda AS_DLO,x
        ora AS_DHI,x
        beq @aret
        lda AS_DSEQ,x
        bpl :+
        jsr drop_overlay
:       ldx sp_slot
        lda AS_DLO,x
        cmp $0347
        bne :+
        lda AS_DHI,x
        cmp $0348
        beq @aclr                   ; the presence object: not ours to erase
:       jsr erase_drawn
@aclr:  ldx sp_slot
        lda #0
        sta AS_DLO,x
        sta AS_DHI,x
        sta AS_DSEQ,x
@aret:  bit sp_force                ; bit6: a spot group at none of its
        bvc :+                      ;   spots drops the posts meanwhile, so
        lda sp_slot                 ;   arriving never replays a stale talk
        jsr _anim_new_chore         ;   chore (the take-off, bit7, keeps them)
:       rts

; rest0: this slot starts the rest sequence; sp_obj = its frame 0
rest0:  lda $0346
        clc
        adc #1
        jsr start_seq
        lda #0
        jmp obj_of

; full_post: C set when what _anim_new_chore would take next is a chore with
; a baked sequence that is not an overlay (that row staged).  Takes nothing.
full_post:
        ldx sp_slot
        ldy $0341
        cpy #16
        bcs @no
        lda _anim_seeded
        and cm_bittab,x
        beq @get                    ; first look: the post counts (as there)
        lda ACTOR_CHORE_SER,y
        cmp _anim_seen,x
        beq @no
@get:   lda ACTOR_CHORE,y
        cmp #ACTOR_CHORE_NONE
        beq @no
        jsr sq_find
        beq @no
        lda SQ_MODE
        and #SQ_MODE_OVL
        bne @no
        sec
        rts
@no:    clc
        rts

; has_pres: Z clear when the row has a presence object ($0347/8 != 0)
has_pres:
        lda $0347
        ora $0348
        rts

; start_seq: A = SQ index+1 -> this slot plays it from frame 0 (row staged).
start_seq:
        ldx sp_slot
        sta AS_SEQ,x
        lda #0
        sta AS_FRAME,x
        sta AS_TICK,x
        lda AS_SEQ,x
        sec
        sbc #1
        ; fall through
; sq_stage: A = SQ index -> copy that row of this RA row's run to $0370.
sq_stage:
        sta sp_srow
        jsr sq_first
        ldx sp_srow
        beq sq_copy
@adv:   jsr sq_next
        dex
        bne @adv
        ; fall through
; sq_copy: stage the row at (SRC_PTR) and unmap bank 8
sq_copy:
        ldy #5
@l:     lda (SRC_PTR),y
        sta SQ_ROW,y
        dey
        bpl @l
        jmp b8_unmap
; sq_find: A = chore -> A = SQ index+1 of this RA row's sequence for it (row
; staged), or 0 (Z set) when no sequence is baked for that chore.
sq_find:
        sta sp_tmp
        jsr sq_first
        ldx #0
@loop:  cpx $0345
        beq @none
        ldy #0
        lda (SRC_PTR),y
        cmp sp_tmp
        beq @hit
        jsr sq_next
        inx
        bne @loop                   ; (always)
@hit:   stx sp_srow
        jsr sq_copy
        ldx sp_srow
        inx
        txa
        rts
@none:  jsr b8_unmap
        lda #0
        rts
; sq_first: bank 8 in, SRC_PTR = this RA row's first SQ row ($0343/4)
sq_first:
        jsr b8_map
        lda $0343
        sta SRC_PTR
        lda $0344
        sta SRC_PTR+1
        rts
sq_next:                            ; SRC_PTR += 6
        clc
        lda SRC_PTR
        adc #6
        sta SRC_PTR
        bcc :+
        inc SRC_PTR+1
:       rts
; b8_map / b8_unmap: bank 8 ROMH ($A000-$BFFF) in and out, interrupts off
; in between (the music IRQ banks for itself).  Scratch, not the stack, so
; callers can be subroutines.
b8_map:
        php
        pla
        sta sp_p
        sei
        lda $01
        sta sp_01
        lda #$37
        sta $01
        lda #8
        sta EASYFLASH_BANK
        lda #$07
        sta EASYFLASH_CTRL
        rts
b8_unmap:
        lda #$04
        sta EASYFLASH_CTRL          ; game EF mode (unmap bank 8 ROMH)
        lda sp_01
        sta $01
        lda sp_p
        pha
        plp
        rts

; obj_of: A = frame -> sp_obj = the object that frame of the STAGED row
; (sp_srow) draws: obj + frame, except rest frame 0 of a presence-gated row,
; which is the presence object itself (its run's obj+0 is never rendered).
obj_of:
        sta sp_obj
        bne @plain
        jsr has_pres
        beq @plain
        lda sp_srow
        cmp $0346
        bne @plain
        lda $0347
        sta sp_obj
        lda $0348
        sta sp_obj+1
        rts
@plain: lda sp_obj
        clc
        adc SQ_OBJ
        sta sp_obj
        lda SQ_OBJ+1
        adc #0
        sta sp_obj+1
        rts

; set_drawn: this slot's drawn object = sp_obj, drawn by the playing
; sequence (no overlay).  X = slot on return.
set_drawn:
        ldx sp_slot
        lda sp_obj
        sta AS_DLO,x
        lda sp_obj+1
        sta AS_DHI,x
        lda AS_SEQ,x
        sta AS_DSEQ,x
        rts

; drop_overlay: erase the overlay this slot shows; what is left is rest
; frame 0, so record that as drawn (by the rest sequence).
drop_overlay:
        jsr erase_drawn
        lda $0346
        jsr sq_stage
        lda #0
        jsr obj_of
        jsr set_drawn
        lda $0346
        clc
        adc #1
        sta AS_DSEQ,x
        rts

; -----------------------------------------------------------------------------
; anim_repaint_column(col) — repaint the planted player's frames after the view
; was refilled from the bare room: col = the global column a coarse scroll just
; loaded (main_loop.s), or $FF for the whole window (setCameraAt's reload).
;
; The refill brings back default-ON and state-drawn objects only.  A room-gated
; rest frame is neither (it is never default-ON, and no object state says it
; is up), nor is any chore frame, so a figure that was off-screen when the
; player drew it, or scrolled out and back, came back as bare chair — the
; voodoo lady (room 29, x 360, out of view at the door) until her hands-up
; overlay drew over nothing.  Each slot's drawn object (AS_DLO/DHI) goes back
; on, and under an overlay rest frame 0 goes first (drop_overlay's lookup).
; Main-loop only, like the player.  cc65 __fastcall__: A = col.
;
; HICODE: entered only from the main loop, never from ROM-side code or an
; IRQ (c64_4000.cfg eligibility rules).  Every callee that maps a cart bank
; (ra_lookup_nth, sq_stage, the objimg draws) restores $01 before returning,
; so control comes back to $E000 with the KERNAL banked out.
; -----------------------------------------------------------------------------
.segment "HICODE"
_anim_repaint_column:
        tax                         ; X = col
        lda #$FF                    ; every slot
        bne rc_go                   ; (always)
; anim_text_repaint() — bmptext_restore just put back the full-width rows it
; saved under a message, over whatever a planted frame drew there meanwhile:
; a figure that settled into a held pose under a line of text lost the top of
; it until its next change.  Redraw the slots show() flagged while a message was
; up (txt_slots), whole, before a replacing message saves those rows again.
; Called from bmptext_restore (main loop only, like the column repaint).
; Delta runs are left alone, as in the erase repaint: replaying a key and its
; deltas draws the whole run on screen again (Loom room 45: the bishop tore
; apart twice when "EeeaaarrrRRRGH!" went away), and the text tee
; (gfx/objimg_draw.s objimg_tee_lo) already wrote their cells into the rows the
; restore puts back; a delta run redraws itself on its next frame anyway.
_anim_text_repaint:
        lda txt_slots
        beq rc_ret
        ldx #0
        stx txt_slots
        dex                         ; X = $FF: wherever visible
        inc rp_skipd
        jsr rc_go
        dec rp_skipd
        rts
rc_go:  sta rc_mask
        stx rc_col
        lda _anim_state             ; the slots still describe another room
        cmp _current_room           ;   until the player's first pass here
        bne rc_ret
        lda #ANIM_SLOTS-1
        sta sp_slot
@slot:  ldx sp_slot
        lda rc_mask
        and cm_bittab,x
        beq @next
        lda AS_DLO,x
        ora AS_DHI,x
        beq @next
        lda AS_DSEQ,x
        bpl @top
        jsr slot_row                ; an overlay is up: rest frame 0 first
        cmp #0
        beq @top
        lda $0346
        jsr sq_stage
        lda #0
        jsr obj_of
        lda sp_obj
        ldx sp_obj+1
        jsr rc_draw
@top:   jsr rc_delta                ; C set: a delta run, repainted
        bcs @next
        ldx sp_slot
        lda AS_DLO,x
        pha
        lda AS_DHI,x
        tax
        pla
        jsr rc_draw
@next:  dec sp_slot
        bpl @slot
rc_ret: rts
; rc_draw: A/X = object -> drawn in column rc_col ($FF: wherever visible)
rc_draw:
        ldy rc_col
        cpy #$FF
        bne :+
        jmp _objimg_draw_object
:       sty OID_POS_COL
        jmp _objimg_draw_object_col
OID_POS_COL = $35                   ; gfx/objimg_draw.s (OID_SCRATCH+19)
rc_col: .byte 0
rc_mask: .byte 0                    ; slots to repaint (cm_bittab bits)

; -----------------------------------------------------------------------------
; anim_repaint_erased(): end of anim_tick.  A planted frame's erase restores the
; background it was baked over -- the bare room, without the other planted
; figures standing in its cells -- so overlapping rows lost the overlap (MI1
; room 59: LeChuck vanished while the grog-machine row stood Guybrush up).
; When any slot erased this pass, redraw every other slot's current frame (the
; column/text repaint machinery) -- except delta runs: replaying a key and its
; deltas draws the whole run on screen, so every erase nearby replayed it (MI1
; room 59: the grog-machine crash looped while LeChuck's landing played).  A
; delta run redraws itself on its next frame.  Main loop, HICODE.
; -----------------------------------------------------------------------------
_anim_repaint_erased:
        lda rp_erased
        beq @r
        lda #0
        sta rp_erased
        inc rp_skipd
        lda #$FF
        tax
        jsr rc_go
        dec rp_skipd
@r:     rts
rp_erased: .byte 0
rp_skipd:  .byte 0
txt_slots: .byte 0                  ; slots drawn while a message was up

; -----------------------------------------------------------------------------
; ego_chore_tick: the ego's curated sprite chore — the third consumer of the
; chore table, next to the two NPC slots (nc_step), so `animate(ego, N)` plays
; the frames curated for the costume the ego wears (room 48's pole climb, CO_035
; chores 6/7).  Same rules as a slot: a new post (re)starts a curated chore, an
; uncurated one ends it, the CX row gives pacing and loop/hold, walking ends it;
; and since the ego changes costume in place, so does a costume (SCUMM
; setCostume) or room change.  ego_pool_frame shows ec_frame while ec_chore is
; set.  Talk posts are skipped: the ego talks with its own frames.
; HICODE: reached only from npc_chore_tick on the main loop; the resolve
; (LOWCODE) restores $01 before returning here.
; -----------------------------------------------------------------------------
.if GAME_EGO_DYNAMIC
; The ego object was handed to another actor: end its curated chore, and take
; the new actor's last post as seen (it belongs to its time as an NPC).
.export ego_chore_forget
ego_chore_forget:
        ldy VM_EGO_BOUND
        lda ACTOR_CHORE_SER,y
        sta ec_seen
        lda #$FF
        sta ec_chore
        rts
.endif
ego_chore_tick:
        lda ec_chore
        cmp #$FF
        beq @post
        lda _ego_costume
        cmp ec_cost
        bne @end
        lda _current_room
        cmp ec_room
        bne @end
        lda _walking
        beq @post
@end:   lda #$FF
        sta ec_chore
        rts
@post:  EGO_LDY
        lda ACTOR_CHORE_SER,y
        cmp ec_seen
        beq @adv                    ; nothing posted since the last look
        sta ec_seen
        cmp talk_post_ser
        bne :+
        cpy talk_post_act
        beq @adv
:       lda ACTOR_CHORE,y
        cmp #ACTOR_CHORE_NONE
        beq @adv
        sta _npc_cx_chore
        jsr ego_chore_range         ; A = frame count (Z is NOT set from it)
        cmp #0
        beq @end                    ; not curated: back to stand/walk
        sta ec_count
        lda _npc_cx_first
        sta ec_first
        lda _npc_cx_info
        and #$7C                    ; bits 2-6: passes per frame
        lsr
        lsr
        sta ec_rate
        lda _npc_cx_info
        rol                         ; bit 7 (loop) -> C
        lda #0
        rol
        sta ec_wrap
        lda #0
        sta ec_pos
        sta ec_tick
        lda _npc_cx_chore
        sta ec_chore
        lda _ego_costume
        sta ec_cost
        lda _current_room
        sta ec_room
        jmp @show
@adv:   lda ec_chore
        cmp #$FF
        beq @rts
        inc ec_tick
        lda ec_tick
        cmp ec_rate
        bcc @show
        lda #0
        sta ec_tick
        lda ec_pos                  ; pos+1 < count ? advance : wrap a loop,
        clc                         ;   hold a play-once anim's last frame
        adc #1
        cmp ec_count
        bcc @set
        ldy ec_wrap
        beq @show
        lda #0
@set:   sta ec_pos
@show:  lda ec_first
        clc
        adc ec_pos
        sta ec_frame
@rts:   rts

; ego_chore_range: _npc_cx_chore -> A = curated frame count for the costume the
; ego wears, at its facing (_npc_cx_first/_info as npc_pool_chore_range).
ego_chore_range:
        lda _current_room           ; latch BEFORE mapping
        sta CXR_ROOM
        lda _npc_cx_chore
        sta CXR_CHORE
        lda _ego_facing
        sta CXR_FACE
        lda _ego_costume            ; the override path: no AC scan, no slot
        sta CXR_OVR
        jmp cxr_map

ec_chore:  .byte $FF                ; playing chore ($FF = none)
ec_frame:  .byte 0                  ; its pool frame now (first + pos)
ec_first:  .byte 0
ec_count:  .byte 0
ec_pos:    .byte 0
ec_tick:   .byte 0
ec_rate:   .byte 1
ec_wrap:   .byte 0
ec_seen:   .byte 0                  ; ACTOR_CHORE_SER[ego] at the last look
ec_cost:   .byte 0                  ; costume / room it was resolved in
ec_room:   .byte 0
.segment "LOWCODE"

; tgt_drawn: Z set when sp_tgt is this slot's drawn object (X = slot)
tgt_drawn:
        ldx sp_slot
        lda sp_tgt
        cmp AS_DLO,x
        bne :+
        lda sp_tgt+1
        cmp AS_DHI,x
:       rts

; show: make sp_obj (a frame of the staged row) the object on screen for
; this slot.  Erase-then-draw, except: a single-blit run (frames bit7, or
; flags bit2 for the whole row) where the next frame covers the current one
; whole; an overlay target, which draws OVER the rest pose; and an overlay
; currently shown, whose erase restores rest frame 0 (which may already be
; the target).
show:
        lda sp_obj
        sta sp_tgt
        lda sp_obj+1
        sta sp_tgt+1
        lda SQ_MODE
        and #SQ_MODE_OVL
        beq :+
        lda #$80
:       sta sp_tovl
        jsr tgt_drawn
        bne @diff
        rts                         ; already on screen
@diff:  lda AS_DLO,x
        ora AS_DHI,x
        beq @draw                   ; nothing of ours is drawn
        lda $034A
        and #RA_FLAG_UNIFY
        bne @draw
        lda AS_DSEQ,x
        and #$7F
        cmp AS_SEQ,x
        bne :+
        bit SQ_FRAMES
        bmi @draw                   ; same run, single-blit swap
:       lda AS_DSEQ,x
        bpl @plain
        jsr drop_overlay            ; an overlay is up: off it comes, and
        jsr tgt_drawn               ;   rest frame 0 may be the target
        bne @plain
        rts
@plain: lda sp_tovl
        bne @draw                   ; an overlay draws over what is there
        jsr erase_drawn
@draw:  lda sp_tgt
        ldx sp_tgt+1
        jsr _objimg_draw_object
        ldx sp_slot
        lda MSG_GUARD_LO            ; a message is up: its restore will put
        cmp #$FF                    ;   back the rows it saved, over this
        beq :+                      ;   frame (anim_text_repaint redraws it)
        lda txt_slots
        ora cm_bittab,x
        sta txt_slots
:
        lda sp_tgt
        sta AS_DLO,x
        lda sp_tgt+1
        sta AS_DHI,x
        lda AS_SEQ,x
        ora sp_tovl
        sta AS_DSEQ,x
        rts
; rc_delta (anim_repaint_column, main loop only): when this slot's drawn
; frame is from a DELTA run, draw the run's key frame and each delta up to the
; one on screen, return C set; else C clear.  The frame index is AS_DLO - the
; run's obj (a run is < 128 frames, so a mismatch draws the key alone).
; LOWCODE, not HICODE: HITAIL is the tighter one.
rc_delta:
        ldx sp_slot
        lda AS_DSEQ,x
        beq @no
        bmi @no                     ; an overlay is never a delta run
        jsr slot_row
        cmp #0
        beq @no
        ldx sp_slot
        lda AS_DSEQ,x
        sec
        sbc #1
        jsr sq_stage
        lda SQ_MODE
        and #SQ_MODE_DELTA
        beq @no
        lda rp_skipd                ; the erase repaint: a delta run is left
        bne @yes                    ;   alone (replaying it is visible)
        ldx sp_slot
        lda AS_DLO,x
        sec
        sbc SQ_OBJ
        sta rc_n                    ; deltas after the key
        lda SQ_OBJ
        sta rc_obj
        lda SQ_OBJ+1
        sta rc_obj+1
@d:     lda rc_obj
        ldx rc_obj+1
        jsr rc_draw
        dec rc_n
        bmi @yes
        inc rc_obj
        bne @d
        inc rc_obj+1
        bne @d                      ; (always)
@yes:   sec
        rts
@no:    clc
        rts
rc_obj: .word 0
rc_n:   .byte 0

; slot_row: X = player slot -> stage its RA row (ra_lookup_nth), A = found.
; An NPC slot is the n-th row of the room; the ego's slot is found by actor.
slot_row:
        txa
        cpx #EGO_SLOT
        bne :+
        lda #$FF
        jmp _ra_lookup_nth
:       pha                         ; the member this slot plays (spot group)
        asl a
        tay
        lda AS_ROWX,y
        beq :+
        sec
        sbc #1
:       sta ra_member
        pla
        jmp ra_lookup_member

; erase the object this slot has on screen (AS_DLO/DHI, nonzero).  A frame
; of a DELTA run (SQ mode bit 3) holds only what changed since the frame
; before it, so the run is erased through its key frame, obj+0, which covers
; every cell the run draws (gen_actor_patches._bake_delta).  Restages the SQ
; row: callers read nothing staged after the erase.
erase_drawn:
        inc rp_erased               ; anim_repaint_erased repaints the others
        ldx sp_slot
        lda AS_DSEQ,x
        beq @obj
        bmi @obj                    ; an overlay is never a delta run
        sec
        sbc #1
        jsr sq_stage                ; the run that drew it
        lda SQ_MODE
        and #SQ_MODE_DELTA
        beq @obj
        lda SQ_OBJ
        ldx SQ_OBJ+1
        jmp _objimg_erase_object
@obj:   ldx sp_slot
        lda AS_DLO,x
        pha
        lda AS_DHI,x
        tax
        pla
        jmp _objimg_erase_object


sp_slot:   .byte 0                 ; LOWCODE scratch (main-loop only; survives
sp_first:  .byte 0                 ;   the objimg calls' ZP clobber)
sp_frames: .byte 0
sp_srow:   .byte 0                 ; SQ index of the staged row
sp_tmp:    .byte 0
sp_p:      .byte 0
sp_01:     .byte 0
sp_obj:    .word 0                 ; obj_of result
sp_tgt:    .word 0                 ; show target
sp_tovl:   .byte 0                 ; $80 when the show target is an overlay
cm_bittab:
        .byte 1, 2, 4, 8, 16, 32, 64, 128

; -----------------------------------------------------------------------------
; ego_planted_tick() -> A = 1 if the ego renders as a planted bitmap this pass
; (the caller, update_actor, then hides the ego's hardware sprites), else 0.
; The ego's kind-2 row for the
; current room (actor EGO_ACTOR; costume-gated, flags bit0) is played by the
; same sequence player as the NPCs, on its own slot (EGO_SLOT).  Planted =
; the player found the ego present (wearing the row's costume) AND the row
; has something to show: its rest sequence, or (a row with no rest) a baked
; chore playing — so room 51's cannon row leaves the helmet scene, same
; costume at another spot, to the sprite.  When he is not present, the
; player's absent path takes its frame off the screen.  Runs from
; update_actor, so the sprite decision and the bitmap stay in the same pass.
; Replaces ego_throw_tick (one held frame base+chore, kind 1).  cc65 fastcall.
; -----------------------------------------------------------------------------
_ego_planted_tick:
        lda #0
        sta _anim_present
        lda #$FF                    ; the ego's kind-2 row for this room
        jsr _ra_lookup_nth
        cmp #0
        beq @none
        lda #EGO_SLOT
        jsr _anim_seq_player
        lda _anim_present
@none:  ldx #0
        rts
_anim_present:  .byte 0             ; the player's last verdict (1 = present)

; -----------------------------------------------------------------------------
; anim_npc_tick(slot): play the staged NPC row (anim_seq_player), then record
; whether its actor is SHOWN as a planted bitmap now (ANIM_PLANTED[actor],
; game.c anim_planted) and, if it is, release any NPC sprite slot it holds
; (rule 2): a bitmap actor needs no hardware sprite, and the freed slot goes
; to an actor in the room that is waiting for one (actor_pos.s
; apos_slot_clear -> drain_putact.s _npc_seed_room_slots, which skips actors
; flagged here).  Room 51: the flier lands as a bitmap, so the Fettuccini
; brother he had pushed out of slot 1 comes back.  Main loop, cc65 fastcall.
; -----------------------------------------------------------------------------
ANIM_PLANTED = _anim_state + 1 + ANIM_SLOTS*8   ; game.c anim_planted[16]
NPC_SLOT0_ACTOR = $02D8
NPC_SLOT1_ACTOR = $02D9
VM_NPC0_WALK_ACTIVE = $02D6       ; romcall.h: 1 while slot 0 walks ($02D7 slot 1)
_anim_npc_tick:
        sta anp_slot
        ldx $0341                   ; the row's actor (before `listen` may
        stx anp_actor               ;   overwrite $0341 inside the player)
        lda $034A
        and #RA_SPOT
        beq @play
        jsr spot_select             ; C=1: at none of the group's spots
        lda #0
        bcc :+
        lda #$40                    ; absent + drop the posts
:       sta sp_force
@play:  lda anp_slot
        jsr _anim_seq_player
        lda #0
        sta sp_force
        ldx anp_actor
        cpx #16
        bcs @rts
        lda _anim_present
        beq @rts                    ; OR the verdict in: an actor can own
        ora ANIM_PLANTED,x          ;   several rows (one per costume), and
        sta ANIM_PLANTED,x          ;   any one shown makes it planted
        txa
        ldy #0
        cmp NPC_SLOT0_ACTOR
        beq @rel
        iny
        cmp NPC_SLOT1_ACTOR
        bne @rts
@rel:   ldx VM_NPC0_WALK_ACTIVE,y   ; a WALKING actor keeps its slot: a script
        bne @rts                    ;   may be waiting on that slot's walk, and
                                    ;   clearing it mid-walk left the wait
                                    ;   pending forever (Loom room 20, LS_217:
                                    ;   a worker starts his walk on a planted
                                    ;   spot).  Rule 2 applies once he stops.
        jmp apos_slot_clear         ; A = actor (HICODE; main loop only)
@rts:   rts
anp_actor:      .byte 0
anp_slot:       .byte 0

.segment "HICODE"                   ; main loop only, $01=$35, never ROM-side or IRQ
;-----------------------------------------------------------------------------
; anim_planted_begin / anim_planted_end: bracket anim_tick's row loop.  Begin
; keeps last pass's verdicts aside (1 -> 2); the rows OR this pass's into bit 0
; (anim_npc_tick); end folds them back to 0/1.  An actor that WAS shown as a
; planted bitmap and no longer is (2 -> 0: a costume-gated row whose costume
; the scripts changed, a chore-only row that ended, a spot row it walked off)
; is a sprite again, but rule 2 gave its slot up and nothing else would hand
; one back until a room change: run the "who is waiting for a slot" pass
; (drain_putact.s _npc_seed_room_slots, rule 1).  Room 45: Elaine's rope
; (CO_109) is planted, then she is the CO_077 sprite.  Main loop, HICODE.
;-----------------------------------------------------------------------------
_anim_planted_begin:
        ldx #15
@b:     asl ANIM_PLANTED,x
        dex
        bpl @b
        rts

_anim_planted_end:
        ldy #0
        ldx #15
@e:     lda ANIM_PLANTED,x
        cmp #2
        bne :+
        iny                         ; dropped this pass
:       and #1
        sta ANIM_PLANTED,x
        dex
        bpl @e
        tya
        beq @r
        jmp _npc_seed_room_slots
@r:     rts

; -----------------------------------------------------------------------------
; spot_select (see SPOT GROUPS above): the staged row is member 0 of a
; spot group (anim_npc_tick, slot anp_slot, actor anp_actor).  Stage the member
; whose spot (staged $034C/D = x, $034E = y, game px) is within SPOT_TOL of
; the actor's position and C=0; if none, stage the member last played (or 0)
; and C=1.  A change of member first takes the old member's frame off the
; screen (the player's absent path, sp_force bit7: no post is dropped), so the
; new one starts its rest sequence — drawn, as the player draws a room-gated
; row's rest (build_crt makes every spot row room-gated).  The member played
; is kept +1 in AS_ROWX[slot*2] (anim_state[2+slot*2], cleared on a room
; change).  Main loop, $01=$35.
; -----------------------------------------------------------------------------
SPOT_TOLX = 2                       ; game px either way (build_crt asserts a
SPOT_TOLY = 3                       ;   group's spots are further apart)
AS_ROWX   = _anim_state + 2         ; [slot*2], see game.c anim_state
NPC1_X    = $0C00                   ; NPC slot 0 {x lo, x hi, y lo, y hi}; slot 1 +4
spot_select:
        jsr spot_pos
        bcs @none
        lda #0
        sta sp_k
@try:   jsr spot_match
        bcc @hit
        inc sp_k
        lda sp_k
        jsr stage_member
        cmp #0
        bne @try
@none:  lda anp_slot                ; the member on screen goes (or member 0,
        asl a                       ;   nothing drawn: the absent path only
        tax                         ;   drops the posts)
        lda AS_ROWX,x
        beq :+
        sec
        sbc #1
:       pha
        lda #0
        sta AS_ROWX,x
        pla
        jsr stage_member
        sec
        rts
@hit:   lda anp_slot
        asl a
        tax
        lda AS_ROWX,x
        beq @set                    ; nothing played yet
        sec
        sbc #1
        cmp sp_k
        beq @same
        jsr stage_member            ; the old member: take its frame off
        lda #$80
        sta sp_force
        lda anp_slot
        jsr _anim_seq_player
        lda #0
        sta sp_force
        lda sp_k
        jsr stage_member
@set:   lda anp_slot
        asl a
        tax
        ldy sp_k
        iny
        tya
        sta AS_ROWX,x
@same:  clc
        rts

; stage_member: A = k -> stage member k of slot anp_slot's group; A = found.
stage_member:
        sta ra_member
        lda anp_slot
        jmp ra_lookup_member

; spot_pos: the actor's position -> sp_px (x lo/hi), sp_py; C=1 none.  An NPC
; in a sprite slot is where its slot is; any other one where actor_pos.s
; remembers it (apos_pos: placed in this room).
spot_pos:
        ldx anp_actor
        ldy #0
        cpx NPC_SLOT0_ACTOR
        beq @slot
        ldy #4
        cpx NPC_SLOT1_ACTOR
        beq @slot
        jsr apos_pos
        bcs @r
        lda $0235
        sta sp_px
        lda $0236
        sta sp_px+1
        lda $0237
        sta sp_py
        clc
@r:     rts
@slot:  lda NPC1_X,y
        sta sp_px
        lda NPC1_X+1,y
        sta sp_px+1
        lda NPC1_X+2,y
        sta sp_py
        clc
        rts

; spot_match: C=0 when the position is within SPOT_TOLX/Y of the staged spot.
spot_match:
        sec
        lda sp_px
        sbc $034C
        sta sp_d
        lda sp_px+1
        sbc $034D
        bmi @neg
        bne @no                     ; 256 or more to the right
        lda sp_d
        cmp #SPOT_TOLX+1
        bcs @no
        bcc @y
@neg:   cmp #$FF
        bne @no
        lda sp_d
        cmp #256-SPOT_TOLX
        bcc @no
@y:     lda sp_py
        sec
        sbc $034E
        bcs :+
        eor #$FF                    ; C=0: negate
        adc #1
:       cmp #SPOT_TOLY+1
        bcs @no
        clc
        rts
@no:    sec
        rts

sp_px:  .word 0
sp_py:  .byte 0
sp_d:   .byte 0
sp_k:   .byte 0
.segment "LOWCODE"
sp_force: .byte 0                   ; bit7 take-off, bit6 absent + drop posts

; -----------------------------------------------------------------------------
; actor_is_planted(actor) -> A = 1 if `actor` (in A) has a planted-bitmap RA entry
; for the current room (any kind), else 0.  A planted actor is rendered as a
; bitmap (anim_tick / ego_planted_tick), so it must NOT also occupy a hardware
; sprite slot (that double-render is the room-36 "phantom dog").  Cheap scan of
; the small RA table (bank 8 ROMH $AA00).  cc65 __fastcall__ (A=actor in, A=result).
; -----------------------------------------------------------------------------
AIP_ACTOR = $24
AIP_ROOM  = $25
AIP_CNT   = $26

_actor_is_planted:
        sta AIP_ACTOR
        lda _current_room
        sta AIP_ROOM
        jsr b8_map                  ; bank 8 ROMH in (RA table, GAME_RA_ADDR)
        lda GAME_RA_ADDR+2
        sta AIP_CNT
        lda #<(GAME_RA_ADDR+3)
        sta SRC_PTR
        lda #>(GAME_RA_ADDR+3)
        sta SRC_PTR+1
@loop:
        lda AIP_CNT
        bne :+
        jmp @notfound
:       dec AIP_CNT
        ldy #0
        lda (SRC_PTR),y             ; room
        cmp AIP_ROOM
        bne @next
        ldy #2
        lda (SRC_PTR),y             ; actor
        cmp AIP_ACTOR
        beq @found
@next:
        clc
        lda SRC_PTR
        adc #16
        sta SRC_PTR
        bcc @loop
        inc SRC_PTR+1
        jmp @loop
@found:
        jsr b8_unmap
        lda #1
        ldx #0
        rts
@notfound:
        jsr b8_unmap
        lda #0
        ldx #0
        rts

; -----------------------------------------------------------------------------
; obj_table constants (used by obj_get_initial_room below; the binary-search
; helper _obj_table_rom_lookup was dead-stripped together with its
; only caller obj_get_flags)

OBJ_TABLE_ROMH  = $A27D
; OBJ_TABLE_COUNT is generated by build_obj_table.py from object_defs.json
; so the asm stays in sync with the C/binary table as defs grow.
.include "obj_table_gen.inc"

; ZP temps (shared with sprite/blob helpers — all use SEI, never concurrent)
TBL_PTR   = $24     ; 2 bytes

; -----------------------------------------------------------------------------
; u8 __fastcall__ obj_get_initial_room(u16 obj_id)
;
; Object-model migration: the per-slot room byte was dropped from
; the RAM ObjectState (which shrank 3→2 B to fit the whole-game compact id
; space in one contiguous table).  Room is STATIC (never mutated at runtime),
; so it is served straight from the ROM obj_table here.
;
; Linear-scans the obj_table in Bank 3 ROMH for a matching id and returns its
; initial_room (entry offset +3) in A (X=0), or 0 if the id has no entry.
; Each obj_table entry is 4 bytes {id_lo, id_hi, flags, initial_room}.
; Mirrors the bank-switch + I-flag discipline of the other ROMH readers above.
; -----------------------------------------------------------------------------
.export _obj_get_initial_room

GIR_TLO = $28                   ; target id lo (fixed ZP temp, SEI-guarded)
GIR_THI = $29                   ; target id hi

_obj_get_initial_room:
        sta GIR_TLO
        stx GIR_THI
        php                     ; preserve caller's I flag (naked-CLI audit)
        sei
        lda $01
        pha
        lda #$37
        sta $01
        lda #ROMH_BANK
        sta EASYFLASH_BANK
        lda #$07
        sta EASYFLASH_CTRL

        lda #<OBJ_TABLE_ROMH
        sta TBL_PTR
        lda #>OBJ_TABLE_ROMH
        sta TBL_PTR+1

        ldx #OBJ_TABLE_COUNT    ; loop counter
@sloop:
        ldy #0
        lda (TBL_PTR),y         ; id lo
        cmp GIR_TLO
        bne @snext
        ldy #1
        lda (TBL_PTR),y         ; id hi
        cmp GIR_THI
        bne @snext
        ; match → room = entry+3
        ldy #3
        lda (TBL_PTR),y         ; initial_room
        jmp @sdone
@snext:
        clc
        lda TBL_PTR
        adc #4
        sta TBL_PTR
        bcc @snoc
        inc TBL_PTR+1
@snoc:
        dex
        bne @sloop
        lda #0                  ; not found → room 0
@sdone:
        tay                     ; Y = room result (survives EF/$01 restore)
        lda #$04
        sta EASYFLASH_CTRL
        pla
        sta $01
        plp                     ; restore caller's I flag (was cli)
        tya
        ldx #0                  ; cc65 u8 return: X = 0
        rts
