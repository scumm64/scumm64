// SCUMM64 UI System - Header
// Classic LucasArts 9-verb interface

#ifndef UI_H
#define UI_H

#include "mi64_types.h"

// Verb IDs (SCUMM order 1-12, only Talk-to renumbered 13→12)
#define VERB_WALKTO     10
#define VERB_TALKTO     12

// UI Colors
#define UI_BG_COLOR     0   // Black
#define UI_VERB_COLOR   5   // Green
#define UI_SENTENCE_COL 1   // White
#define UI_INV_COLOR    3   // Cyan

// Screen layout (bitmap rows - full bitmap mode, no text mode)
#define UI_MESSAGE_ROW  0   // Message area at top of game view
#define UI_SENTENCE_ROW 18  // Sentence line (row 18 in bitmap)
#define UI_VERB_ROW     19  // Verb grid starts at row 19

// Dialogue options.  With a UI font the scroll
// arrows are the original's 2x3 glyph blocks in cells 0-1, as SC_017 draws
// them at x=0 and the options at x=16; without one, a 1-cell arrow in col 39.
#include "game_limits.h"   /* GAME_UI_FONT */
#if GAME_UI_FONT
#define DLG_TEXT_COL    2
#else
#define DLG_TEXT_COL    0
#endif
#define DLG_WRAP        (39 - DLG_TEXT_COL)   // option chars on one row
// Arrow hit boxes (the dialogue click): column test + row bounds.
#if GAME_UI_FONT
#define DLG_ARROW_HIT(col)  ((col) <= 1)
#define DLG_UP_LAST_ROW     (UI_VERB_ROW + 2)
#define DLG_DOWN_FIRST_ROW  (UI_VERB_ROW + 3)
#else
#define DLG_ARROW_HIT(col)  ((col) >= 38)
#define DLG_UP_LAST_ROW     UI_VERB_ROW
#define DLG_DOWN_FIRST_ROW  23
#endif

// Inventory
#include "game_limits.h"   /* MAX_INVENTORY / VISIBLE_INV — generated from game.json "limits" */

// UI state
extern u8 current_verb;
extern u8 inventory[MAX_INVENTORY];
extern u8 inv_count;
extern u8 room_fullscreen;      // 1 if current room suppresses UI

// Scene-click commit (called from handle_input.s after ego arrives at the
// click target).
// Stages the obj_id into Var[108] (fresh click) or Var[109] (Var[110] set,
// awaiting target), then fires SC_004(area=2, mode=2) to commit. SC_004
// owns Var[107..110] and decides whether to doSentence or wait for more.
void __fastcall__ ui_commit_scene_click(u16 obj_id);

// Debug agent hook (see docs/debugging.md "Agentic Debug Loop"). Fires
// SC_004(area=2, mode=2) without writing Var[108]/[109] — caller is
// expected to have poked Var[108] (and Var[109] if needed) directly via
// the remote monitor first. Used by the keyboard-trigger hook in
// handle_input() to let a `keybuf` from VICE drive reproducible scene
// clicks without pixel-coordinate fragility.
void ui_debug_scene_commit(void);
void __fastcall__ ui_commit_inv_click(u8 row);
void __fastcall__ ui_debug_inv_click(u8 slot);
void __fastcall__ ui_debug_verb_click(u8 verb);
// '^' ($5E) hook: ui_send_scumm_input($0278, $0279|$027A<<8, $027B).
// Drains the key buffer itself (game/ui_core.c).
void ui_debug_input(void);

// Dialogue-choice commit (extracted from handle_input so it's a stable
// break/replay target). dlg_index = selected option 0..dlg_count-1; reads
// verb_id/msg_id from the dlg tables, tears down dialogue mode, and posts
// verb_id to Var[196] for the LS click-wait loop.
void __fastcall__ ui_commit_dialogue_choice(u8 dlg_index);

// Page-nav commit: post a page-up/down verb id to the click channel WITHOUT
// tearing down dialogue mode, and clear the option list so the owning script's
// repopulate fills a fresh page. Used by the multi-page dialogue scroll arrows.
void __fastcall__ ui_commit_dialogue_page(u8 verb_id);

// Text-verb labels (game/verb_labels.s): the VerbOps
// Name text of verb ids GAME_VERB_LABEL_FIRST.., 15 chars + NUL each.
#define VERB_LABEL_LEN 16
#if GAME_VERB_LABEL_COUNT
// The store sits at a fixed address (Bank 17 writes it); verb_labels[i].
#define verb_labels ((char (*)[VERB_LABEL_LEN])VERB_LABELS_ADDR)
// Personality (step 4): the verb under the cursor, drawn in its hi colour;
// ui_hover_poll updates it once per frame (main_loop.s).
extern u8 verb_hover;
void ui_hover_poll(void);
u8 __fastcall__ verb_color(u8 slot, u8 verb);
#endif

// Function prototypes
void ui_init(void);
void ui_draw(void);
void ui_draw_verbs(void);
void ui_clear_area(void);
void ui_set_verb(u8 verb);
void ui_reset_verb(void);  // Reset to "Walk to" after action
void ui_update_sentence(void);
// Every frame (main_loop.s): repaint the sentence line when the game's own
// hover / sentence-state globals changed (game.json "sentence_vars").
void ui_sentence_poll(void);
void ui_draw_inventory(void);
void ui_handle_click(int sprite_x, int sprite_y);
// Scene (game-view) click at the current cursor, no cutscene owning it.
// Personality contract (plan_loom_ega_v3.md M3.8).
void ui_scene_click(void);
#if GAME_KEY_INPUT
void ui_poll_keys(void);   // personality: keys -> input area 4 (game.json "key_input")
#endif
u8 ui_put_string(u8 row, u8 col, const char *str, u8 color);  // cells written

// Inventory functions
void inv_add(u8 item_id);
// Rebuild the inventory cache from obj_state after a savegame load (the load
// pokes obj_state without touching this derived cache). No redraw.
void inv_rebuild(void);
// (ui_sync_inv_globals is gone: the game's inventory script fills the window
// globals itself — MI1 SC_009 writes Var[134..139].)
// Text-verb games: the verb table changed (romcall.h VERB_DIRTY bits),
// repaint what the personality draws from it.
void __fastcall__ ui_verbs_changed(u8 what);

// Message display
void ui_show_message(const char* msg);
void ui_tick(void);  // Call each frame for message timeout

// Command-UI visibility policy (ui_core.c; see the comment there).
// ui_cmd_visible: 1 while the command UI is on screen (set by the
// personality's ui_draw, cleared by ui_clear_area). ui_restore_delay:
// frames until a deferred restore fires (armed on scene end / deferred
// room-change redraws; game_change_room.s mirrors the constant).
#define UI_RESTORE_DELAY 6
extern u8 ui_cmd_visible;
extern u8 ui_restore_delay;

// Dialogue mode UI
void ui_draw_dialogue_options(void);
// ui_recolor_option relocated to Bank 18 — call rom_conv_recolor_option() (romcall.h)
// dlg_draw_room_id retired (write-only; see dialogue.h)

// Message state (for VM WAITMSG opcode)
u8 ui_is_message_active(void);

// No per-verb enabled/dimmed state: all verbs are always available in this project.

#endif
