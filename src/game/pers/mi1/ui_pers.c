// MI1 UI personality — classic LucasArts 9-verb interface (verbs, sentence
// line, inventory window).  Game knowledge is LEGAL here by design: this
// module is selected at link time for GAME=mi1-ega and implements the
// personality half of the seam contract in ui_personality.h.  Moved
// verbatim out of the old monolithic ui.c.

#include "ui.h"
#include "ui_personality.h"
#include "objects.h"
#include "bmptext.h"
#include "dialogue.h"
#include "compat.h"
#include "romcall.h"  // For vm_cutscene_active
#include "scene_click.h" // engine state for ui_scene_click (M3.8)



// Var[110] (SCUMM "explicit verb / awaiting target" sentinel) at $CCFC.
// MI1's live sentence globals (game.json "sentence_vars" -> game_limits.h):
// Var[110] awaiting, Var[108]/[109] obj1/obj2, Var[180] SC_023's hover.
// Defined here so it's reachable from the SCUMM-input helpers below as well
// as ui_set_verb / ui_reset_verb.
#define VAR110_ADDR        GS_SENT_AWAITING_ADDR

// Scene-click commit. Var[110] is the SCUMM "awaiting target" sentinel set
// by SC_004 itself when an inventory click on a USE_WITH/USE_ON/GIVE item
// runs through SC_008. If it's set, this clicked scene object is the second
// object (obj2 → Var[109]). Otherwise it's the first object (obj1 → Var[108]).
// Either way, fire SC_004(2, 0, 2) and let SC_004's Local[0]==2 commit gate
// decide whether the sentence is complete enough to doSentence.
void __fastcall__ ui_commit_scene_click(u16 obj_id)
{
    if (PEEK(VAR110_ADDR) != 0) {
        POKE(GS_SENT_OBJ2_ADDR, (u8)obj_id);              // obj2 lo
        POKE(GS_SENT_OBJ2_ADDR + 1, (u8)(obj_id >> 8));   // obj2 hi
    } else {
        POKE(GS_SENT_OBJ1_ADDR, (u8)obj_id);              // obj1 lo
        POKE(GS_SENT_OBJ1_ADDR + 1, (u8)(obj_id >> 8));   // obj1 hi
    }
    ui_send_scumm_input(2, 0, 1);
}

// Every frame (main_loop.s).  SC_023 (started at boot via
// rom_vm_start_global_script_nested(23)) owns the hovered-object id in
// Var[180]: it runs every VM tick, reads VAR_VIRT_MOUSE_X/Y, dispatches
// `findObject`, and writes Var[180].  Detect changes here and refresh the
// sentence line (verb 100's template reads these globals live).  The
// obj1/awaiting reads cover SC_004's commit/awaiting state changes during
// click dispatch.
void ui_sentence_poll(void)
{
    static u16 last_v180 = 0xFFFE;     // unique sentinel forces first redraw
    static u16 last_v108 = 0xFFFE;
    static u8  last_v110 = 0xFE;
    u16 cur_v180 = (u16)PEEK(GS_SENT_HOVER_ADDR) | ((u16)PEEK(GS_SENT_HOVER_ADDR + 1) << 8);
    u16 cur_v108 = (u16)PEEK(GS_SENT_OBJ1_ADDR) | ((u16)PEEK(GS_SENT_OBJ1_ADDR + 1) << 8);
    u8  cur_v110 = PEEK(VAR110_ADDR);
    // Var[180] = 0xFFFF is SCUMM's cache-invalidate sentinel set
    // by SC_004 after every commit; it lives one frame before SC_023
    // overwrites it.  Treat it as "no change in hover" for the
    // change detector — Var[108]/Var[110] changes still trigger
    // a redraw via the conditions below.  ui_update_sentence has
    // its own 0xFFFF mask so any redraw renders correctly.
    u16 eff_v180 = (cur_v180 == 0xFFFF) ? last_v180 : cur_v180;
    if (eff_v180 != last_v180 || cur_v108 != last_v108 || cur_v110 != last_v110) {
        last_v180 = eff_v180;
        last_v108 = cur_v108;
        last_v110 = cur_v110;
        ui_update_sentence();
    }
}

