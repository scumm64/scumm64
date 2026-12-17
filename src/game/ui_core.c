// SCUMM64 UI core — engine-generic UI services (the core half of the seam).
// The game-personality half (verbs / sentence / inventory for MI1) lives in
// game/pers/<id>/ui_pers.c, selected at link time — see ui_personality.h.
// This file must stay free of game facts.

#include "ui.h"
#include "ui_personality.h"
#include "bmptext.h"
#include "dialogue.h"
#include "compat.h"
#include "../rom/romcall.h"  // For vm_cutscene_active
#include "game_limits.h"     // GAME_INPUT_SCRIPT_FALLBACK
// game/verb_dispatch.s: $01,$02,..,$80 (x2) — a lookup instead of 1u << n,
// which pulled in the cc65 runtime shift helper (shl.o, 51 B).
extern const u8 vd_bit_masks[16];


extern void __fastcall__ rom_vm_start_global_script_nested(u8 script_num);
extern void __fastcall__ rom_vm_start_local_script_nested(u8 script_num);

// ui_send_scumm_input(area, code, mode) — stage Globals 20..22 then start
// SC_004 (the SCUMM input handler) and SYNCHRONOUSLY run it to its first
// yield/stop.
//
// It used to queue SC_004 for the next vm_tick, leaving
// a one-frame gap during which Var[107..109] held stale values from the
// previous click. ui_set_verb worked around the gap by mirroring SC_004's
// Var[107..110]=clear block in C; that mirror is gone.
//
// The converter's global-script prologue copies G20..G24 → Local[0..4];
// SC_004 reads Local[0]=area, Local[1]=code, Local[2]=mode. Areas in
// MI1's SC_004:
//   1: command area (verb buttons + inventory slots) — code=verb_id (1..12)
//      or 101..106 (inv slot) or 107/108 (page up/down)
//   2: scene object — code unused, SC_004 reads Var[108]/Var[109] directly
//   4: keyboard — code = PETSCII (we don't use)
// Mode: 2 = execute (commits), 0 = passive (verb-button hover, etc.)
void ui_send_scumm_input(u8 area, u16 code, u8 mode)
{
    u8 vs_lo;
    POKE(0xCC20 + 20*2,     area);   // Global[20] lo
    POKE(0xCC20 + 20*2 + 1, 0);
    POKE(0xCC20 + 21*2,     (u8)code);          // Global[21] lo
    POKE(0xCC20 + 21*2 + 1, (u8)(code >> 8));   // Global[21] hi
    POKE(0xCC20 + 22*2,     mode);   // Global[22] lo
    POKE(0xCC20 + 22*2 + 1, 0);
    // SCUMM-faithful verb dispatch via VAR_VERB_SCRIPT (Var[32] =
    // Global[32] @ $CC60). SCUMM script_num convention: 0/4 = default
    // (SC_004), 1-199 = global SC_X (e.g. SC_063 for SC_120's world-map
    // override), 200+ = room-local LS_X (e.g. r51 LS_207 sets Var[32]=200
    // so every click runs LS_200 — the helmet-give detector — which
    // chains to SC_004 for sentence-building via OP_CHAIN_GLOBAL).
    // On LS miss (not in current bundle, or slot pool full), fall through
    // to the game's fallback input script.  That fallback is game data
    // (game.json "input_script_fallback", plan_loom_ega_v3.md M3.9): MI1 = 4
    // (its SC_001 sets VAR_VERB_SCRIPT = 4; SCUMM64 also uses it while Var[32]
    // is 0).  0 = none, as ScummVM's runInputScript: no VAR_VERB_SCRIPT, no
    // input script.
    vs_lo = *(volatile u8*)0xCC60;
    if (vs_lo >= 200) {
        rom_vm_start_local_script_nested(vs_lo);
        if (*(volatile u8*)0xCF04 != 0xFF) return;
        vs_lo = GAME_INPUT_SCRIPT_FALLBACK;
    }
#if GAME_INPUT_SCRIPT_FALLBACK
    if (vs_lo == 0) vs_lo = GAME_INPUT_SCRIPT_FALLBACK;
#else
    if (vs_lo == 0) return;
#endif
    rom_vm_start_global_script_nested(vs_lo);
}

