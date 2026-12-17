// Indy4 UI personality: the MI2 personality's design with Indy4's facts
// (docs/plans/plan_indy4_dos_v5.md M5).
//   * SC_018 lays out the text verbs 3..12 (Give/Open/Close, Pick up/Talk to/
//     Look at, Use/Push/Pull at y 159/173/187; Walk to is 10, off screen) and
//     the sentence line, verb 100 at (160,144), centred.
//   * SC_014 rewrites verb 100 from Var[107..110] on every change, so nothing
//     is polled here.
//   * The click protocol is SC_004's (v5: area, code, mode; mode 2 = right
//     button): a strip click is (area 1, code = verb id, 0), a scene click is
//     (area 2, 0, 0).  SC_017 / the hover script find the object under the
//     cursor themselves (findObject on VAR_VIRT_MOUSE_X/Y).
// Inventory: SC_010 fills Var[141..150] and binds verbs 101..110 (SC_132: a
// 2 x 5 grid of 32 x 24 cells from (160,152)) to icon objects in room 98; the
// arrows 111/112 are TEXT verbs (SC_018, glyphs \x01 / \x02) that SC_004
// pages with (Var[126]).  The icons are image verbs (game/ui_verbimg.s): the
// VM draws them as scripts change them, and ui_draw_inventory repaints them
// after the strip is cleared.  Text verbs share the panel (mixed_verbs).

#include "ui.h"
#include "ui_personality.h"
#include "objects.h"
#include "bmptext.h"
#include "dialogue.h"
#include "compat.h"
#include "romcall.h"  // vm_cutscene_active
#include "scene_click.h"

#if GAME_VERB_LABEL_FIRST != 3 || GAME_VERB_LABEL_GRID < 10
#error "Indy4 personality: game.json verb_slots.labels must start with the grid [3, 12]"
#endif

#define SENT_VERB       100   // SC_018
#define INV_VERB_FIRST  101   // SC_132: verbs 101..110 (SC_004 reads Var[141 + i])
#define INV_VERB_LAST   110

u8 current_verb = VERB_WALKTO;
u8 inventory[MAX_INVENTORY];  // BSS (zeroed by crt0, then inv_clear)
u8 inv_count = 1;             // set properly in ui_init

// Per label index: verb id and verb-table slot (game_limits.h, generated
// from game.json verb_slots.labels).  ui_click.s walks the asm copies.
static const u8 label_verb[GAME_VERB_LABEL_COUNT] = GAME_VERB_LABEL_VERB_LIST;
static const u8 label_slot[GAME_VERB_LABEL_COUNT] = GAME_VERB_LABEL_SLOT_LIST;

// Scene click: SC_004 area 2.  The object under the cursor is the scripts' business
// (findObject on VAR_VIRT_MOUSE_X/Y, which the engine mirrors), as is walking
// the ego to an empty click, so the engine's own hit-test is not needed.
void __fastcall__ ui_commit_scene_click(u16 obj_id)
{
    (void)obj_id;
    ui_send_scumm_input(2, 0, 0);
}

void ui_scene_click(void)
{
    ui_commit_scene_click(0);
}

// Sentence line: repainted when SC_014 relabels verb 100 (ui_verb_relabel ->
// ui_update_sentence through VERB_DIRTY_LABEL); nothing to poll.
void ui_sentence_poll(void) {}

// (The debug hooks sit in MAIN: HITAIL is the tighter image here.)
void ui_debug_scene_commit(void)
{
    ui_send_scumm_input(2, 0, 0);
}

// Inventory slot click: SC_004 area 1 with the slot's verb; it reads the
// object from Var[141 + slot] itself.
void __fastcall__ ui_commit_inv_click(u8 row)
{
    ui_send_scumm_input(1, INV_VERB_FIRST + row, 0);
}

void __fastcall__ ui_debug_inv_click(u8 slot)
{
    ui_commit_inv_click(slot);
}

void __fastcall__ ui_debug_verb_click(u8 verb)
{
    ui_send_scumm_input(1, verb, 0);
}

