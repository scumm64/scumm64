// SCUMM64 pause menu — F5 save/load UI (fixed slots)
// ============================================================
// Modal pause screen over the UI area (rows 18-24).  The room view
// keeps showing the frozen scene; the verb/inventory area is replaced
// by three text rows:
//
//   row 18:  status line ("Paused - click a slot ...", results)
//   row 20:  Save:  1  2  3  4  5  6  7  8
//   row 22:  Load:  1  2  3  4  5  6  7  8
//
// F5 toggles the menu (edge-triggered; direct matrix scan in
// pause_f5.s — KERNAL GETIN is dead, all IRQ sources are masked).
// While open, pause_menu_frame() consumes the whole frame: the main
// loop skips VM ticks, actor/NPC updates and input handling, so the
// game is genuinely frozen; only the cursor sprite stays live.
// Clicking a slot digit on the Save row writes MI64.SAV<n>; on the
// Load row it loads it (saveload.s).  A successful load closes the
// menu and lets the queued pending-room change rebuild scene + UI.
//
// Slots are NOT pre-probed on open: on a real 1541 eight header reads
// would stall the menu for seconds.  Loading an empty slot just
// reports "Empty slot." (backed by the two-pass loader, which never
// touches live state on a bad/missing file).
//
// Boot mode (SAVE_BOOT_MENU, game.json limits.boot_menu; docs/plan_mi2_hub_
// carts.md section 9): a hub cart's boot script asks for this menu through
// the save mailbox ($10, or $11 with "New game") when there is no trip to
// resume.  Load row only, no F5 resume; it answers in the res var when it
// closes: SAVE_OK after a load, SAVE_NEW_GAME for "New game".  The script
// waits on that answer, so the game never starts without one.
//
// This file is the game-specific VISUAL layer (layout, wording,
// colors) over the engine-generic saveload core — meant to be easy to
// restyle per game.  Keep engine knowledge (formats, protocols) out.

// SPACE: this whole translation unit's CODE lives in HICODE — the
// $E000 high-RAM image copied from cart at boot (c64_4000.cfg HITAIL /
// util/boot0.s), not in MAIN.  Legal because the menu is cold and is
// reached only from the main loop: never from ROM-side code and
// never from an IRQ handler, the two contexts that can run with
// KERNAL mapped over $E000.  See the HICODE comment in c64_4000.cfg
// before moving anything else there.  RODATA/DATA already lived in the
// same image, so the string literals below don't move.

#include "compat.h"
#include "ui.h"
#include "dialogue.h"
#include "saveload.h"
#include "romcall.h"

#pragma code-name(push, "HICODE")

// Fixed low RAM (romcall.h), not MAIN DATA.
#define cursor_x (*(volatile int*)CURSOR_X_ADDR)
#define cursor_y (*(volatile int*)CURSOR_Y_ADDR)
// obj_class.s
void set_sprite_pos(u8 sprite, int x, int y);
extern void cursor_pulse_update(void);
#if GAME_MENU_RESUME_SCRIPT
// romcall_asm.s — GAME_MENU_RESUME_FIXUP starts the strip script nested.
extern void __fastcall__ rom_vm_start_global_script_nested(u8 script_num);
#endif
// pause_f5.s — direct matrix scan of the F5 key (column 0 / row bit 6)
u8 pm_f5_down(void);
// game/ui_pad_line.s (declared in ui.c, not ui.h)
void ui_pad_line(u8 row, u8 start_col, u8 color);

#define PM_STATUS_ROW   18
#define PM_SAVE_ROW     20
#define PM_LOAD_ROW     22
#define PM_SLOT_COL0    8   // first digit column; stride 3, slots 1..8
#define PM_N_SLOTS      8

u8 pm_active = 0;   // main_loop.s gates the pre-camera walk step on it
#if SAVE_BOOT_MENU
// 0 = the F5 menu; 1 = boot mode, load only; 2 = boot mode with "New game"
static u8 pm_boot = 0;
#define PM_NEW_COL      2   // "New game" on the save row, columns 2..9
#endif
static u8 prev_f5 = 0;
static u8 prev_fire = 1;    // require a release after opening

static void pm_status(const char *msg)
{
    ui_pad_line(PM_STATUS_ROW, 0, UI_BG_COLOR);
    ui_put_string(PM_STATUS_ROW, 2, msg, UI_SENTENCE_COL);
}

