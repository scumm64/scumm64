// SCUMM64 game engine: the C half of MAIN (boot, room loading, the planted
// animation driver).  The per-pass main loop is asm (game/main_loop.s).

#include "compat.h"
#include <string.h>
#include "ui.h"
#include "objects.h"
#include "dialogue.h"
#include "walkbox.h"
#include "bmpactor.h"
#include "romcall.h"
#include "scene_click.h"
#include "bmptext.h"
#include "room_bundle.h"
#include "saveload.h"

extern void hitail_tail_copy(void);        // util/hitail_tail.s
extern void snd_irq_install(void);         // snd/snd_irq.s
extern void frame_clock_init(void);        // game/frame_clock.s

#define scroll_x      (*(volatile u16*)0xCFEA)   // shared with scroll_rom.s
#define BUNDLE_RAM_BUFFER   0x0C20

#define CURSOR_SPR_NUM  (SPRITE_BASE / 64)          // 32
#define ACTOR_SPR_UP    ((SPRITE_BASE + 64) / 64)   // 33 ego upper body
#define ACTOR_SPR_LO    ((SPRITE_BASE + 128) / 64)  // 34 ego lower body
#define NPC1_SPR_UP     ((SPRITE_BASE + 192) / 64)  // 35 NPC slot 0 (sprites 3-4)
#define NPC1_SPR_LO     ((SPRITE_BASE + 256) / 64)  // 36
#define NPC2_SPR_UP     ((SPRITE_BASE + 320) / 64)  // 37 NPC slot 1 (sprites 5-6)
#define NPC2_SPR_LO     ((SPRITE_BASE + 384) / 64)  // 38
#define SPRITE_PTRS     (SCREEN_RAM + 0x3F8)        // $07F8

// SCUMM string slot 29 backing store (MI1's insult-fight table), in the STR29
// segment at $1900 (c64_4000.cfg), addressed by vm_fetch.s OP_STR_GETCHAR /
// OP_STR_SETCHAR.  The table is a fixed 105 bytes (highest script offset 104),
// so 112 leaves margin; $1970+ hosts PERSIST_VAL_BASE (romcall.h).
// OP_STR_SETCHAR can still address $1900+255: a script writing an offset
// >= 112 would silently corrupt what follows.
#pragma bss-name(push, "STR29")
u8 str29_buf[112];
#pragma bss-name(pop)

extern u8 current_room;

extern void copy_sprite_from_rom(void);   // sprite_rom.s (LOWCODE)

// --- Planted-bitmap animation driver -------------------------------------
// One RA table row (bank-8 ROMH, build_crt.build_render_anim_table) per
// (room, actor); every row is kind 2, a set of baked frame sequences played
// by anim_seq_player (sprite_rom.s) for each chore the scripts post.  Frames
// are synthetic objimg objects drawn through the ordinary objimg path.
//
// anim_tick runs while cart ROMH is mapped, so it must not read cc65 DATA at
// $A000-$BFFF.  Config is re-staged each frame by ra_lookup_nth at $0340.
//   anim_state[0]         last configured room ($FF = none)
//   anim_state[1+slot*2]  $F0 = INACTIVE
//   anim_state[2+slot*2]  spot groups: the member played + 1 (AS_ROWX)
//   anim_state[1+ANIM_SLOTS*(2+i)+slot], i = 0..5: anim_seq_player state
//                         (AS_SEQ, AS_FRAME, AS_TICK, AS_DLO, AS_DHI, AS_DSEQ)
//   then anim_planted[16]: 1 = the actor shows as a planted bitmap now, so it
//                         needs no NPC sprite slot
// memfill.s anim_state_clear and sprite_rom.s AS_* / ANIM_PLANTED hardcode
// this layout.
extern u8 __fastcall__ ra_lookup_nth(u8 n);