// Debug agent hook — fire SC_004(area=2, mode=2) without touching the
// SCUMM sentence vars. Caller (the keyboard-trigger in handle_input)
// expects an agent script to have poked Var[107]/[108]/[109] via the
// VICE remote monitor first. See docs/debugging.md "Agentic Debug Loop".
// SPACE: the three ui_debug_* agent hooks live in HICODE (the
// $E000 high-RAM image, c64_4000.cfg) rather than MAIN.  HICODE-eligible for
// the documented reasons: they are reached ONLY from handle_input's
// keyboard-trigger in the main loop — never from ROM-side (bank 17/18)
// code and never from an IRQ/NMI handler — and they are cold (debug-agent
// driven, see docs/debugging.md).  They call ui_send_scumm_input /
// ui_commit_inv_click, which stay in MAIN; HICODE -> MAIN calls are fine.
#pragma code-name(push, "HICODE")
void ui_debug_scene_commit(void)
{
    ui_send_scumm_input(2, 0, 1);
}
#pragma code-name(pop)

// Inventory-slot commit. `row` is the visible inventory window row
// (0..VISIBLE_INV-1); SC_004 maps it to an obj_id via Var[134+row] (filled by
// the inventory script, SC_009), assigning Var[108]=obj1 (or Var[109]=obj2 when
// Var[110] is already set from a prior USE/GIVE) and kicking SC_008 to detect
// USE_WITH/USE_ON. This is the *only* place the sentence's first object is set
// for an inventory item, and SC_008's awaiting-target sentinel (Var[110]) is
// genuine engine state — not faithfully reconstructable by poking the sentence
// vars (which is why an inventory→scene combine couldn't be replayed before).
//
// Extracted from ui_handle_click as a stable break/replay target so
// replay_record.py can capture inventory clicks and replay_play.py can
// reproduce them through the real SC_004/SC_008 path (mirrors how
// ui_commit_scene_click / ui_set_verb are labeled). See
// tools/emulator/replay_record.py KNOWN follow-up #1.
void __fastcall__ ui_commit_inv_click(u8 row)
{
    ui_send_scumm_input(1, 101 + row, 1);
    // Refresh sentence-line from the (now possibly updated) Var[107..109]
    // — SC_004 may have changed Var[108]/Var[110] by the next tick.
    ui_update_sentence();
}

// Debug agent hook — fire the inventory-click path for a visible window slot
// (0..VISIBLE_INV-1) without needing xdotool to land on an inventory cell.
// Routes through ui_commit_inv_click so the SCUMM-side effect is identical to
// a real click (replay_play.py's '#'=$23 hook drives this).
#pragma code-name(push, "HICODE")   // see the HICODE note above
void __fastcall__ ui_debug_inv_click(u8 slot)
{
    ui_commit_inv_click(slot);
}

// Debug agent hook — fire SC_004(area=1, code=verb, mode=2) which is the
// verb-button-click path. Mirrors ui_set_verb's SCUMM-side write but
// without touching current_verb (so the C-side display lags one frame —
// fine for monitor-driven testing).
void __fastcall__ ui_debug_verb_click(u8 verb)
{
    *(volatile u8*)(0xCC20 + 181*2)     = verb;  // Var[181]
    *(volatile u8*)(0xCC20 + 181*2 + 1) = 0;
    ui_send_scumm_input(1, verb, 1);
}
#pragma code-name(pop)

// Var[110] is SCUMM's "explicit verb / committed-sentence" flag.
// Room scripts (and SC_004 itself) read it as boolean: 0 = collecting,
// non-zero = an explicit verb has been committed and we're awaiting/have
// the second object.

// UI state - explicitly initialized to move to DATA segment (avoid BSS at $BD00+)
u8 current_verb = VERB_WALKTO;
u8 inventory[MAX_INVENTORY];  // BSS (zeroed by crt0, then inv_clear)
u8 inv_count = 1;  // Will be set properly in init

// Verb labels: the text SC_022 gives each verb (VerbOps Name), kept in
// verb_labels[] by the core (game/verb_labels.s).
// This personality draws grid slot s as verb s + 1, so it needs labels for
// verbs 1..12 — what game.json verb_slots.labels names for MI1.
#if GAME_VERB_LABEL_FIRST != 1 || GAME_VERB_LABEL_COUNT < 12
#error "MI1 personality: game.json verb_slots.labels must be [1, 12]"
#endif


// (verb_grid / verb_cols removed: ui_draw_verbs reads positions from
// verb_table[], and a click finds its verb with verb_at — the On verb whose
// drawn label covers the cell.)