// Debug agent: generic input injection, PETSCII '^' ($5E) in the keyboard
// buffer (handle_input).  Args: $0278 area, $0279/$027A code lo/hi, $027B
// mode -- exactly ui_send_scumm_input's, so tools/emulator/replay_play.py can replay
// any input of any personality without knowing what it means (Loom's
// distaff notes, keys, scene clicks).  No range
// guard: the game's input script validates codes, as in the original.
// HICODE: reached only from handle_input (main loop), never ROM-side/IRQ.
#pragma code-name(push, "HICODE")
void ui_debug_input(void)
{
    POKE(0xC6, 0);
    POKE(0x0277, 0);
    ui_send_scumm_input(PEEK(0x0278), PEEK(0x0279) | (PEEK(0x027A) << 8),
                        PEEK(0x027B));
}
#pragma code-name(pop)

#if GAME_DIALOGUE_MENU   /* choice/page commits (game.json dialect dialogue_menu) */
// Dialogue-choice commit. dlg_index is the selected option (0..dlg_count-1).
// Reads the option's verb_id/msg_id out of the dialogue tables, stores the
// ego msg for OP_DLG_PRINT_EGO (SC_014 reads it), tears down dialogue mode,
// and writes verb_id to Var[205] (VM_DLG_SLOT). The converted LS caller's
// click-wait loop picks Var[205] up next tick and starts SC_014.
//
// Exists as its own labeled function (not inline in handle_input) so it is a
// stable break/replay target — mirrors ui_commit_scene_click / ui_set_verb.
// tools/emulator/replay_record.py breaks here and snapshots A (= dlg_index) plus the
// dlg tables to record the choice.
void __fastcall__ ui_commit_dialogue_choice(u8 dlg_index)
{
    u8 verb_id = dlg_choice_ids[dlg_index];
    u8 msg_id  = dlg_msg_ids[dlg_index];

    // Carry the selected choice's msg-id high bit into the ego echo fetch:
    // OP_DLG_PRINT_EGO routes msg_id through $1DAB → fetch_dialogue_message,
    // which reads MSGID_HI_FETCH (SC_056's one >255 choice; 0 otherwise).
    *(volatile u8*)MSGID_HI_FETCH =
        (dlg_index < 8 && (*(volatile u8*)DLG_MSGID_HI_BITS & vd_bit_masks[dlg_index])) ? 1 : 0;

    // Store ego message for OP_DLG_PRINT_EGO (SC_014 reads this).
    // MSG_ID_DYNAMIC sentinel: renderer reads DLG_DYN_TEXT[dlg_index].
    POKE(VM_DLG_EGO_MSG_ID, msg_id);

    // Clear the options display but KEEP dlg_mode=1: the conversation is
    // still in progress (ego echo + NPC response run next). dlg_mode drops
    // only at OP_DIALOGUE_END or when the owning slot dies (dlg_cmd.s
    // fallback) — matching the original engine, where the verb UI stays
    // hidden for the whole conversation, not just while choices are up.
    dlg_count = 0;
    // Fullscreen rooms have no UI strip to blank — dlg_clear_area() hands the
    // artwork back instead.  See dialogue.h dlg_bg_saved.
    dlg_clear_area();

    // Write verb_id to Var[205] (VM_DLG_SLOT). Not calling vm_freeze_non_global:
    // frozen slots still hold STATE!=0, so vm_find_and_init_slot
    // can't allocate for SC_014.
    POKE(VM_DLG_SLOT_LO, verb_id);
    POKE(VM_DLG_SLOT_HI, 0);
}