#define MAX_ANIMS 6                    // NPC slots
#define ANIM_SLOTS 7                   // + the ego's (sprite_rom.s ANIM_SLOTS)
u8 anim_state[1 + ANIM_SLOTS * 8 + 16];
// anim_new_chore (sprite_rom.s): per slot, the ACTOR_CHORE_SER last seen, and
// a bit per slot once it has looked in this room.
u8 anim_seen[ANIM_SLOTS];
u8 anim_seeded;
// 1 once anim_tick has run in this room, so anim_planted holds this room's
// verdicts (anim_room_sync tags the room earlier in the pass).
u8 anim_planted_ok;
extern void anim_state_clear(void);     // game/memfill.s
// Staged RA config at $0340: 0 costume | 1 actor | 2 kind | 3..14 payload
#define ACFG(i) (*(volatile u8*)(0x0340 + (i)))
#define ANIM_INACTIVE 0xF
#define ANIM_KIND_SEQ   2
#define CFG_ACTOR      1
#define CFG_KIND       2
extern void __fastcall__ anim_npc_tick(u8 slot);   // sprite_rom.s
extern void anim_planted_begin(void);
extern void anim_planted_end(void);
extern void anim_repaint_erased(void);

// Room change: reset every slot.  Also called from update_actor's ego tick,
// which runs before anim_tick and must not act on the old room's object.
void anim_room_sync(void)
{
    if (current_room != anim_state[0]) {
        anim_state[0] = current_room;
        anim_state_clear();
        anim_seeded = 0;
        anim_planted_ok = 0;
    }
}

void anim_tick(void)
{
    u8 slot;
    u8 *st;

    anim_room_sync();

    anim_planted_begin();
    for (slot = 0; slot < MAX_ANIMS; slot++) {
        st = &anim_state[1 + slot + slot];        // slot*2
        if ((st[0] >> 4) == ANIM_INACTIVE) continue;
        if (!ra_lookup_nth(slot) || ACFG(CFG_KIND) != ANIM_KIND_SEQ) {
            st[0] = (ANIM_INACTIVE << 4); continue;
        }
        // The ego's row is played by ego_planted_tick in the ego draw path.
        if (ACFG(CFG_ACTOR) != EGO_ACTOR_ID) anim_npc_tick(slot);
    }
    anim_planted_end();
    anim_repaint_erased();
    anim_planted_ok = 1;
}
// Transient params to load_npc_costume_frame (sprite_rom.s): the frame index,
// and a costume override (nonzero = use it, skip the AC table lookup).
u8 npc_costume_frame;
u8 npc_costume_id;

// cc65's optimizer drops the register loads ahead of an inline-asm jsr.
#pragma optimize(push, off)
void load_pirate_sprites_to_temp(void) {   // game/npc_masks.s
    __asm__("lda #$80\n ldx #$40\n ldy #$03\n jsr _copy_sprite_from_rom");
    __asm__("lda #$C0\n ldx #$80\n ldy #$03\n jsr _copy_sprite_from_rom");
}
#pragma code-name(push, "HICODE")
static void load_all_sprites_from_rom(void) {
    __asm__("lda #$00\n ldx #$40\n ldy #$08\n jsr _copy_sprite_from_rom");
    __asm__("lda #$40\n ldx #$80\n ldy #$08\n jsr _copy_sprite_from_rom");
    __asm__("lda #$80\n ldx #$C0\n ldy #$08\n jsr _copy_sprite_from_rom");
    __asm__("lda #$C0\n ldx #$00\n ldy #$09\n jsr _copy_sprite_from_rom");
}
#pragma code-name(pop)
#pragma optimize(pop)

#if GAME_TALL
void tall_spr_ptrs(void);       // game/memfill.s
#endif

// Game state.  Cursor position: cursor_x / cursor_y, scene_click.h.
int actor_x = -100;
int actor_y = -100;
int target_x = 80;
int target_y = 80;
u8 walking = 0;