// Draw verb grid by walking verb_table[] (SC_001-native boot Phase 3).
// SC_022 populates the table at boot via OP_VERB_OPS; each slot encodes
// (flags, x_pixel, y_pixel, color) at $1460-$1538, and its label arrives in
// verb_labels[], written by Bank 17 from the label text inline in the
// script, so a script that renames a verb (room 42's game-over gag) is drawn as the
// script wrote it.
//
// Color fallback (Phase 7): SC_022's per-verb Color sub-op only fires
// inside a `Var[100] = 1..13; verb_ops Var[100] Color 2 ...` loop, which
// in some boot paths only partially completes (root cause TBD — likely a
// vm_eval_pop underflow, see $1D00-$1D0F diagnostic region in vm_fetch.s).
// To keep verbs visible regardless, render slots with color==0 using
// the dim color (which IS reliably set by SC_022) as a sensible default.
// SPACE: HICODE, by the same eligibility argument as the
// ui_debug_* hooks above.  ui_draw_verbs is reached only from ui_draw /
// ui_set_verb / ui_restore_cmd_area in this file and from the main loop
// -- never from ROM-side (bank 17/18) code and never from an IRQ/NMI handler
// -- and it is cold: it repaints on a verb-table or selection change, not per
// frame.  Its one outward call, ui_put_string, goes to Bank 18 through the
// $0200 trampoline, which restores $01 before its RTS; that is the same
// arrangement pause_menu.c has used since 2026-08-04.
//
// It was evicted to make room for svc_getactor's getActorFacing arm, which
// MAIN could not fit -- MAIN CODE ended 4 bytes below INIT+ONCE.
#pragma code-name(push, "HICODE")
// verb_color(slot, verb): a verb's draw colour (step 4) — hand-asm in
// ui_sentence.s (HITAIL space).  Prototype in ui.h.

void ui_draw_verbs(void)
{
    u8 slot;
#if GAME_UI_STRIP_VERBS
    // A cutscene keeps the grid: SC_018 hides it (saveVerbs) only for
    // cutscene(1)/(3); otherwise it stays drawn, inert, as in the original.
    if (dlg_mode || room_fullscreen || !ui_cmd_visible) return;
#else
    if (vm_cutscene_active || dlg_mode || room_fullscreen ||
        !ui_cmd_visible) return;
#endif
    // Iterate slots 0..11 (main verbs 1..12).
    for (slot = 0; slot < 12; slot++) {
        u8 color;
        if (!(*(volatile u8*)(VERB_TABLE_FLAGS + slot) & VERB_FLAG_ON))
            continue;
#if GAME_VERB_SAVE_RESTORE
        if (*(volatile u8*)(VERB_TABLE_HICOLOR + slot) & 0xF0)
            continue;               // saved (saveVerbs): hidden
#endif
        color = verb_color(slot, slot + 1);
        ui_put_string(
            (*(volatile u8*)(VERB_TABLE_Y + slot)) >> 3,
            (*(volatile u8*)(VERB_TABLE_X + slot)) >> 3,
            verb_labels[slot],
            color);
    }
}

#pragma code-name(pop)

// Inventory window: drawn from the inventory verbs SC_009 lays out
// (ui_sentence.s).  MI1's verbs 101..106 are the six rows,
// each labelled Text(getName(Var[134+i])) — VERB_FLAG_NAMEVAR, the object in
// Var[TEXT] named at draw time — and shown when On; 107/108 are the scroll
// arrows.  The script owns the content and the scroll (Var[118]); SCUMM64 keeps
// only the geometry: one column at cell 25, rows 19..24, the arrows in cells
// 22-23 between the verbs and the items, as in the original (whose 2x3 grid
// does not fit 40 cells).
#define INV_VERB_SLOT   GAME_VERB_SLOT(101)
// game.json verb_slots must give 101..108 slots, 101..106 contiguous (MI1's
// range 100..108); cc65's #if cannot evaluate GAME_VERB_SLOT's ?: chain.
#if VISIBLE_INV != 6
#error "MI1 personality: the inventory window is six rows (verbs 101..106)"
#endif

// ui_draw_inventory: hand-asm in ui_sentence.s (MAIN space: the C was 457 B).
// The scroll arrows are the original's glyph pieces (UI font codes $11-$1A),
// kept as byte strings there.