// Page-nav commit (multi-page dialogue scroll). Mirrors the verb-posting half of
// ui_commit_dialogue_choice but KEEPS dialogue mode alive: the owning script
// reacts to this verb id by advancing its page index and repopulating the
// option list (e.g. insult fight SC_77 sees Var[193]==page-verb → re-runs SC_72
// with the next window). We clear the current page so the repopulated options
// land in a fresh list (the OP_DIALOGUE_ADD handler caps at MAX_DIALOGUE_CHOICES,
// so an un-cleared list would drop the new page). No ego msg is stored — SC_014
// routes page verbs (<121) straight to Var[193] without speaking.
void __fastcall__ ui_commit_dialogue_page(u8 verb_id)
{
    dlg_count = 0;
    // KEEP dlg_scroll across the rebuild.  These arrows do not page: MI1's
    // insult scroll slides the script's window by ONE entry (SC_077's
    // Var[237] -+= 1 feeding SC_072's 6-wide window), and dlg_scroll indexes
    // into that window — so holding it steady makes the flip a clean one-entry
    // slide.  Zeroing it moved the view BACKWARD by however far the player had
    // scrolled within the page.  The flag survives the DIALOGUE_BEGIN the
    // script issues on rebuild, which is what would otherwise reset it.
    dlg_keep_scroll = 1;
    // dlg_mode stays 1 — dialogue continues across the page flip.
    //
    // Deliberately NO ui_clear_area() here.  The script's rebuild takes ~8-10
    // frames (one per OP_DIALOGUE_ADD_DYN — the CMD channel is 1-deep), so
    // blanking now left the player staring at an empty menu for over a second
    // on every arrow click.  The outgoing list differs from the incoming one
    // by a SINGLE entry, so leaving it on screen reads as "nothing happened
    // yet" rather than "the menu vanished".  dlg_count = 0 above already
    // swallows input for the whole rebuild (handle_input's dialogue branch
    // returns early), and the deferred repaint clears the area itself when the
    // new list is complete.
    POKE(VM_DLG_SLOT_LO, verb_id);
    POKE(VM_DLG_SLOT_HI, 0);
}

#endif   /* GAME_DIALOGUE_MENU */

// Message display state
static const char* current_message = (const char*)0;
static u8 message_timer;

// Wall-clock pacing — see game/frame_clock.s.
extern u8 __fastcall__ frame_dec(u8 timer);

// Put a string at bitmap position with color (uses bmptext for rendering)
u8 ui_put_string(u8 row, u8 col, const char *str, u8 color)
{
    return bmptext_string(col, row, str, color);   // cells written
}

// ui_clear_line removed — use ui_pad_line(row, 0, UI_BG_COLOR) instead

// String length (sentence line, option wrapping): hand-asm in
// game/ui_pad_line.s since 2026-10-30 (the C loop was 56 B of MAIN).
u8 __fastcall__ ui_str_len(const char* s);

// Pad rest of line with spaces (bitmap mode - clears cells to end of row)
// ui_pad_line moved to game/ui_pad_line.s (hand-written 6502). See the forward
// declaration above and the file header there.

// Show a message overlaid on the bitmap
void ui_show_message(const char* msg)
{
    current_message = msg;
    message_timer = 100;  // 2.0 s in PAL frames (wall clock) — see frame_clock.s

    // Draw message on bitmap at row 1 (near top of game area)
    if (msg) {
        bmptext_message(msg, 1);
    }
}

// Call this each frame to handle message timeout
void ui_tick(void)
{
    // bmptext handles its own timeout, but we track for state
    bmptext_tick();

    if (message_timer > 0) {
        message_timer = frame_dec(message_timer);
        if (message_timer == 0) {
            current_message = (const char*)0;
        }
    }
}

// Check if a message is currently displaying (for VM WAITMSG opcode)
// Uses bmptext's internal state since actor messages bypass ui_show_message()
u8 ui_is_message_active(void)
{
    return bmptext_is_active();
}

// SPACE: the dialogue-option render cluster lives in HICODE (the $E000 image),
// not MAIN.  Eligible per the rules in c64_4000.cfg: (1) it is only ever
// reached from the main loop and handle_input — never from bank 17/18 ROM
// code or an IRQ handler — and (2) it is cold, running once per menu build and
// once per scroll click.  It already depended on the $01=$35 MAIN steady state
// anyway: DLG_DYN_TEXT (at $FE00 since 2026-09-12, was $F000) reads as
// KERNAL ROM with $01=$37.  The ROM
// calls it makes (fetch_dialogue_message, rom_conv_draw_arrow, bmptext_string)
// are fine — each goes through the $0200 trampoline, which restores $01 before
// returning here.
#pragma code-name(push, "HICODE")

// dlg_text_to_petscii(s) — shift ASCII capitals ($41-$5A) into the PETSCII
// range the bmptext font indexes by, leaving $61-$7A alone (the font already
// renders those as lowercase).  Idempotent, which this call site needs: the
// menu repaints on every scroll click and the DLG_DYN_TEXT slots persist.
// Hand-ASM in game/dlg_petscii.s — see the rationale there.
void __fastcall__ dlg_text_to_petscii(const char* s);