// The slot digits, each at its own column (PM_SLOT_COL0 + 3*(n-1)) — the
// grid pm_click maps a click through.  One "1  2  3 ..." string only lands
// there in a fixed 8-px font: in a proportional UI font (Loom on MI1's)
// the digits packed 2 columns apart, so the "7" on screen sat in
// slot 5's click zone and saves/loads silently hit the wrong file.
static void pm_digits(u8 row)
{
    char d[2];
    u8 c;
    d[0] = '1';
    d[1] = 0;
    for (c = PM_SLOT_COL0; c < PM_SLOT_COL0 + PM_N_SLOTS * 3; c += 3) {
        ui_put_string(row, c, d, UI_INV_COLOR);
        ++d[0];
    }
}

static void pm_draw(void)
{
    ui_clear_area();
#if SAVE_BOOT_MENU
    if (pm_boot) {
        pm_status("Load a saved game.");
        if (pm_boot == 2)
            ui_put_string(PM_SAVE_ROW, PM_NEW_COL, "New game", UI_VERB_COLOR);
        ui_put_string(PM_LOAD_ROW, 2, "Load:", UI_VERB_COLOR);
        pm_digits(PM_LOAD_ROW);
        return;
    }
#endif
    pm_status("Paused - click a slot.  F5 resumes.");
    ui_put_string(PM_SAVE_ROW, 2, "Save:", UI_VERB_COLOR);
    ui_put_string(PM_LOAD_ROW, 2, "Load:", UI_VERB_COLOR);
    pm_digits(PM_SAVE_ROW);
    pm_digits(PM_LOAD_ROW);
}

static void pm_open(void)
{
    pm_active = 1;
    prev_fire = 1;
    pm_draw();
}

static void pm_close(u8 redraw)
{
    pm_active = 0;
    // The raster IRQ latches fire edges unconditionally, including the ones
    // aimed at THIS menu (which does its own prev_fire edge detection while
    // it owns the frame).  Drop the latch on the way out or the click that
    // picked "resume" is delivered a second time, into the game, at the
    // cursor position the menu left behind.
    POKE(INPUT_CLICK_PENDING_ADDR, 0);
#if GAME_UI_STRIP_SCRIPT
    // The scripts own the strip (Loom's distaff, plan_loom_ega_v3.md M5.8),
    // so ui_draw paints nothing and the menu's rows stayed on screen.  Clear
    // them on every close.  After a load the room load carries this blank
    // strip over and the entry hook redraws it (game.json "menu_load");
    // on a plain resume the game's own strip script repaints it here
    // (game.json "menu_resume").
    ui_clear_area();
    if (redraw) {
        ui_draw();
        GAME_MENU_RESUME_FIXUP();
    }
#else
    if (redraw)
        ui_draw();
#endif
}

#if SAVE_BOOT_MENU
// Close the boot menu with its answer for the waiting script.
static void pm_answer(u8 code, u8 redraw)
{
    pm_boot = 0;
    save_result = code;
    POKE(SAVELOAD_RES_ADDR, code);
    POKE(SAVELOAD_RES_ADDR + 1, 0);
    pm_close(redraw);
}

// save_poll's $10 / $11 request (saveload.s): bit 0 offers "New game".
void __fastcall__ pm_boot_open(u8 req)
{
    pm_boot = (u8)((req & 1) + 1);
    pm_open();
    // The pointer: at boot the screen is still blank, and the blank branch
    // of the main loop keeps every sprite off, so the F5 menu's usual
    // assumption (cursor already on, in play) does not hold.  cursor_tick
    // only moves a cursor whose sprite 0 is enabled.  While the menu owns
    // the frame nothing else writes $D015, so once is enough; the room
    // change after a load (or the intro) takes the sprites over again.
    POKE(VIC_SPR_ENABLE, PEEK(VIC_SPR_ENABLE) | 1);
}
#endif

static const char *pm_err_msg(u8 st)
{
#if GAME_CART_ID
    if (st == SAVE_ERR_OTHER_CART)
        return "Saved with another cartridge.";
#endif
    if (st == SAVE_ERR_EMPTY)
        return "Empty slot.";
    if (st == SAVE_ERR_NODEV)
        return "No disk drive on device 8.";
    return "Disk error.";
}

static void pm_do(u8 is_load, u8 slot)
{
    u8 st;
    if (slot < 1 || slot > PM_N_SLOTS)
        return;
    if (is_load) {
        pm_status("Loading...");
        st = save_read(slot);
        if (st == SAVE_OK) {
            // This menu bypasses the game's own save screen; put back what
            // that screen leaves behind (game.json "menu_load", per game).
            GAME_MENU_LOAD_FIXUP();
            // Pending-room mailbox is set; the room change rebuilds
            // scene + UI from the restored state on the next frame.
#if SAVE_BOOT_MENU
            if (pm_boot) {
                pm_answer(SAVE_OK, 0);
                return;
            }
#endif
            pm_close(0);
        } else {
            pm_status(pm_err_msg(st));
        }
    } else {
        pm_status("Saving...");
        st = save_write(slot);
        if (st == SAVE_OK) {
            pm_status("Game saved.");
        } else {
            pm_status(pm_err_msg(st));
        }
    }
}

