// SCUMM64 Bitmap Text System - Implementation
// Draw text directly into multicolor bitmap
//
// NOTE: Font data and rendering functions moved to bmptext_rom.c (Bank 18)
// This file now contains only save/restore and message handling (must stay in RAM
// due to callback function pointers)
//
// Wait marker support:
// - 0xFF (\377 in strings) = pause until fire button/timeout
// - 0xFE (\376 in strings) = force newline
// - Skip via fire button on joystick 2 or '.' key

#include "bmptext.h"
#include "dialogue.h"
#include "romcall.h"
#include "compat.h"

// Bitmap dimensions
#define VIEW_COLS       40    // Our view uses full width
#define VIEW_ROWS       25    // Full screen: 200 pixels / 8 = 25 rows

// Fixed address, outside BSS.
#define SAVE_BUFFER_ADDR  0xC000
static u8 save_cy;
static u8 save_active;

// Message state
static u8 msg_active;
static u8 msg_cy;
u8 msg_timer;   // low byte; gfx/bmptext_timer.s owns the high byte

// gfx/bmptext_timer.s (HICODE): the wide-message marker, the narrator talk
// delay, and the 16-bit dismiss countdown a narrator caption needs.
extern void msg_wrap_setup(void);
extern u8 __fastcall__ msg_timer_narrator(u8 len);
extern u8 msg_timer_tick(void);

// Skip detection state at fixed addresses (check_skip_input in obj_class.s)
#define skip_fire_prev (*(volatile u8*)0x09C9)
#define skip_dot_prev  (*(volatile u8*)0x09CA)

// Flag to keep save_active after restore (for multi-segment messages)
static u8 restore_keep_active;

// Flag set when bmptext_restore() runs (BSS, zero-initialized by crt0)
u8 bmptext_restored_flag;

// game.c's cache of which wide-mask slice sits in the $C000 buffer.  The
// save buffer shares that address, so saving text background clobbers the
// mask — invalidate the cache or the scroll path would skip its reload.
extern u8 wide_mask_slice_off;


// Out-of-range save_cy defense + forensics. bmptext_save()
// clamps its INPUT, but save_cy itself is plain BSS: if anything stomps it
// while save_active=1, bmptext_restore()'s unclamped 16-bit math sprays the
// 1080-byte save block at wrapped addresses — save_cy=199 lands exactly on
// $18C0-$19FF + $1A00-$1B3F (str29 tail, obj_state_ext → phantom inventory
// items, and — until its 2026-07-10 relocation to $1D00 — the Bank-18
// call stub → deferred room-entry crashes). The guard turns that into a
// latched no-op. Fixed bytes beside VM_LDROOM_PRESERVE_ACTORS ($CEFA, see
// romcall.h), so they are monitor-readable at stable addresses across builds.
#define bmptext_badcy_latch (*(volatile u8*)0xCEFC)  // first rejected save_cy
#define bmptext_badcy_count (*(volatile u8*)0xCEFD)  // guard fire count

// check_skip_input moved to obj_class.s (assembly)
extern u8 check_skip_input(void);

// Wall-clock pacing (game/frame_clock.s):
// saturating "advance this duration timer by one loop pass".  Every timer
// below counts ELAPSED PAL FRAMES, not loop passes — the loop runs anywhere
// from 3 to 12 passes/s, so the old per-pass decrement stretched a "2 second"
// message to between 10 and 33 real seconds.
extern u8 __fastcall__ frame_dec(u8 timer);

void bmptext_init(void)
{
    bmptext_badcy_latch = 0;
    bmptext_badcy_count = 0;
    save_active = 0;
    msg_active = 0;
    msg_timer = 0;
    MSG_WAIT_STATE = 0;
    MSG_GUARD_LO = MSG_GUARD_OFF;
    // Not cleared by the boot: the Ultimax start skips RAMTAS.
    MSG_ANCHOR = MSG_ANCHOR_DEFAULT;
#if GAME_TEXT_POSITION
    MSG_NEXT_ANCHOR = MSG_ANCHOR_DEFAULT;
#endif
    skip_fire_prev = 0;
    skip_dot_prev = 0;
}