#if GAME_DIALOGUE_MENU   /* option text/rows */
// Resolve one option's display text.  Shared by the row-measuring pass and the
// draw loop so the DYN/message-table branch exists once.
static const char* dlg_opt_text(u8 i)
{
    u8 mid = dlg_msg_ids[i];
    const char* s;

    // Dynamic-text path: text was loaded by OP_LOADSTR_LIT and copied into
    // DLG_DYN_TEXT[i] when OP_DIALOGUE_ADD_DYN ran (see the CMD=5 handler in
    // dlg_cmd.s).  Skip the message table.  Always ASCII — it came from a
    // bytecode literal, not a message pool — so shift unconditionally.
    if (mid == MSG_ID_DYNAMIC) {
        s = (const char*)(DLG_DYN_TEXT_BASE + i * DLG_DYN_SLOT_WIDTH);
        dlg_text_to_petscii(s);
        return s;
    }
    // Set this choice's msg-id high byte before fetching (SC_056
    // oversized-script dialogue; 0 for every normal <256 choice).
    *(volatile u8*)MSGID_HI_FETCH =
        (i < 8 && (*(volatile u8*)DLG_MSGID_HI_BITS & vd_bit_masks[i])) ? 1 : 0;
    // Fetch message text (room messages or global script inline messages).
    // DLG_SOURCE is pinned to this menu's own source by the caller — see
    // dlg_draw_options in game.c and dialogue.h dlg_src_*.
    // Every path copies into MSG_BUFFER except get_room_message's name-bank
    // fallback, which returns text that is ALREADY PETSCII and signals that by
    // clearing DLG_SOURCE_BANK — shifting that would turn its lowercase
    // (65-90) into capitals.  So gate on the same flag the speech path reads,
    // just without consuming it.
    s = fetch_dialogue_message(mid);
    if (s && *(volatile u8*)DLG_SOURCE_BANK != 0) dlg_text_to_petscii(s);
    return s;
}

// Rows options [start .. dlg_count-1] would occupy if all were drawn.
// Saturates: callers only ever compare against the 6-row budget.
static u8 dlg_rows_from(u8 start)
{
    u8 total = 0;
    u8 k;
    for (k = start; k < dlg_count; k++) {
        const char* s = dlg_opt_text(k);
        if (!s) continue;
        total += (ui_str_len(s) > DLG_WRAP) ? 2 : 1;
        if (total > 6) break;
    }
    return total;
}

#endif   /* GAME_DIALOGUE_MENU */

// SPACE: ui_draw_option below lives in MAIN, not HICODE — HITAIL hit its
// $F1FF ceiling (the VMTRACE ring owns $F200) when the per-row width
// bookkeeping landed.  Called only from ui_draw_dialogue_options, i.e. HICODE
// calling MAIN, which is unremarkable: both run at $01=$35.
#pragma code-name(pop)