// ui_verbs_changed (the verb table changed): hand-asm in ui_sentence.s.

// Sentence line: verb 100, whose Name SC_012 sets to the template
// getVerb(Var[107]) getName(Var[108]) getVerb(Var[110]) getName(Var[109])
// as SC_023's hover or a click changes them.  ui_sentence.s expands it.
extern void ui_update_sentence(void);  // pers/mi1/ui_sentence.s (hand-asm)

// (The sentence line is verb 100's template label, expanded by
// ui_sentence.s; the " with" / " to" literals it used are gone: the
// prepositions are verbs 129..132, named by SC_022.)


// HICODE: boot only, called from game.c boot_init() and from
// nowhere else (never ROM-side, never an IRQ).
#pragma code-name(push, "HICODE")
void ui_init(void)
{
    u8 row, i;

    // Initialize bitmap text system
    bmptext_init();

    // Clear UI area (rows 18-24)
    for (row = UI_SENTENCE_ROW; row < 25; row++) {
        ui_pad_line(row, 0, UI_BG_COLOR);
    }

    // Initialize all UI state (variables moved to DATA, need explicit init)
    for (i = 0; i < MAX_INVENTORY; i++) {
        inventory[i] = 0;
    }
    inv_count = 0;
    current_verb = VERB_WALKTO;
    POKE(VAR110_ADDR, 0);
    POKE(VAR110_ADDR + 1, 0);
}
#pragma code-name(pop)

// Full UI draw - always draws normal verbs/inventory
// Dialogue mode uses ui_draw_dialogue_options() directly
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

// Set current verb. Fires SC_004 (area=1 / code=verb / mode=2) which
// clears the in-progress sentence (Var[107..110]) and updates Var[181].
// Phase 5: SC_004 runs synchronously inside ui_send_scumm_input, so by
// the time ui_update_sentence below reads the globals they hold the
// post-click state. The C-side Var[107..110] pre-clears the
// pre-Phase-5 code did to mask the async-render-stale window are gone.
// C-side current_verb is kept in sync optimistically.
void ui_set_verb(u8 verb)
{
    current_verb = verb;
    // Mirror SCUMM's runInputScript engine behavior: write Var[181] (the
    // "remembered verb") to the verb being clicked. Without this, SC_004's
    // top-of-script `if (Var[181]) Var[107] = Var[181]` clobbers Var[107]
    // back to a stale value on the very next click in execute mode. This
    // is engine-level state, not a re-implementation of SC_004's
    // dispatch logic in C.
    POKE(0xCC20 + 181*2,     verb);
    POKE(0xCC20 + 181*2 + 1, 0);
    ui_send_scumm_input(1, verb, 1);
    ui_draw_verbs();
    ui_update_sentence();
}

// Reset to default verb (Walk to) - call after completing an action
void ui_reset_verb(void)
{
    // Skip redraw if already in default state (prevents UI flash)
    if (current_verb == VERB_WALKTO && PEEK(VAR110_ADDR) == 0) {
        return;
    }

    current_verb = VERB_WALKTO;
    POKE(VAR110_ADDR, 0);
    POKE(VAR110_ADDR + 1, 0);
    ui_draw_verbs();
    ui_draw_inventory();
    ui_update_sentence();
}

// Check if click is in verb grid area and handle it
// sprite_x: 24-343, sprite_y: 50-249 (sprite coordinates)
// ui_handle_click() converted to hand-asm — see game/ui_handle_click.s (MAIN
// space reclaim: a 9-local coordinate-math function that cc65
// spilled heavily to the soft stack). Same verb-grid / inventory / scroll-arrow
// dispatch; finds the verb with verb_at (game/verb_labels.s) and reads the
// inventory verbs' On flags, tail-calls
// ui_set_verb / ui_commit_inv_click / ui_send_scumm_input (arrows). Prototype in ui.h.


// Add item to inventory
void inv_add(u8 item_id)
{
    if (inv_count < MAX_INVENTORY) {
        inventory[inv_count++] = item_id;
    }
}