// Ego costume frame: index = ego_facing*9 + ego_anim_frame into the
// [dir][stand, walk 1-6, talk 1-2] blocks (load_ego_frame, sprite_rom.s).
// Facing 0=E 1=W 2=S 3=N.
u8 ego_anim_frame = 0;
u8 ego_facing = 2;
// Script setCostume; read by the sequence player's costume gate.  The
// nonzero init keeps it in DATA.
u8 ego_costume = 1;
// Perspective size tier (0 = full), set by ego_setup_scale below.
u8 ego_tier = 0;
u8 scale_probe_box = 0xFF;      // actor_scale_tier inputs, read before
u8 scale_probe_y = 0;           //   it maps the cart over high RAM
extern u8 __fastcall__ actor_scale_tier(void);
u8 ego_talk_toggle = 0;
u8 ego_talk_timer = 0;

// NPC frame per hardware slot.  Slot 0's state is npc0_* but its position is
// npc1_x/y; slot 1's is npc2_* throughout.  Spelled out per slot because cc65
// indexes arrays by a variable slot expensively.
u8 npc0_anim_frame = 0;
u8 npc2_anim_frame = 0;

u8 view_bgcolor = 0;

#define GAME_HEIGHT     144

extern void game_change_room(u8 room_id, int spawn_x, int spawn_y);

u8 prev_msg_active;                     // also game/vm_msg_tick.s

extern void switch_to_bitmap(void);
// Display hold: game_change_room.s sets it (and blanks the screen) when a
// wide room loads with the ego elsewhere, so the scroll-0 view is not shown
// before the loading script's own setCameraAt.
u8 view_hold;

void set_loading_cursor(void)
{
    rom_scroll_copy_cursor(1);  // snail
}

void set_normal_cursor(void)
{
    rom_scroll_copy_cursor(0);  // crosshair
}

// One row of the room table in the name bank (Bank 25).
typedef struct {
    u8 scumm_id;
    u8 view_bank;         // view + mask
    u8 bundle_bank;
    u8 view_offset_hi;    // view at $8000 + view_offset_hi*256 (wide: 0)
    u8 mask_bank;         // wide mask (0 = none or in view_bank)
    u8 mask_bpr;          // WIDE room: mask bytes per row (0 = 40).
                          // SINGLE room: extra mask-weld pages past $14.
    u8 flags;
    u8 mask_offset_hi;    // mask at $8000 + mask_offset_hi*256 (0 = default)
} RoomInfo;

#define ROOM_FLAG_WIDE      0x01
#define ROOM_FLAG_MASK_IN_ROMH 0x10
#define ROOM_FLAG_MASK_ZX0  0x80   // single-room mask is ZX0-packed

// Result row at $3F90 (bitmap tail, off screen); not $0300+, where the
// room-load blobs run.
#define ROOM_INFO_RESULT 0x3F90

// Also called from game_change_room.s.  Must be in LOWCODE: cc65-gotchas.md
// Gotcha 17.
#pragma code-name(push, "LOWCODE")
RoomInfo* get_room_info(u8 scumm_id) {
#ifdef __CC65__
    POKE(0x3F98, scumm_id);
    __asm__(
        "php\n"                        // preserve caller's I flag
        "sei\n"
        "lda $01\n pha\n"
        "lda #$37\n sta $01\n"          // LORAM=1 (ROML visible)
        "lda #25\n sta $DE00\n"         // Bank 25
        "lda #$07\n sta $DE02\n"        // 16K mode
        // Room table address from header bytes 6-7; build_name_bank.py
        // stores header[7] with $80 already ORed in.
        "lda $8006\n sta $FB\n"
        "lda $8007\n sta $FC\n"
        "ldx #0\n"
        "ri_scan:\n"
        "lda ($FB,x)\n"                 // scumm_id
        "beq ri_notfound\n"             // end marker
        "cmp $3F98\n"
        "beq ri_copy\n"
        "clc\n lda $FB\n adc #8\n sta $FB\n"
        "bcc ri_scan\n inc $FC\n bne ri_scan\n"
        "ri_notfound:\n"
        "lda #0\n sta $3F90\n"          // scumm_id 0 = invalid
        "clv\n bvc ri_cartoff\n"
        "ri_copy:\n"
        "ldy #7\n"
        "ri_cplp:\n"
        "lda ($FB),y\n sta $3F90,y\n"
        "dey\n bpl ri_cplp\n"
        "ri_cartoff:\n"
        "lda #$04\n sta $DE02\n"        // cart off
        "pla\n sta $01\n"
        "plp\n"
        "ri_done:\n"
    );
    if (PEEK(ROOM_INFO_RESULT) == 0) return 0;
    return (RoomInfo*)ROOM_INFO_RESULT;
#else
    (void)scumm_id;
    return 0;
#endif
}
#pragma code-name(pop)