// Text-over-animation guard rect (gfx/objimg_draw.s).  Reset to
// the empty box before rendering a page: rom_bmptext_segment widens the column
// half per line as it draws, and the rows are only known once it returns.  The
// guard stays DISARMED across the render — nothing may clip the text itself.
extern u8 objimg_tee_lo;   // gfx/objimg_draw.s: first row the restore hands back
static void bmptext_guard_reset(void)
{
    MSG_GUARD_LO = MSG_GUARD_OFF;
    objimg_tee_lo = MSG_GUARD_OFF;
    MSG_GUARD_CL = 0xFF;   // min accumulator: any real column is lower
    MSG_GUARD_CR = 0;      // max accumulator
}

// Arm it over the page just rendered: rows MSG_PAGE_START .. MSG_LINE_CY
// inclusive (the segment renderer leaves MSG_LINE_CY on the last row it drew),
// columns as accumulated. Object-image cells inside the box are dropped until
// bmptext_restore hands the rectangle back.  Object-image cells in the rows the
// restore will put back, save_cy .. MSG_LINE_CY, are also written into the
// save buffer (objimg_tee_lo, gfx/objimg_draw.s blit2_draw), so the restore
// shows what was drawn under the text rather than what was there before it.
static void bmptext_guard_arm(void)
{
    MSG_GUARD_HI = MSG_LINE_CY + 1;
    MSG_GUARD_LO = MSG_PAGE_START;
    objimg_tee_lo = save_cy;
}

// ============================================================================
// Drawing functions - call ROM module (Bank 18)
// Font data and rendering logic now in bmptext_rom.c
// ============================================================================

u8 bmptext_string(u8 cx, u8 cy, const char* str, u8 color)
{
    // No debug - just call ROM
    return rom_bmptext_string(cx, cy, str, color);
}

// The bitmap/screen/color block copies live in gfx/bmptext_save_region.s (hand
// ASM, reclaiming MAIN).  Because BITMAP_COLS == VIEW_COLS == 40 the three
// regions are contiguous, so each is a single straight block copy from a
// cy-derived base — the asm core does all three for one direction:
//     bmptext_save_region(cy)     RAM    -> save buffer ($C000)
//     bmptext_restore_region(cy)  buffer -> RAM
// These thin wrappers keep the pre/post-save callbacks (bitmap-actor
// erase/redraw), the cy clamp, the corruption guard and the flag bookkeeping.
// They stay #pragma optimize(off) — the same guard the originals carried for
// the cc65 regbank-clobber miscompile — but are now tiny
// since the bug-prone copy loop moved to asm.
void bmptext_save_region(u8 cy);
void bmptext_restore_region(u8 cy);
void bmptext_guard_take(void);
void bmptext_restore_text(u8 cy);
void anim_text_repaint(void);   // sprite_rom.s: planted frames drawn under the text

#pragma optimize(push, off)
void bmptext_save(u8 cy)
{
    // Interlock with the fullscreen dialogue menu: it parks rows 18-24 of the
    // room image in this same $C000 buffer (dialogue.h dlg_bg_saved), and only
    // one owner may hold it.  Hand the artwork back — which also erases the
    // menu, so the message lands on clean pixels — and mark the menu dirty so
    // the deferred repaint puts it up again once the message is gone.  No
    // bmptext_restored_flag here: we are about to overwrite $C000 ourselves,
    // and the main loop's mask reload on that flag would land on the save
    // below (the black-stripe bug bmptext_message_color documents).
    if (dlg_bg_saved) {
        dlg_bg_restore();
        dlg_dirty = 1;
    }

    if (cy + MAX_MSG_ROWS > VIEW_ROWS) {
        cy = VIEW_ROWS - MAX_MSG_ROWS;
    }

    save_cy = cy;
    bmptext_save_region(cy);    // under I/O: the z-mask at $C000 survives
    save_active = 1;
}
#pragma optimize(pop)