// Rebuild the inventory cache from obj_state (owner == OWNER_PLAYER), in
// object-id order — the same scan the boot builder uses, minus the boot-only
// test cheat.  Called after a savegame load, whose $60/$40 poke replaces
// obj_state wholesale without touching this derived cache; without a rebuild
// the inventory panel keeps showing the pre-load (boot-default) contents (the
// cart-2 continue-from-save symptom).  Does NOT draw: the inventory script
// the caller then runs (VM_INV_DIRTY) lays the window out from this list
// (findInventory) and its verb changes trigger the repaint.
void inv_rebuild(void)
{
    u8 i;
    inv_count = 0;
    // From COMPACT_ID_BASE, not 1: obj_state[1..19] is overlaid by
    // MUG_DYN_CLASS / EXT_VAL (romcall.h), whose bytes read as owner==1 —
    // the phantom "monkey" rows at the head of the panel.
    for (i = COMPACT_ID_BASE; i < MAX_OBJECTS; i++) {
        if (obj_is_in_inventory(i)) {
            if (inv_count < MAX_INVENTORY) {
                inventory[inv_count++] = i;
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Scene click (personality contract, plan_loom_ega_v3.md M3.8): the click
// landed in the game view and no cutscene owns it.  MI1's router resolves an
// actor or object under the cursor and commits it to the input script at
// once, as SCUMM's checkExecVerbs does: SC_004 queues the sentence and the
// sentence script SC_002 walks the ego there itself (walkActorToObject,
// class 8 / class 10 handling, its `getDist <= 16` reach gate) before it runs
// the verb.  A click on empty space walks there.  The engine core only
// calls ui_scene_click().
//
// Until 2026-10-15 the router walked the ego to the object in C and committed
// the sentence on arrival.  That pre-walk
// is gone, along with the class-8 skip and the (0,0) walk-point fallback that
// imitated SC_002 here.
// ---------------------------------------------------------------------------

// Threshold-aware walk adjustment for PANCAMERA rooms: when the walk target
// lands exactly on the camera scroll edge (scroll_x) and the ego is already
// on that side, nudge 1 pixel past so the ego crosses the camera pan
// threshold.  From the other side no nudge is needed — the walk naturally
// crosses.  Was an inlined WALK_EDGE_NUDGE macro pasted at three sites
// inside handle_input.
//
// EMPTY-SPACE CLICKS ONLY.  It used to run on the object-click
// path too, where it is actively wrong: when a click resolves to an object,
// that object's verb script owns where the ego ends up, and MI1 has verb
// scripts that BRANCH ON getActorX to decide — so moving the approach point
// by a pixel silently flips the branch.  The Scumm Bar curtain (obj 334) is
// the case: its walk point IS the camera boundary (160), its handler picks
// "step left of the curtain" vs "step right of it" from `getActorX < 160`,
// and the nudge landed the ego on 159 so the handler always read "already on
// the left" and walked it back RIGHT — the bar scrolled left and then
// straight back right.  The nudge was added (2026-04-08) to make
// that same curtain click pan the camera, at a time when the handler was
// mis-converted and never panned it; the handler now does the crossing
// itself, which is how SCUMM does it.  Room 085's bridge (obj 869) has the
// same getActorX branch.
//
// On the empty-space path it stays: nothing but the room's camera-director
// script observes the result, and it is what makes "click the leftmost
// column of the view" cross into the previous screen at all.
// SPACE: HICODE (the $E000 image), not MAIN.  Eligible per the c64_4000.cfg
// rules: (1) its only caller is ui_scene_click below (reached only from
// the main loop), so it never runs from ROM-side code or an IRQ/NMI handler, and (2) it
// is cold — once per click.  Evicted to pay the last byte for the
// click router's "object has no authored walk point -> walk to the click
// point" fallback below.
#pragma code-name(push, "HICODE")
static int walk_edge_nudge(int wx)
{
    if (scroll_enabled && !vm_camera_follow
        && wx == (int)scroll_x && wx > 0
        && actor_x >= (int)scroll_x) {
        wx = wx - 1;
    }
    return wx;
}
#pragma code-name(pop)

void ui_scene_click(void)
{
    int click_gx = sprite_to_game_x(cursor_x);
    int click_gy = sprite_to_game_y(cursor_y);
    u16 clicked_id = 0;

    // VAR_VIRT_MOUSE_X/Y are written per-tick at the top of
    // handle_input (Phase 5).  Scripts that read them via SCUMM's
    // gid=20/gid=21 are converter-remapped to VAR_VIRT_MOUSE_X/Y_SLOT.

    // Check actors first (priority over room objects, per SCUMM).  An actor
    // click commits the actor's OBJECT id (from the bundle mapping, set on
    // PUTACTINROOM); SC_002 walks to it through the walk-to-object path,
    // which resolves an NPC's live position (resolve_getdist_pos).
    {
        u8 actor_code = actor_get_at(click_gx, click_gy);
        if (actor_code) {
            u8 aid = (u8)(actor_code - 100);
            clicked_id = (aid == npc_slot0_actor) ? npc_slot0_obj_id
                                                  : npc_slot1_obj_id;
        }
    }
    if (!clicked_id) {
        const RoomObject* clicked = obj_get_at(click_gx, click_gy);
        if (clicked) clicked_id = clicked->obj_id;
    }

    if (clicked_id) {
        // Commit now; SC_004 decides whether the sentence is complete and
        // queues it, and SC_002 walks the ego there before the verb runs.
        // No C walk, no edge nudge: the object's verb script owns the final
        // position and may branch on getActorX (the Scumm Bar curtain, obj
        // 334), and class 8 / class 10 objects are SC_002's to handle.
        ui_commit_scene_click(clicked_id);
        // The verb has been used, unless SC_004 left the sentence waiting
        // for its second object ("Use X with" / "Give X to": Var[110] set,
        // Var[109] still empty).  The engine resets Var[107]/[110]/[181]
        // itself when the sentence script starts (vm_tick_phase1.s); this
        // is the C-side verb highlight and sentence line.
        if (!PEEK(VAR110_ADDR) || (PEEK(GS_SENT_OBJ2_ADDR) | PEEK(GS_SENT_OBJ2_ADDR + 1))) ui_reset_verb();
    } else {
        // Clicked on empty space
        if (current_verb != VERB_WALKTO) {
            ui_reset_verb();
        }

        // Snap click to walkable area and walk there -- but ONLY under the
        // stock input script (Var[32] = 0/4).  This walk stands in for
        // SC_004's walk-to branch (walkActorTo(ego, VIRT_MOUSE), dropped
        // below); a room that installs its own handler walks the ego itself
        // when the original does, and when it does not, nothing walks.  The
        // galley (SC_105 -> LS_201, Guybrush passed out in CO_110) and the
        // beach (room 020 EN -> LS_201, CO_072 in the sand) are "click
        // anywhere to get up" handlers with no walk: with the walk here
        // unconditional, the ego got up and then stood on the click point
        // (the sprite is hidden by the planted figure while it walks, so it
        // looked like a teleport).  (v|4)==4 is true only for v==0 and v==4.
        if ((PEEK(0xCC60) | 4) == 4) {
            walk_actor_id = 0;      // ego click target — kBoxPlayerOnly
            rom_walk_snap(&click_gx, &click_gy);
            click_gx = walk_edge_nudge(click_gx);
            ego_walk_kick_npcs();
            rom_walk_start(0, click_gx, click_gy, &actor_x, &actor_y);
            walking = walk_active;
        }

        // SCUMM's checkExecVerbs runs the input script for EVERY scene
        // click, `over` == 0 included, and so does this.  Two things need it:
        //
        // - A room that installs its own click handler (VAR_VERB_SCRIPT,
        //   Var[32], not 0/4 = the stock SC_004) must see empty-space
        //   clicks.  The island map is meant to work that way: room 002's
        //   LS_203 ignores what you clicked and asks actorFromPos itself,
        //   and clicking the monkey is the only way into room 021.  Its
        //   own walk, if any, replaces the one started above.
        // - The stock SC_004's walk-to branch is what CANCELS a sentence
        //   in progress: doSentence(STOP) stops SC_002 while it walks the
        //   ego to the previous object.  Without it the walk above would
        //   retarget the ego under a still-waiting SC_002, whose reach gate
        //   would then answer "I can't reach it".  The branch also does
        //   walkActorTo(ego, VIRT_MOUSE); the router's walk (snapped, edge
        //   nudged) is the one SCUMM64 keeps for empty space, so that queued
        //   walk is dropped.  SC_004 with obj1 = 0 never queues a sentence.
        // (v|4)==4 is true only for v==0 and v==4.
        ui_commit_scene_click(0);
        if ((PEEK(0xCC60) | 4) == 4 && vm_pending_walk == 1) vm_pending_walk = 0;
    }
}
