// Indy3 UI personality — the generic TEXT-VERB interface (plan
// docs/plans/plan_indy3_ega_v3.md M6; labels from game/verb_labels.s).
// Started as a copy of pers/mi1 with every MI1 fact replaced by
// what the verb table says:
//   * every labelled verb that is On is drawn at its own SetXY in its own
//     colour (SC_096 lays out the 14-verb grid, Travel / To Indy / To Henry,
//     the sentence line 100 and the inventory arrows 107/108);
//   * the inventory rows 101..106 are name-var verbs (Text(getName(Var[83+i])))
//     drawn at their SetXY (SC_096 reads them from Var[68+i]/Var[75+i]: a 2x3
//     grid at rows 22-24), not SCUMM64's single column;
//   * the sentence line 100 is a template SC_016 rewrites on every change
//     (getVerb(Var[59]) getName(Var[60]) getVerb(Var[62]) getName(Var[61])),
//     so a relabel repaints it and nothing is polled;
//   * the click protocol is SC_004's: EVERY strip click is (area 1, code =
//     verb id, mode 0) — grid verbs, inventory rows and arrows alike — and a
//     scene click is (area 2, 0, 0) (ScummVM checkExecVerbs passes mode 0
//     for every v3 mouse click; SC_020 reads it as 'check actors first'): SC_004 runs SC_020, which finds the
//     object under the cursor itself (findObject), and walks the ego to an
//     empty click itself (walkActorTo VAR_VIRT_MOUSE), so nothing is poked
//     into a sentence global and nothing walks in C.
// Game facts (verb ids, the click protocol) are legal here by design
// (ui_personality.h).  What is still MI1-shaped (the C inventory cache, the
// fullscreen/cutscene gates) is engine behaviour parked in the personality.

#include "ui.h"
#include "ui_personality.h"
#include "objects.h"
#include "bmptext.h"
#include "dialogue.h"
#include "compat.h"
#include "romcall.h"  // vm_cutscene_active
#include "scene_click.h"

#if GAME_VERB_LABEL_FIRST != 1
#error "text-verb personality: game.json verb_slots.labels must start with the grid (verb 1)"
#endif
#if GAME_TV_SENTENCE_VERB == 0 || GAME_TV_INV_FIRST_VERB == 0 || GAME_TV_INV_ROWS != VISIBLE_INV
#error "text-verb personality: game.json text_verb_ui must declare the sentence, inventory and arrow verbs"
#endif

// The game's sentence verb and inventory verbs (game.json text_verb_ui):
// Indy3 100 / 101..106 / arrows 107, 108 (SC_096, SC_012); Zak 100 /
// 101..106 / arrows 115, 116 (SC_036, SC_020).
#define SENT_VERB       GAME_TV_SENTENCE_VERB
#define INV_VERB_FIRST  GAME_TV_INV_FIRST_VERB
#define INV_UP_VERB     GAME_TV_INV_UP_VERB
#define INV_DOWN_VERB   GAME_TV_INV_DOWN_VERB

u8 current_verb = VERB_WALKTO;
u8 inventory[MAX_INVENTORY];  // BSS (zeroed by crt0, then inv_clear)
u8 inv_count = 1;             // set properly in ui_init

// Per label index: verb id and verb-table slot (game_limits.h, generated
// from game.json verb_slots.labels).  ui_click.s walks the asm copies.
static const u8 label_verb[GAME_VERB_LABEL_COUNT] = GAME_VERB_LABEL_VERB_LIST;
static const u8 label_slot[GAME_VERB_LABEL_COUNT] = GAME_VERB_LABEL_SLOT_LIST;

// Scene click: SC_004 area 2.  The object under the cursor is SC_020's
// business (findObject on VAR_VIRT_MOUSE_X/Y, which the engine mirrors), as
// is walking the ego to an empty click, so the id resolved by the engine's
// own hit-test is not needed.
void __fastcall__ ui_commit_scene_click(u16 obj_id)
{
    (void)obj_id;
    ui_send_scumm_input(2, 0, 0);
}

void ui_scene_click(void)
{
    ui_commit_scene_click(0);
}

// Sentence line: repainted when SC_016 relabels verb 100 (ui_verb_relabel ->
// ui_update_sentence through VERB_DIRTY_LABEL); nothing to poll.
void ui_sentence_poll(void) {}

// (The debug hooks sit in MAIN: HITAIL is the tighter image here.)
void ui_debug_scene_commit(void)
{
    ui_send_scumm_input(2, 0, 0);
}

// Inventory row click: SC_004 area 1 with the row's verb (101 + row); it
// reads the object from Var[83 + row] itself.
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

// Draw every labelled verb that is On at its SetXY in its colour — the grid,
// Travel / To Indy / To Henry (which share the grid's cells and are switched
// in and out by SC_113), the inventory arrows.  The sentence line is a
// template (ui_update_sentence) and the inventory rows are name-var verbs
// (ui_draw_inventory).  Arrows 107/108 carry charset glyph codes as their
// text (\x01\x02 / \x03\x04); until the glyph renderer serves labels they
// draw as ^ / v (the choice MI1 made).
#pragma code-name(push, "HICODE")
static const char arrow_up[] = "^";
static const char arrow_down[] = "v";

void ui_draw_verbs(void)
{
    u8 i;
    if (vm_cutscene_active || dlg_mode || room_fullscreen ||
        !ui_cmd_visible) return;
    for (i = 0; i < GAME_VERB_LABEL_COUNT; i++) {
        u8 slot = label_slot[i], verb = label_verb[i];
        const char* text;
        if (verb == SENT_VERB) continue;
        if (!(*(volatile u8*)(VERB_TABLE_FLAGS + slot) & VERB_FLAG_ON))
            continue;
        if (*(volatile u8*)(VERB_TABLE_HICOLOR + slot) & 0xF0)
            continue;               // saved (saveVerbs): hidden
        text = verb_labels[i];
        if (verb == INV_UP_VERB) text = arrow_up;        // glyph-pair labels
        else if (verb == INV_DOWN_VERB) text = arrow_down;
        ui_put_string(
            (*(volatile u8*)(VERB_TABLE_Y + slot)) >> 3,
            (*(volatile u8*)(VERB_TABLE_X + slot)) >> 3,
            text,
            verb_color(slot, verb));
    }
}
#pragma code-name(pop)

// ui_draw_inventory, ui_verbs_changed, verb_color: hand-asm in ui_sentence.s.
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
// (Var[59..62]) itself and relabels the sentence line through SC_016.
void ui_set_verb(u8 verb)
{
    current_verb = verb;
    ui_send_scumm_input(1, verb, 0);
}

// SC_004 resets the verb to the default (Var[63]) itself; nothing to do.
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