#if GAME_DIALOGUE_MENU   /* option renderer */
// Draw a single dialogue option with word-wrap support
// Always uses 2 rows (for consistent layout)
// `len` is passed in rather than measured here: the caller already needs it to
// decide the option's row count, and this renderer runs once per option on
// every repaint, so the second full string scan was pure waste.
// Records the width it draws on each row in dlg_row_len[] (dialogue.h), which
// bounds the hover recolor.  `rl` is hoisted deliberately: `start_row` is a
// stack-resident parameter, and writing `dlg_row_len[start_row - UI_VERB_ROW]`
// directly made cc65 re-derive the index for every store — 114 B of MAIN for
// three assignments.  Resolving the address once costs a fraction of that.
static void ui_draw_option(u8 start_row, const char* text, u8 color, u8 len)
{
    u8 max_width = DLG_WRAP;   // full width minus the scroll arrows' cells
    u8 col = DLG_TEXT_COL;     // right of the arrows (ui.h)
    volatile u8 *rl = dlg_row_len + (start_row - UI_VERB_ROW);

    // Single line case
    if (len <= max_width) {
        rl[0] = ui_put_string(start_row, col, text, color);
        return;
    }

    // Need to wrap - find break point
    {
        u8 break_pos = max_width;
        u8 i;
        char saved;

        // Look backwards for a space to break on
        for (i = max_width; i > 15; i--) {
            if (text[i] == ' ') {
                break_pos = i;
                break;
            }
        }

        // Draw the first line by temporarily NUL-terminating the source
        // string in place at break_pos, then restoring the byte.  This
        // replaces a former 40-byte `char line_buf[40]` stack buffer that
        // was LOAD-BEARING-bad: ui_draw_option sits on the deepest dialogue-
        // render chain, and that frame pushed the 240-byte cc65 software stack
        // ($1A10-$1AFF) down through the canary into the Bank-18 trampoline at
        // $1A00 during the insult swordfight, corrupting its `JSR $8000` into a
        // wild jump (the "graphics explosion" / CPU-JAM).  [The stub has
        // since been relocated to $1D00, outside the stack span (2026-07-10,
        // after the bar LS_205 wedge/JAM hit the same mechanism), but deep
        // dialogue chains still overwrite whatever lies in $19C8-$1AFF —
        // keep this frame lean.]  In-place wrap costs
        // no RAM.  Safe because every text source is writable
        // RAM (MSG_BUFFER $CE20 / DLG_DYN_TEXT $172E) and ui_draw_option is
        // non-reentrant.
        saved = text[break_pos];
        ((char*)text)[break_pos] = '\0';
        rl[0] = ui_put_string(start_row, col, text, color);
        ((char*)text)[break_pos] = saved;

        // Skip space at break point
        if (saved == ' ') break_pos++;

        // Draw second line (indented slightly)
        rl[1] = ui_put_string(start_row + 1, col, text + break_pos, color);
    }
}

#endif   /* GAME_DIALOGUE_MENU */

#pragma code-name(push, "HICODE")

// option_needs_wrap() retired — the caller measures the option once
// and derives both the row count and ui_draw_option's `len` from it.

// Command-UI visibility state (engine policy, no game knowledge).
//
// The engine draws the command UI eagerly (real SCUMM leaves it to game
// scripts), and scene chains (intro cutscene sequences) have sub-second
// gaps where no cutscene/override/dialogue flag is up — an immediate
// redraw there flashes verbs/inventory for a few frames.  Policy: a
// restore is DEFERRED until the scene has stayed inactive for
// UI_RESTORE_DELAY consecutive frames (any re-activation re-arms the
// countdown), and a room change only redraws immediately when the
// command UI was already visible (ui_cmd_visible) — i.e. normal
// gameplay.  Explicitly initialized: DATA, not BSS ($BD00+ shadowed).
u8 ui_cmd_visible = 0;    // 1 = command UI (verbs/inv/sentence) on screen
u8 ui_restore_delay = 0;  // frames until deferred ui_draw (0 = none due)

// Clear UI area (exported for dialogue use)
void ui_clear_area(void)
{
    u8 row;
    ui_cmd_visible = 0;
    for (row = UI_SENTENCE_ROW; row < 25; row++) {
        ui_pad_line(row, 0, UI_BG_COLOR);
    }
}

// ui_recolor_option (dialogue option hover recolor — Color RAM only) relocated
// to game/conv_rom.c (Bank 18) to reclaim MAIN space — call sites use
// rom_conv_recolor_option(). Pure RAM leaf (reads dlg_row_to_option[] $0C18,
// writes COLOR_RAM), so it is bank-relocation-safe.

// ui_draw_arrow (scroll-arrow glyph) relocated to game/conv_rom.c (Bank 18) to
// reclaim MAIN space — call via rom_conv_draw_arrow().

// Draw script-driven dialogue choices (replaces verbs/inventory in dialogue mode)
// Reads from dlg_msg_ids[] and fetches text via rom_get_room_message()

#if GAME_DIALOGUE_MENU   /* menu renderer */
#if GAME_UI_FONT
// Rows of the two arrows: up (rows 0-2) then down (3-5).  Numeric bytes, so
// cc65's charset translation leaves them alone.
static const u8 dlg_arrow_rows[6][3] = {
    {0x11, 0x12, 0}, {0x15, 0x16, 0}, {0x17, 0x18, 0},
    {0x19, 0x1A, 0}, {0x15, 0x16, 0}, {0x13, 0x14, 0},
};
#endif