// Draw every labelled verb that is On at its SetXY in its colour; a Center()ed
// verb is centred on its X (ui_click.s label_at mirrors this).  The sentence
// line is a template (ui_update_sentence).
#pragma code-name(push, "HICODE")
void ui_draw_verbs(void)
{
    u8 i;
    if (vm_cutscene_active || dlg_mode || room_fullscreen ||
        !ui_cmd_visible) return;
    for (i = 0; i < GAME_VERB_LABEL_COUNT; i++) {
        u8 slot = label_slot[i], verb = label_verb[i];
        const char* text;
        u8 x;
        if (verb == SENT_VERB) continue;
        if (!(*(volatile u8*)(VERB_TABLE_FLAGS + slot) & VERB_FLAG_ON))
            continue;
        if (*(volatile u8*)(VERB_TABLE_HICOLOR + slot) & 0xF0)
            continue;               // saved (saveVerbs): hidden
        text = verb_labels[i];
        x = *(volatile u8*)(VERB_TABLE_X + slot);
        if (*(volatile u8*)(VERB_TABLE_FLAGS + slot) & VERB_FLAG_CENTER) {
            u8 half = ui_str_len(text) << 2;
            x = (x > half) ? (u8)(x - half) : 0;
        }
        ui_put_string(
            (*(volatile u8*)(VERB_TABLE_Y + slot)) >> 3,
            x >> 3,
            text,
            verb_color(slot, verb));
    }
}

extern void __fastcall__ verbimg_draw_slot(u8 slot);   // game/ui_verbimg.s

void ui_draw_inventory(void)
{
    u8 slot;
    if (vm_cutscene_active || dlg_mode || room_fullscreen ||
        !ui_cmd_visible) return;
    for (slot = GAME_VERB_SLOT(INV_VERB_FIRST);
         slot <= GAME_VERB_SLOT(INV_VERB_LAST); slot++) {
        if (*(volatile u8*)(VERB_TABLE_FLAGS + slot) & VERB_FLAG_ON)
            verbimg_draw_slot(slot);
    }
}
#pragma code-name(pop)

// ui_verbs_changed, verb_color: hand-asm in ui_sentence.s.
// ui_update_sentence: hand-asm in ui_sentence.s.
extern void ui_update_sentence(void);

void ui_init(void)
{
    u8 row, i;
    bmptext_init();
    for (row = UI_SENTENCE_ROW; row < 25; row++) {
        ui_pad_line(row, 0, UI_BG_COLOR);
    }
    for (i = 0; i < MAX_INVENTORY; i++) {
        inventory[i] = 0;
    }
    inv_count = 0;
    current_verb = VERB_WALKTO;
}

void ui_draw(void)
{
    ui_clear_area();
    if (!dlg_mode) {
        ui_cmd_visible = 1;  // before the draws — they gate on it (ui_core.c)
        ui_draw_verbs();
        ui_draw_inventory();
        ui_update_sentence();
    }
}

// A strip verb was clicked: SC_004 area 1.  It keeps the sentence state
// (Var[107..111]) itself and relabels the sentence line through SC_014.
void ui_set_verb(u8 verb)
{
    current_verb = verb;
    ui_send_scumm_input(1, verb, 0);
}

// SC_004 resets the verb to the default (Var[111]) itself; nothing to do.
void ui_reset_verb(void) {}

// Inventory cache (engine behaviour parked here, as in pers/mi1): the
// owner == ego objects in id order; findInventory and the inventory script
// read it.
void inv_add(u8 item_id)
{
    if (inv_count < MAX_INVENTORY) {
        inventory[inv_count++] = item_id;
    }
}

void inv_rebuild(void)
{
    u8 i;
    inv_count = 0;
    for (i = COMPACT_ID_BASE; i < MAX_OBJECTS; i++) {
        if (obj_is_in_inventory(i)) {
            if (inv_count < MAX_INVENTORY) {
                inventory[inv_count++] = i;
            }
        }
    }
}