// The first room comes from the boot script's loadRoom (vm_pending_room).
u8 current_room = 0;
u8 room_fullscreen = 0;  // 1 if current room suppresses UI
// Deepest walkable/clickable row: 143, or 199 in a fullscreen room.  Kept in
// step with room_fullscreen so each clamp is one compare.
u8 room_y_max = GAME_HEIGHT - 1;

// 0 until the first room load (game_change_room.s skips the EX dispatch).
u8 prev_room_loaded;

u16 room_width = 320;

// Single-screen room view.  The body is rom_load_view (game/roomload_rom.c,
// Bank 18); get_room_info and the cursor swaps cannot run from inside Bank
// 18, so this wrapper stays out here.  HICODE: sole caller game_change_room.s.
#pragma code-name(push, "HICODE")
void load_view(u8 view_param)
{
#ifdef __CC65__
    u8 bank, flags, voh;

    {
        const RoomInfo* vinfo = get_room_info(current_room);
        bank = (vinfo && vinfo->view_bank) ? vinfo->view_bank : BANK_ROOM41;
        flags = vinfo ? vinfo->flags : 0;
        voh = vinfo ? vinfo->view_offset_hi : 0;
    }

    set_loading_cursor();
    view_bgcolor = rom_load_view(view_param, bank, flags, voh, room_fullscreen);
    set_normal_cursor();

    POKE(VIC_BORDER, view_bgcolor);
#if GAME_TALL
    tall_spr_ptrs();
#else
    POKE(SPRITE_PTRS + 0, CURSOR_SPR_NUM);
    POKE(SPRITE_PTRS + 1, ACTOR_SPR_UP);
    POKE(SPRITE_PTRS + 2, ACTOR_SPR_LO);
    POKE(SPRITE_PTRS + 3, NPC1_SPR_UP);
    POKE(SPRITE_PTRS + 4, NPC1_SPR_LO);
    POKE(SPRITE_PTRS + 5, NPC2_SPR_UP);
    POKE(SPRITE_PTRS + 6, NPC2_SPR_LO);
#endif
#else
    (void)view_param;
#endif
}
#pragma code-name(pop)

// Wide (scrolling) room: paint the 40 visible columns starting at scroll_x,
// which the caller sets first.  The mask is loaded separately, once scroll_x
// is known.
void load_wide_view(void)
{
    u8 col;

    set_loading_cursor();

    // The helper may have been overwritten by the room change.
    rom_scroll_install_helper();

    // HELPER_ROWS (scroll_rom.s): char rows per column, 25 for a fullscreen
    // wide room, else 18.  Later coarse-scroll column loads read it too.
    *(volatile u8*)0x0284 = room_fullscreen ? 25 : 18;

    {
        extern void rom_scroll_load_col_index(u8 scumm_id);
        rom_scroll_load_col_index(current_room);
    }

    view_bgcolor = 0;
    *(volatile u8*)0xD021 = view_bgcolor;
    *(volatile u8*)0xD020 = view_bgcolor;

    {
        u8 start_col = (u8)(scroll_x >> 2);  // 4 multicolor px per column
        for (col = 0; col < 40; col++) {
            rom_scroll_load_wide_col(start_col + col, col);
        }
    }

    set_normal_cursor();
}

u8 mask_bank_param;                     // read by romcall.c