void ui_draw_dialogue_options(void)
{
    u8 row;
    u8 i;
    u8 rows_used;
    u8 r;
    const char* text;

    if (!dlg_mode || dlg_count == 0) return;

    // Keep the view packed.  dlg_scroll survives an arrow-driven rebuild, but
    // the rebuilt list's options may be SHORTER than the ones the offset was
    // taken from (25 of MI1's 37 insults wrap to 2 rows, the rest take 1), so
    // the same offset can leave blank rows at the bottom while options sit
    // hidden above.  Back off while everything from one option earlier still
    // fits the 6-row budget — that both fills the trailing blank rows and
    // guarantees the loop below draws something (dlg_scroll >= dlg_count would
    // otherwise render an empty menu under a live up-arrow).
    if (dlg_scroll >= dlg_count) dlg_scroll = dlg_count - 1;
    while (dlg_scroll > 0 && dlg_rows_from(dlg_scroll - 1) <= 6) dlg_scroll--;

    // Clear the UI area before drawing options.  In a fullscreen room that
    // area IS the room image, so a flat black fill would taper over the bottom
    // quarter of the artwork.  Park rows 18-24 instead (once, on the first
    // render) and repaint them from that copy before every render: the
    // previous render's glyphs are erased by the room image, and the image
    // stays visible everywhere the text does not reach.  Text still reads
    // against an opaque ground because the glyph renderer writes whole
    // character cells — which is exactly the shape of ScummVM's per-verb-rect
    // restoreVerbBG() when kVerbVirtScreen has height 0 and drawVerb() renders
    // into the main virtscreen.
    if (room_fullscreen) {
        dlg_bg_take();
        ui_cmd_visible = 0;
    } else {
        ui_clear_area();
    }

    // Clear row-to-option mapping and the widths that bound the hover recolor
    for (r = 0; r < 6; r++) { dlg_row_to_option[r] = 0xFF; dlg_row_len[r] = 0; }

    // Draw as many options as fit in rows 19-24 (6 rows)
    row = UI_VERB_ROW;

    for (i = dlg_scroll; i < dlg_count && row <= 24; i++) {
        u8 color;
        u8 len;

        text = dlg_opt_text(i);
        if (!text) continue;

        // Measure once — drives both the row count and the renderer's wrap.
        len = ui_str_len(text);
        rows_used = (len > DLG_WRAP) ? 2 : 1;
        if (row + rows_used > 25) break;

        color = (i == dlg_selected) ? COLOR_OPTION_HILITE : COLOR_OPTION_NORMAL;

        // Fill row-to-option mapping for all rows this option occupies
        for (r = 0; r < rows_used; r++) {
            dlg_row_to_option[row - UI_VERB_ROW + r] = i;
        }

        ui_draw_option(row, text, color, len);
        row += rows_used;
    }

    // Set dlg_has_more flag for scroll-down availability
    dlg_has_more = (i < dlg_count) ? 1 : 0;

    // Draw scroll arrows as bitmap glyphs (impl in Bank 18 — conv_rom.c).
    // Up arrow shows if there's more above in THIS page (dlg_scroll>0) OR the
    // script registered a previous page (dlg_page_up_verb). Likewise down.
#if GAME_UI_FONT
    // The original's arrows: three rows of two glyph pieces each, cells 0-1
    // (UI font codes $11-$1A; SC_017 names verbs 107/108 with them).
    if (dlg_scroll > 0 || dlg_page_up_verb) {
        for (r = 0; r < 3; r++)
            ui_put_string(UI_VERB_ROW + r, 0, (const char*)dlg_arrow_rows[r], COLOR_OPTION_NORMAL);
    }
    if (dlg_has_more || dlg_page_down_verb) {
        for (r = 3; r < 6; r++)
            ui_put_string(UI_VERB_ROW + r, 0, (const char*)dlg_arrow_rows[r], COLOR_OPTION_NORMAL);
    }
#else
    if (dlg_scroll > 0 || dlg_page_up_verb) {
        rom_conv_draw_arrow(UI_VERB_ROW, 39, 0, COLOR_OPTION_NORMAL);
    }
    if (dlg_has_more || dlg_page_down_verb) {
        rom_conv_draw_arrow(24, 39, 1, COLOR_OPTION_NORMAL);
    }
#endif
}

#endif   /* GAME_DIALOGUE_MENU */

// Text-verb labels (verb_labels[], verb_at, verb_label_ptr): game/verb_labels.s.


#pragma code-name(pop)
