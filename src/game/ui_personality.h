// UI personality seam.
//
// The UI is split into an engine-generic CORE (game/ui_core.c +
// ui_pad_line.s: text output, top-line messages, dialogue-bridge option
// UI, SCUMM input dispatch mechanism) and a game PERSONALITY module
// selected at LINK TIME (game/pers/<id>/ — MI1: 9-verb grid + sentence
// line + inventory window).  There is no runtime indirection: both
// halves export fixed symbol names and the Makefile links exactly one
// personality.
//
// PERSONALITY CONTRACT — every pers module must define (prototypes live
// in ui.h; a personality without a concept keeps an empty stub so
// engine call sites and the keybuf debug/replay hooks stay linkable):
//   ui_init, ui_draw, ui_draw_verbs, ui_draw_inventory,
//   ui_update_sentence, ui_handle_click, ui_scene_click, ui_set_verb,
//   ui_reset_verb,
//   ui_commit_scene_click, ui_commit_inv_click,
//   inv_add,
//   ui_debug_scene_commit, ui_debug_inv_click, ui_debug_verb_click,
//   current_verb, inventory[], inv_count
//
// A game with text-verb labels (GAME_VERB_LABEL_COUNT, game.json
// verb_slots.labels) also defines ui_verbs_changed and ui_hover_poll (ui.h).
//
// Inside a personality module, game facts (verb ids, click-protocol
// codes, grid geometry, connective strings) are legal by design — the
// engine/game rule reads: game knowledge lives in data, converted
// scripts, or the game's personality module. Engine core stays clean.

#ifndef UI_PERSONALITY_H
#define UI_PERSONALITY_H

#include "mi64_types.h"

// --- Core services available to personality modules ---

// Stage Globals[20..22] = (area, code, mode) and synchronously run the
// SCUMM input script (VAR_VERB_SCRIPT routing, default SC_004-style).
// Mechanism is game-agnostic; the (area, code) VALUES a personality
// sends are its own game's input-script contract.
void ui_send_scumm_input(u8 area, u16 code, u8 mode);

// String length (NULL-safe).
u8 ui_str_len(const char* s);

// Hand-written 6502 in game/ui_pad_line.s. Pure RAM writers.
// ui_pad_line clears cols [start_col,39].
void ui_pad_line(u8 row, u8 start_col, u8 color);


#endif /* UI_PERSONALITY_H */
