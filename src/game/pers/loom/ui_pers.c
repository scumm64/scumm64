// Loom UI personality — plan_loom_ega_v3.md M5.7 (first cut).
//
// Loom has no verb grid, sentence line or inventory: its whole UI is the
// distaff, built from IMAGE VERBS (game/ui_verbimg.s draws them as the
// scripts turn them on) and driven by the game's own input script,
// VAR_VERB_SCRIPT = SC_5 (Local[0] = area, Local[1] = code):
//   area 2 (scene click) -> SC_5 chains the perpetual SC_6, which does the
//          hover icon, selection, double-click and the walk itself — so,
//          unlike MI1, NO C-side pre-walk and no pending sentence here;
//   area 1 (verb click)  -> code = the verb under the cursor (ScummVM
//          findVerbAtPos: highest ON slot containing the point), 0 for none.
// Keyboard (area 4) and the text glyphs come later in M5.
//
// The UI strip (rows 18-24) is owned by the scripts: SC_14 (the entry hook)
// redraws the distaff on every room entry, SC_2/SC_3 (cutscene hooks) hide
// and restore it.  So ui_draw does not repaint anything (plan 5.8).
//
// Contract (ui_personality.h): every symbol below exists; the MI1-only
// concepts (sentence, inventory, verb highlight) are empty stubs.

#include "ui.h"
#include "ui_personality.h"
#include "bmptext.h"
#include "compat.h"
#include "romcall.h"
#include "scene_click.h"        // cursor_x / cursor_y

// game/ui_verbimg.s: verb id under cell (col | row<<8), 0 = none.  Linked
// only for image-verb games (game_limits.h GAME_HAS_IMAGE_VERBS); a
// text-verb game on this personality (Indy3's viewer cart, before its M6
// text-verb renderer) has no verb hit-test yet and sends verb 0.
#if GAME_HAS_IMAGE_VERBS
extern u8 __fastcall__ verbimg_find(u16 col_row);
#else
#define verbimg_find(col_row) ((u8)0)
#endif

u8 current_verb = 0;
u8 inventory[MAX_INVENTORY];
u8 inv_count = 0;

void ui_init(void)
{
    u8 row;
    bmptext_init();
    for (row = UI_SENTENCE_ROW; row < 25; row++) {
        ui_pad_line(row, 0, UI_BG_COLOR);
    }
}

void ui_draw(void)
{
    ui_cmd_visible = 1;     // the scripts own the strip (plan 5.8)
}

void ui_draw_verbs(void) {}
void ui_draw_inventory(void) {}
void ui_update_sentence(void) {}
void ui_sentence_poll(void) {}
void ui_set_verb(u8 verb) { (void)verb; }
void ui_reset_verb(void) {}
void inv_add(u8 item_id) { (void)item_id; }
void inv_rebuild(void) {}
void __fastcall__ ui_commit_inv_click(u8 row) { (void)row; }
void __fastcall__ ui_debug_inv_click(u8 slot) { (void)slot; }

// Scene click: post area 2 and let SC_5/SC_6 decide (no pre-walk).
void ui_scene_click(void)
{
    ui_send_scumm_input(2, 0, 0);
}

void __fastcall__ ui_commit_scene_click(u16 obj_id)
{
    (void)obj_id;
    ui_send_scumm_input(2, 0, 0);
}

void ui_debug_scene_commit(void)
{
    ui_send_scumm_input(2, 0, 0);
}

// Verb-strip click: the image verb under the cursor (0 = none, which SC_5
// answers with stopScript(0), as in the original).
void ui_handle_click(int sprite_x, int sprite_y)
{
    u8 col = (u8)((u16)(sprite_x - 24) >> 3);
    u8 row = (u8)((u16)(sprite_y - 50) >> 3);
    ui_send_scumm_input(1, verbimg_find(col | ((u16)row << 8)), 0);
}

void __fastcall__ ui_debug_verb_click(u8 verb)
{
    ui_send_scumm_input(1, verb, 0);
}