// Which wide-mask slice (scroll_x>>3) is in the $C000 buffer; $FF = none.
// Lets the coarse-scroll path skip reloading an identical slice.  Anything
// else that writes $C000 must reset it to $FF (dlg_bg.s, mask_load_view).
u8 wide_mask_slice_off = 0xFF;

// 1 while $C000 holds real mask data; the ego and NPC maskers skip the mask
// otherwise (no mask in this room, or dlg_bg.s parked the room image there).
u8 mask_buf_valid = 0;

// Single-screen room z-mask into $C000.  HICODE: callers are
// game_change_room.s and the main loop's post-message reload.
#pragma code-name(push, "HICODE")
void mask_load_view(void)
{
#ifdef __CC65__
    u8 is_zx0 = 0;
    wide_mask_slice_off = 0xFF;
    {
        const RoomInfo* info = get_room_info(current_room);
        u8 base_hi;
        mask_bank_param = (info && info->view_bank) ? info->view_bank : BANK_ROOM41;
        is_zx0 = (info && (info->flags & ROOM_FLAG_MASK_ZX0)) ? 1 : 0;

        // The mask is welded after the view: $14 pages past its start, plus
        // mask_bpr extra pages when the compressed view is longer than $1400
        // (build_crt.py mask_weld_offset).  Without the extra pages the mask
        // overwrites the view's tail and zx0 runs wild over MAIN (room 18).
        base_hi = (info && (info->flags & ROOM_FLAG_MASK_IN_ROMH)) ? 0xB4 : 0x94;
        if (info) base_hi += info->view_offset_hi + info->mask_bpr;
        POKE(0xCFE9, base_hi);          // SINGLE_MASK_BASE_HI
    }

    rom_mask_load_data(mask_bank_param, 1);

    if (is_zx0) {
        // $C000 holds [M:u16][delta:u8][stream].  Move the stream up to
        // $C000 + 2560 - M + delta and decode forward in place: ZX0's delta
        // slack keeps the writer behind the reader, and nothing past the
        // 2560-byte mask is touched.
        {
            u16 m   = (u16)PEEK(0xC000) | ((u16)PEEK(0xC001) << 8);
            u8  dz  = PEEK(0xC002);
            u16 off = 2560 - m + dz;
            memcpy((u8*)(0xC000 + off), (const u8*)0xC003, m);
            rom_zx0_decode_raw((const u8*)(0xC000 + off), (u8*)0xC000);
            POKE(0xCF0C, 1);   // MASK_ACTIVE
        }
    }
    mask_buf_valid = 1;
#endif
}

#pragma code-name(pop)

u8 prev_cutscene_active;                // also game_change_room.s

// Free-running pass counter for tools/perf/perf_fps_sampler.py (wraps).
volatile u16 perf_loop_count = 0;

#if GAME_DIALOGUE_MENU
// Draw the option list against the message source the menu was opened with.
// DLG_SOURCE is shared: a cross-room message fetch or startObject repoints
// its bank without its table, and the options would read another room's
// bank.  Every other consumer sets DLG_SOURCE before reading it, so it is not
// restored.
static void dlg_draw_options(void)
{
    POKE(DLG_SOURCE_BANK, dlg_src_bank);
    POKE(DLG_SOURCE_MSG_TBL_LO, dlg_src_tbl_lo);
    POKE(DLG_SOURCE_MSG_TBL_HI, dlg_src_tbl_hi);
    ui_draw_dialogue_options();
}

// Repaint the open menu unless $C000 is, or is about to be, bmptext's (the
// main loop reloads the mask there on bmptext_restored_flag).  Deferring
// re-arms dlg_dirty, so the main loop retries later.
void dlg_try_draw_options(void)   // also game/dlg_cmd.s
{
    if (room_fullscreen && (bmptext_is_active() || bmptext_restored_flag)) {
        dlg_dirty = 1;
        return;
    }
    dlg_draw_options();
}
#else
void dlg_try_draw_options(void) {}   // still called by dlg_cmd.s, vm_msg_tick.s
#endif