static void pm_click(void)
{
    int sx = cursor_x - 24;
    int sy = cursor_y - 50;
    u8 col, row;

    if (sx < 0 || sy < 0)
        return;
    row = (u8)(sy >> 3);
    col = (u8)(sx >> 3);
#if SAVE_BOOT_MENU
    if (pm_boot && row == PM_SAVE_ROW) {
        if (pm_boot == 2 && col >= PM_NEW_COL && col < PM_NEW_COL + 8)
            pm_answer(SAVE_NEW_GAME, 1);
        return;                 // no Save row in boot mode
    }
#endif
    if (col < PM_SLOT_COL0 || col >= PM_SLOT_COL0 + PM_N_SLOTS * 3)
        return;
    if (row != PM_SAVE_ROW && row != PM_LOAD_ROW)
        return;
    // Slot = (col - PM_SLOT_COL0) / 3 + 1, by subtraction: a `/ 3` here was
    // MAIN's only division and linked all of cc65's udiv.o (79 B of MAIN).
    for (sy = 1; col >= PM_SLOT_COL0 + 3; col -= 3)
        ++sy;
    pm_do(row == PM_LOAD_ROW ? 1 : 0, (u8)sy);  // (?: — `(u8)(a == b)` links makebool)
}

// Called once per frame from the main loop, right after
// switch_to_bitmap().  Returns nonzero when the frame was consumed
// (menu open or just toggled) — the caller then skips input/VM/actor
// processing for this frame.
u8 pause_menu_frame(void)
{
    u8 f5 = pm_f5_down();
    u8 joy, fire;

    // Debug agent (replay/test drivers): PETSCII '('=$28 → toggle the
    // menu (same guards as F5); ')'=$29 → slot action, args $0278 =
    // 1 for load / 0 for save, $0279 = slot 1..8.  Mirrors the debug
    // hooks in handle_input, which don't run while the menu owns the
    // frame.  Keyboard buffer bytes are poked by the monitor, never
    // typed (KERNAL scan is dead), so this can't fire accidentally.
    if (PEEK(0xC6) > 0 && PEEK(0x0277) == 0x28) {
        POKE(0xC6, 0);
        POKE(0x0277, 0);
        if (pm_active) {
#if SAVE_BOOT_MENU
            if (!pm_boot)
#endif
            pm_close(1);
        } else if (!vm_cutscene_active && !dlg_mode && !room_fullscreen) {
            pm_open();
        }
        return 1;
    }
    if (pm_active && PEEK(0xC6) > 0 && PEEK(0x0277) == 0x29) {
        u8 is_load = PEEK(0x0278);
        u8 slot = PEEK(0x0279);
        POKE(0xC6, 0);
        POKE(0x0277, 0);
        POKE(0x0278, 0);
        POKE(0x0279, 0);
#if SAVE_BOOT_MENU
        if (pm_boot && !is_load) {  // boot mode: no Save row; "save" = New game
            if (pm_boot == 2)
                pm_answer(SAVE_NEW_GAME, 1);
            return 1;
        }
#endif
        pm_do(is_load, slot);
        return 1;
    }

    if (!pm_active) {
        if (f5 && !prev_f5 &&
            !vm_cutscene_active && !dlg_mode && !room_fullscreen) {
            pm_open();
            prev_f5 = f5;
            return 1;
        }
        prev_f5 = f5;
        return 0;
    }

    if (f5 && !prev_f5) {
        prev_f5 = f5;
#if SAVE_BOOT_MENU
        if (!pm_boot)           // boot mode has nothing to resume
#endif
        pm_close(1);
        return 1;
    }
    prev_f5 = f5;

    joy = PEEK(0xDC00);
    // cursor_tick steps the pointer and writes sprite 0 at 50 Hz (Phase 2);
    // the menu's hotspot is the same 12/10, so there is nothing to do here.
    // joy is still read above for the menu's own fire edge.
    cursor_pulse_update();

    fire = (u8)(!(joy & 0x10));
    if (fire && !prev_fire)
        pm_click();
    prev_fire = fire;
    return 1;
}

#pragma code-name(pop)
