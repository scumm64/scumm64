// SCUMM64 Dialogue System - Script-driven dialogue choices
// Replaces hardcoded DialogueTree with VM-driven opcodes

#ifndef DIALOGUE_H
#define DIALOGUE_H

#include "mi64_types.h"

// Maximum dialogue choices visible at once
#define MAX_DIALOGUE_CHOICES 6

// UI colors for dialogue options
#define COLOR_OPTION_NORMAL 15    // Light gray
#define COLOR_OPTION_HILITE 1     // White

// Script-driven dialogue state — fixed low-RAM addresses
// CRITICAL: These MUST NOT be in $A000-$BFFF (DATA/BSS segment banking hazard).
// During ROM calls, EasyFlash ROMH maps over $A000-$BFFF, corrupting any
// C variables in that range. Using fixed addresses in $02DA-$02EB (safe low RAM).
#define DLG_STATE_BASE        0x02DA
#define dlg_mode              (*(volatile u8*)(DLG_STATE_BASE + 0))   // $02DA
#define dlg_count             (*(volatile u8*)(DLG_STATE_BASE + 1))   // $02DB
#define dlg_choice_ids        ((volatile u8*)(DLG_STATE_BASE + 2))    // $02DC-$02E1 (6 bytes)
#define dlg_msg_ids           ((volatile u8*)(DLG_STATE_BASE + 8))    // $02E2-$02E7 (6 bytes)
#define dlg_selected          (*(volatile u8*)(DLG_STATE_BASE + 14))  // $02E8
#define dlg_scroll            (*(volatile u8*)(DLG_STATE_BASE + 15))  // $02E9
// $02EA (DLG_STATE_BASE + 16) was dlg_pending_result: never set, retired.
#define dlg_has_more          (*(volatile u8*)(DLG_STATE_BASE + 17))  // $02EB
// Row-to-option map and draw room ID at $0C18-$0C1E.  The rom_copier view
// sweep ($0B40-$1C3F) overwrites this area on every regular LDROOM, so it
// holds only dialogue state that is rebuilt whenever a dialogue opens.
#define DLG_ROW_BASE          0x0C18
#define dlg_row_to_option     ((volatile u8*)(DLG_ROW_BASE))          // $0C18-$0C1D (6 bytes)

// --- Fullscreen dialogue background ----------------------------------------
// A fullscreen room has no verb strip, so the menu is drawn straight over the
// room image.  That is what SCUMM does: a 200-tall room is setScreen(0,200),
// which leaves kVerbVirtScreen with height 0, and drawVerb() sets
// _string[4].ypos to the verb's own y so findVirtScreen() routes the string
// into kMainVirtScreen — on top of the artwork.
//
// Rows 18-24 of the artwork are parked in the $C000 buffer for the life of the
// menu and handed back on teardown — the direct analogue of ScummVM's
// restoreVerbBG().  That buffer is SHARED with bmptext's message background
// (gfx/bmptext_save_region.s holds one layout for each) and only one may be
// parked at a time, so bmptext_save() hands the artwork back before it takes
// the buffer and sets dlg_dirty so the menu repaints once the message is gone.
//
// Holds current_room+1 while parked, 0 otherwise.  Storing the room id rather
// than a bare flag makes the restore self-validating: $19A5 is inside
// engine_state_save Window 2, so it SURVIVES a room load, and a bare flag
// would spray the old room's pixels over the new room's view.
#define dlg_bg_saved          (*(volatile u8*)0x19A5)

// Implemented in game/dlg_bg.s (hand ASM — see that file's header).
void dlg_bg_take(void);      // park rows 18-24, or repaint them if already ours
void dlg_bg_restore(void);   // hand them back; leaves $C000 holding neither
                             // a text background nor the z-mask
void dlg_clear_area(void);   // dialogue teardown: restore the artwork in a
                             // fullscreen room, blank the UI strip otherwise

// Per-row drawn text width, parallel to dlg_row_to_option[] (0 = row unused).
// The hover highlight recolours Color RAM, and in a fullscreen room the cells
// beyond the text hold ROOM IMAGE — recolouring the full 39 columns tinted the
// artwork, and de-highlighting wrote the option colour over it rather than the
// original.  Bounding the recolour to what was actually drawn keeps the image's
// own colours untouched.  Harmless in a normal room (the surplus cells are
// black either way).  $19A6-$19AB, in the str29 carve beside dlg_bg_saved.
#define DLG_ROW_LEN_BASE      0x19A6
#define dlg_row_len           ((volatile u8*)(DLG_ROW_LEN_BASE))   // $19A6-$19AB