extern u8 __fastcall__ box_zmask(u8 box);   // game/actor_scale.s

// The ego's z-plane mask, from its box (ScummVM getMaskFromBox); 0 = draws in
// front of everything.  1 until a box is known.  SCUMM64 has one z-plane, so
// masks 2 and 3 clip like 1.
u8 ego_zmask = 1;

// ScummVM Actor::setupActorScale: tier and z-mask from the ego's stored box.
// reset_on_miss: with no box, 0 keeps the current tier (mid-step the walker
// reports no box for a pixel on a seam), 1 resets to full size (room change).
#pragma code-name(push, "HICODE")
void ego_setup_scale(u8 reset_on_miss)
{
    u8 box = rom_walk_find_ego_box(actor_x, actor_y);
    if (box != 0xFF) {
        ego_zmask = box_zmask(box);
        scale_probe_box = box;
        scale_probe_y = (u8)(actor_y < 0 ? 0 :
                             (actor_y > 255 ? 255 : actor_y));
        ego_tier = actor_scale_tier();
    } else if (reset_on_miss) {
        ego_tier = 0;
        ego_zmask = 1;
    }
}
#pragma code-name(pop)

u8 actor_sprites_were_visible;

// Set when a room change is applied, cleared after the next VM tick: SCUMM
// shows a new room only after the loading script's post-load slice has run
// (e.g. SC_105 laying the ego on the galley floor), so the ego sprites stay
// off until then.
u8 ego_reveal_hold;                     // also game/vm_msg_tick.s

// 1 if the actor ignores walkboxes (setClass 22, ACLASS_IGNOREBOXES): its
// placement is never snapped to a box, as in ScummVM adjustXYToBeInBox.
// Also stages walk_actor_id for box_locked's kBoxPlayerOnly test.  Callers:
// drain_putact.s (npc_snap_slotN) and game_change_room.s (_ego_adjust_pos).
#pragma code-name(push, "HICODE")
u8 actor_ignores_boxes(u8 aid)
{
    aid &= 0x0F;
    walk_actor_id = aid;
    return ((volatile u8*)VM_ACTOR_CLASS)[aid] & ACLASS_IGNOREBOXES;
}
#pragma code-name(pop)

#pragma code-name(push, "HICODE")
void setup_sprites(void)
{
    rom_scroll_copy_cursor(0);
#ifdef __CC65__
    load_all_sprites_from_rom();
#endif

#if GAME_TALL
    tall_spr_ptrs();
#else
    POKE(SPRITE_PTRS + 0, CURSOR_SPR_NUM);
    POKE(SPRITE_PTRS + 1, ACTOR_SPR_UP);
    POKE(SPRITE_PTRS + 2, ACTOR_SPR_LO);
    POKE(SPRITE_PTRS + 3, NPC1_SPR_UP);
    POKE(SPRITE_PTRS + 4, NPC1_SPR_LO);
    POKE(SPRITE_PTRS + 5, NPC2_SPR_UP);
    POKE(SPRITE_PTRS + 6, NPC2_SPR_LO);
#endif

    // Per-sprite colours (bit-pair 10).  Must match what build_crt.py
    // quantized each costume against.
    POKE(VIC_SPR_COLOR + 0, 1);   // cursor: white, hi-res
    POKE(VIC_SPR_COLOR + 1, GAME_EGO_SPR);
    POKE(VIC_SPR_COLOR + 2, GAME_EGO_SPR_LO);
    POKE(VIC_SPR_COLOR + 3, 2);
    POKE(VIC_SPR_COLOR + 4, 2);
    POKE(VIC_SPR_COLOR + 5, 6);
    POKE(VIC_SPR_COLOR + 6, 6);

    // Shared multicolours, global to all actors (game.json sprite_shared_inks).
    POKE(VIC_SPR_MC0, GAME_SPR_MC0);   // bit-pair 01
    POKE(VIC_SPR_MC1, GAME_SPR_MC1);   // bit-pair 11
#if GAME_TALL
    POKE(VIC_SPR_COLOR + 7, 6);
    POKE(VIC_SPR_MCOLOR, 0xFE);   // sprites 1-7 (game/tall.inc)
#else
    POKE(VIC_SPR_MCOLOR, 0x7E);   // sprites 1-6 multicolor
#endif
    POKE(VIC_SPR_PRIORITY, 0x00);
    POKE(VIC_SPR_ENABLE, 0x07);   // cursor + ego; NPCs per room
}
#pragma code-name(pop)