#pragma optimize(push, off)
void bmptext_restore(void)
{
    // Hand the message rectangle back: from here to the next segment render
    // there is no text to protect, and object-image cells inside it must blit
    // normally again.  The restore below repaints those rows with the
    // pre-message background, which is what the clip assumed all along.
    // (bmptext_guard_take disarms, keeping the text's rows for the restore.)
    bmptext_guard_take();

    if (!save_active) return;

    // Guard: save_cy must still be a clamped row (bmptext_save enforced
    // cy <= VIEW_ROWS - MAX_MSG_ROWS). Anything larger means the BSS byte
    // was corrupted after the save — restoring would spray the save block
    // at 16-bit-wrapped addresses. Latch + drop the restore instead.
    if (save_cy > VIEW_ROWS - MAX_MSG_ROWS) {
        if (!bmptext_badcy_latch) bmptext_badcy_latch = save_cy;
        ++bmptext_badcy_count;
        save_active = 0;
        restore_keep_active = 0;
        return;
    }

    bmptext_restore_text(save_cy);
    // Those rows are pre-message background again, also where a planted
    // frame was drawn while the text was up: draw it back now, before a
    // replacing message saves the rows again.
    anim_text_repaint();

    // Only mark inactive if not keeping active (for multi-segment messages)
    if (!restore_keep_active) {
        save_active = 0;
        bmptext_restored_flag = 1;  // Signal bitmap actors to re-save background
    }
    restore_keep_active = 0;  // Reset flag
}
#pragma optimize(pop)

// The dismiss time of one page of text, len characters, in PAL frames.  A
// narrator line takes SCUMM's talk delay (game.json "text".narrator_charinc;
// msg_timer_narrator also sets _msg_timer and its high byte), anything else
// the speech timer below.  Used for a whole message, and per page when a
// message is longer than MSG_MAX_ROWS rows (rom_bmptext_segment's page break).
// (Eligible for HICODE -- all callers are main-loop code; kept in MAIN to
// spare MI2's HITAIL.)
static u8 page_off;    // MSG_OFFSET where the current page started
static u16 page_frames(u8 len)
{
    if (msg_timer_narrator(len))
        return msg_timer | ((u16)PEEK(0x09EE) << 8);   // msg_timer_hi
    {
#if GAME_TALK_CHARINC_VAR
    // SCUMM's own talk delay (ScummVM string.cpp): 60 + len * VAR_CHARINC
    // jiffies (1/60 s), which the game's text-speed keys set.  In PAL
    // frames that is x5/6, taken as x(1 - 1/8 - 1/32) = x0.84; capped
    // at the u8 timer (5.1 s).  game.json "text".charinc_var, M5.9.
    u16 timer = 60 + len * PEEK(VM_GLOBALS_ADDR + 2 * GAME_TALK_CHARINC_VAR);
    timer -= (timer >> 3) + (timer >> 5);
    if (timer > 255) timer = 255;
#else
    // PAL FRAMES (wall clock): base 2.0 s, plus 15 ms per char, capped at
    // 4.8 s.  Approximate len*3/4 using shifts: (len>>1)+(len>>2).
    // (SCUMM's own formula is 60 + len*VAR_CHARINC in 1/60 s units — a
    // heavier per-char term; a game opts in with game.json
    // "text".charinc_var, as Loom does.)
    u16 timer = 100 + ((u16)len >> 1) + ((u16)len >> 2);
    if (timer > 240) timer = 240;
#endif
    return timer;
    }
}

// A page that another follows waits in MSG_WAIT_TIMER (u8, capped).
static void page_wait(void)
{
    // A local, not a static, to spare HIRAM (cc65 BSS) on Zak.
    u16 t = page_frames(MSG_OFFSET - page_off);
    MSG_WAIT_TIMER = (u8)(t >> 8) ? 255 : (u8)t;
}