// Page-nav (multi-page dialogue scroll) — engine-agnostic registration.
// A dialogue that holds more options than fit in one 6-slot page (e.g. the
// insult swordfight, where the learned-insult pool can hold 16) registers a
// page-up and/or page-down verb id via OP_DIALOGUE_ADD with a sentinel msg_id
// (DLG_MSG_PAGE_UP/DOWN). The engine renders an arrow when a verb is registered
// and, on click, posts that verb id to the click channel WITHOUT tearing down
// dialogue mode (ui_commit_dialogue_page), so the owning script advances its own
// page index and repopulates the list. The verb id comes from the script — the
// engine never names a specific game's verb. 0 = arrow disabled.
// Stored in the freed $0304-$0306 region (see romcall.h).
#define dlg_page_up_verb      (*(volatile u8*)0x0304)
#define dlg_page_down_verb    (*(volatile u8*)0x0305)

// --- Deferred menu repaint + scroll continuity -----------------------------
// Two transient flags in the str29 carve ($19A0-$19C1, plain RAM in every
// cart mode, swept by engine_state_save Window 2).  NOT in page
// $02/$03: the dialogue CMD handlers run from MAIN, and $0300-$033B is the
// install_rom_blob stomp zone (see romcall.h VM_SENTENCE_START_CMD).
//
// dlg_dirty — the option list changed but has not been repainted yet.  The VM
// can only hand the game loop ONE dialogue command per frame (every
// OP_DIALOGUE_ADD yields the slot, and the CMD channel at $CF8D is 1-deep),
// so a 6-option menu arrives over 6+ frames.  Repainting on each arrival cost
// N full repaints of an N-option list — O(N^2) ROM message fetches and bitmap
// renders — and made the menu visibly fill in one line at a time.  The CMD
// handlers now only set this flag; the repaint happens on the first frame that
// consumes no dialogue command, i.e. once the owning script has stopped
// adding.  If a script pauses mid-build (a nested call that yields), the
// repaint fires early and the flag simply re-arms — a few repaints instead of
// one, never worse than the old per-add behaviour.
//
// dlg_keep_scroll — carry dlg_scroll across an arrow-driven rebuild.  The
// page-nav arrows do NOT page: MI1's insult scroll slides the script's window
// by ONE entry (SC_077 does Var[237] -+= 1 and SC_072 renders a 6-wide window
// from there), and the script rebuilds the list via DIALOGUE_BEGIN, which
// would otherwise reset dlg_scroll to 0.  Since dlg_scroll indexes into that
// window, preserving it turns the flip into a clean one-entry slide; zeroing
// it made a click on the down arrow jump BACKWARD (window [3,4,5] of entries
// 0-5 became [1,2,3] of entries 1-6).  Set by ui_commit_dialogue_page,
// consumed by the DIALOGUE_BEGIN handler.
#define dlg_dirty             (*(volatile u8*)0x19A0)
#define dlg_keep_scroll       (*(volatile u8*)0x19A1)

// --- Menu message source (snapshot of DLG_SOURCE taken at DIALOGUE_BEGIN) ---
// DLG_SOURCE_BANK ($1DA8) cannot be trusted to still describe the open menu by
// the time the menu is drawn, because it carries TWO meanings: the message
// source of the thing being fetched, and a transient "this text came from ROM,
// run ASCII->PETSCII on it" flag.  Anything that fetches a message or launches
// a script repoints it, and two of those writers set the bank WITHOUT touching
// DLG_SOURCE_MSG_TBL:
//
//   room_msg.s crm      — cross-room message: bank = the other room's bundle
//   vm_rom.c  ~$4076    — cross-room startObject: bank = the target's room
//
// Either leaves a live menu reading THIS room's table offsets out of ANOTHER
// room's bank.  Observed in room 51: bank 45 (room 29, reachable because the
// carried rubber chicken has initial_room 29) against table $2C96 (room 51's,
// count 115) — choice 45 decoded as \xda\x02\xfaJ\x0e^Z^^..., choices 86/87 as
// out-of-range empties.  The menu drew garbage while clicking still worked,
// because the choice_id path never reads the message source.
//
// So the menu keeps its own copy, written once when the menu opens and read
// back around every option fetch (see dlg_opt_text).  Same save/restore shape
// setobjname.s uses for the setObjectName fetch.
//
// The copy is taken by the VM, inside the OP_DIALOGUE_BEGIN handler, NOT by
// MAIN after rom_vm_tick.  DIALOGUE_BEGIN does not yield, so the tick goes on
// to run every other slot before MAIN sees anything; a PRINT from any of them
// repoints DLG_SOURCE (a streaming room script overwrites it with
// ROOM_SCRIPT_BANK / ROOM_MSG_TBL) and MAIN pinned that instead.  A global
// script's menu then indexed the ROOM's much shorter table, every option id
// fell out of range, and the menu rendered as blank lines while still
// suppressing the verbs via scene_active — cursor alive, nothing clickable.
// $19A2-$19A4: the str29 carve, swept by engine_state_save Window 2.
#define dlg_src_bank          (*(volatile u8*)0x19A2)
#define dlg_src_tbl_lo        (*(volatile u8*)0x19A3)
#define dlg_src_tbl_hi        (*(volatile u8*)0x19A4)

// Initialize dialogue state
void dialogue_init(void);
// An input menu's click (dlg_mode 2; game/input_menu.s, GAME_INPUT_MENU only).
void input_menu_click(void);

#endif