// Load and parse a room bundle; 1 on success.  The copy body is
// rom_load_room_bundle (game/roomload_rom.c, Bank 18); get_room_info and
// rom_bundle_load are their own cart excursions and cannot nest inside it.
// HICODE: sole caller game_change_room.s.
#pragma code-name(push, "HICODE")
u8 load_room_bundle(u8 room_id)
{
#ifdef __CC65__
    u8 bank = 9;     // fallback for unknown rooms
    u8 flags = 0;
    u8 moh = 0;

    // Copy the fields out before anything reuses the $3F90 result block.
    {
        const RoomInfo* info = get_room_info(room_id);
        if (info) {
            bank = info->bundle_bank;
            flags = info->flags;
            moh = info->mask_offset_hi;
        }
    }

    if (!rom_load_room_bundle(bank, flags, moh)) {
        return 0;
    }

    room_width = PEEK(BUNDLE_RAM_BUFFER + 6) | ((u16)PEEK(BUNDLE_RAM_BUFFER + 7) << 8);

    return rom_bundle_load((const u8*)BUNDLE_RAM_BUFFER, (void*)0);
#else
    (void)room_id;
    return 0;
#endif
}
#pragma code-name(pop)

#ifdef DEBUG_STEP
extern volatile u8 dbg_room_loads;
#endif
extern void apply_pending_setobjname(void);  // game/setobjname.s

// Apply a VM-queued room change (and a loadRoomWithEgo walk); 1 if one ran.
#pragma code-name(push, "HICODE")
u8 handle_room_change(void)
{
    u8 room;
    int spawn_x, spawn_y;
    u8 walk_armed;

    if (vm_pending_room == 0) return 0;
    // A rename queued before the loadRoom must land first (ScummVM applies it
    // at once); game_change_room clears the mailbox.
    if (vm_pending_setobjname != 0) apply_pending_setobjname();
    room = vm_pending_room;
    spawn_x = vm_spawn_x;
    spawn_y = vm_spawn_y;
    vm_pending_room = 0;
    // SCUMM forgets a room object's new name when the room is left, except
    // on a load, whose save brought the names back (saveload.s _names_keep).
#if NAME_TABLE_BYTES
    if (names_keep) names_keep = 0;
    else name_override_room_change();
#endif
    // Snapshot the loadRoomWithEgo arm ($FF, OP_SET_EGO_WALKTO) before
    // game_change_room zeroes VM_PENDING_WALK.  It leaves VM_WALK_X/Y alone,
    // so they still hold the walk-to point below.
    walk_armed = 0;             // (not `= a == b`: that links cc65's makebool)
    if (PEEK(VM_PENDING_WALK) == 0xFF) walk_armed = 1;
    game_change_room(room, spawn_x, spawn_y);
    ego_reveal_hold = 1;
#ifdef DEBUG_STEP
    dbg_room_loads++;           // replay step-gate: same-room loads are invisible otherwise
#endif
    if (walk_armed) {
        int wx, wy;
        wx = PEEK(VM_WALK_X_LO);
        wx |= (u16)PEEK(VM_WALK_X_HI) << 8;
        wy = PEEK(VM_WALK_Y_LO);
        wy |= (u16)PEEK(VM_WALK_Y_HI) << 8;
        if (wx != 0 && wy != 0 && !room_fullscreen) {
            walk_actor_id = 0;      // ego — kBoxPlayerOnly
            rom_walk_snap(&actor_x, &actor_y);
            ego_walk_kick_npcs();
            rom_walk_start(0, wx, wy, &actor_x, &actor_y);
            walking = walk_active;
            vm_walk_active = walk_active;
        }
    }
    return 1;
}
#pragma code-name(pop)