void bmptext_message_color(const char* msg, u8 cy, u8 color)
{
    u8 msg_len;
    const char* p;

    // Clear any existing message first. Keep the save "active": the buffer
    // is re-saved right below, so the text-gone signal
    // (bmptext_restored_flag) must NOT fire for this restore. When it did,
    // the main loop reloaded the z-mask into $C000 one frame later — on top
    // of the background just saved for the replacing message — and the next
    // restore sprayed mask bytes onto the bitmap (the long-standing black
    // stripe / dirty pixels behind back-to-back messages).
    if (msg_active) {
        restore_keep_active = 1;
        bmptext_restore();
    }

    // Count message length to estimate lines needed (for timer calculation)
    msg_len = 0;
    p = msg;
    while (*p++) msg_len++;

    // Save background
    bmptext_save(cy);

#if GAME_TEXT_POSITION
    // Consume the line anchor (romcall.h MSG_ANCHOR): set by vm_msg_tick.s's speech
    // dispatch just before this call, the default for every other caller.
    MSG_ANCHOR = MSG_NEXT_ANCHOR;
    MSG_NEXT_ANCHOR = MSG_ANCHOR_DEFAULT;
#endif

    // Initialize wait marker state
    MSG_PTR_LO = (u8)((u16)msg & 0xFF);
    MSG_PTR_HI = (u8)(((u16)msg >> 8) & 0xFF);
    msg_wrap_setup();      // MSG_OFFSET past a wide marker, MSG_WRAP_COL
    page_off = MSG_OFFSET;
    MSG_LINE_CY = cy;
    MSG_PAGE_START = cy;   // page budget base for rom_bmptext_segment
    MSG_WAIT_COLOR = color;
    MSG_WAIT_STATE = 0;
    skip_fire_prev = 1;  // Prevent immediate skip if fire held from interaction
    skip_dot_prev = 1;

    // Draw first segment
    bmptext_guard_reset();
    rom_bmptext_segment();
    bmptext_guard_arm();

    msg_active = 1;
    msg_cy = cy;

    if (MSG_SEG_RESULT == 0) {
        // No wait markers - simple message, set dismiss timer.
        msg_timer = (u8)page_frames(msg_len);
    } else {
        // Hit a wait marker or a page break (a message over MSG_MAX_ROWS
        // rows): this page stays up for its own talk delay.
        MSG_WAIT_STATE = 1;
        page_wait();
    }
}

void bmptext_message(const char* msg, u8 cy)
{
    bmptext_message_color(msg, cy, 1);  // Default white
}

void bmptext_tick(void)
{
    u8 skip;

    if (!msg_active) return;

    if (MSG_WAIT_STATE) {
        // In wait state - check for skip input
        skip = check_skip_input();

        // Advance timer by the frames elapsed since the previous pass
        if (MSG_WAIT_TIMER > 0) {
            MSG_WAIT_TIMER = frame_dec(MSG_WAIT_TIMER);
        }

        if (skip || MSG_WAIT_TIMER == 0) {
            // Clear previous text by restoring background (but keep save active)
            restore_keep_active = 1;
            bmptext_restore();

            // Skip past the 0xFF marker
            MSG_OFFSET = MSG_OFFSET + 1;
            MSG_LINE_CY = msg_cy;  // Reset to original Y position (don't stack)

            // Draw next segment
            page_off = MSG_OFFSET;
            bmptext_guard_reset();
            rom_bmptext_segment();
            bmptext_guard_arm();

            // Each page stays up for its own talk delay.  The last page of a
            // paged message used to get a flat 0.5 s "trailing pause", so the
            // tail of a long close-up line (Loom room 54) flashed by.
            if (MSG_SEG_RESULT == 0) {
                MSG_WAIT_STATE = 0;
                msg_timer = (u8)page_frames(MSG_OFFSET - page_off);
            } else {
                page_wait();
            }
        }
    } else {
        // Simple countdown mode (16-bit: a narrator caption outlasts 255)
        if (msg_timer_tick()) {
            bmptext_restore();
            msg_active = 0;
        }
    }
}

void bmptext_clear(void)
{
    if (msg_active) {
        bmptext_restore();
        msg_active = 0;
        msg_timer = 0;
        MSG_WAIT_STATE = 0;
    }
}

u8 bmptext_is_active(void)
{
    return msg_active;
}

// Cancel text without restoring - use when switching rooms/views
// (the old bitmap is about to be replaced anyway, and mask_load_view
// will overwrite the save buffer at $C000)
// bmptext_clear with the restore suppressed: save_active = 0 makes
// bmptext_restore return right after disarming the text guard, so no stale
// background is painted and bmptext_restored_flag stays down.  The guard is
// armed only while msg_active, so clear's msg_active test loses nothing.
void bmptext_cancel(void)
{
    save_active = 0;  // Prevent any later accidental restore of corrupted buffer
    bmptext_clear();
}