// HICODE, so it runs only after main() has switched to $01=$35.
#pragma code-name(push, "HICODE")
static void boot_init(void)
{
    cia_init();

    // Shadows of the write-only EasyFlash registers (rom/efshadow.inc): boot
    // hands over with the cart off.  Seed before any IRQ is enabled.
    POKE(0xDF00, 0x00);        // EF_BANK_SHADOW
    POKE(0xDF01, 0x04);        // EF_MODE_SHADOW (cart off)
    // SND_IRQ_VEC (romcall.h): the stock KERNAL handler until snd_irq_install.
    POKE(0x1D1E, 0x31); POKE(0x1D1F, 0xEA);   // $EA31

    *(volatile u8*)0x3F88 = 0;
    *(volatile u8*)0x3F89 = 0;

    *(volatile u8*)0xCEFE = 0;     // roomload snapshot checksum mismatch count

    switch_to_bitmap();

    setup_sprites();
    obj_init();
    // Ego elevation sits in a linker gap that crt0 does not zero.
    POKE(EGO_ELEVATION_LO, 0);
    POKE(EGO_ELEVATION_HI, 0);
    dialogue_init();
    rom_walk_init();    // also zeroes BOX_FLAGS + WALK_ACTOR_ID, seeds walk speeds
    rom_mask_init();

    // Clears the globals and seeds the boot RAM (vm_fetch.s boot_seed: VM
    // mailboxes, camera, talk colours, UI rows, colour RAM, ...).
    rom_vm_init();

    snd_irq_install();

    // Low RAM powers up as junk: seed the pacing clock (after
    // snd_irq_install has started CIA1), the cursor (before the first
    // cursor_tick clamps it) and the VM round-robin state (0 = default).
    frame_clock_init();
    cursor_x = 184;
    cursor_y = 120;
    POKE(0xCF91, 0);

    // game.json "boot_vars" (generated into game_limits.h).  After
    // rom_vm_init: the stores skip zero hi bytes.
    GAME_BOOT_VAR_SEED

    npc1_x = -100;
    npc1_y = -100;
    npc2_x = -100;
    npc2_y = -100;

    ui_init();

    // Inventory from the boot owners; the game's inventory script draws it.
    inv_rebuild();
    vm_inv_dirty = VM_INV_DIRTY_OWNER;

    rom_scroll_install_helper();

    // VAR_CURRENT_LIGHTS default, as ScummVM resetScummVars: 1|2|8.
    POKE(VAR_CURRENT_LIGHTS_ADDR, 11);
    POKE(VAR_CURRENT_LIGHTS_ADDR + 1, 0);
#if GAME_EGO_SILHOUETTE
    // VMSTATE is not zeroed at boot; a stale "on" would draw the ego dark.
    *(volatile u16*)VM_EGO_SIL = 0;
    *(volatile u16*)(VM_EGO_SIL + 2) = 0;
#endif

    // The boot script owns the rest: run it to its first yield; the main loop
    // resumes it and picks up its first loadRoom.
    rom_vm_start_global_script_nested(1);
}
#pragma code-name(pop)

extern void main_loop(void);  // game/main_loop.s

int main(void)
{
    // First statement: KERNAL out ($01=$35) is the steady state, and cc65
    // BSS lives under it at $E000 (c64_4000.cfg HIRAM), so this must precede
    // every BSS read.  ROM calls switch to $37 for themselves.  See
    // docs/archive/plan_highram_reclaim.md.
    POKE(0x01, 0x35);

    // HITAIL's $F800+ tail, from bank 4 ROML.  Before the first HICODE call.
    hitail_tail_copy();

    boot_init();

    main_loop();

    return 0;
}
