// SCUMM64 Conversation/Dialogue ROM Module (Bank 18 ROML, shared with bmptext
// and roomload).
//
// Relocates the conversation-tree subsystem out
// of the (full) MAIN image into Bank 18:
//   - Phase 1: fetch_dialogue_message global-script path
//   - Phase 2: ui_draw_dialogue_options + helpers
//   - Phase 3: get_room_message chain (optional, bank budget permitting)
//
// cc65 ROM execution constraints (CRITICAL!) — same as gfx/bmptext_rom.c and
// game/roomload_rom.c:
//   - NO MULTIPLICATION (generates runtime calls that fail in ROM)
//   - NO COMPLEX EXPRESSIONS
//   - cc65 software stack lives at $1A00-$1AFF — RAM in all cart modes, so
//     simple C locals are safe.
//   - This code runs FROM cart ROM, so it must not enable a different cart
//     bank without restoring Bank 18 before returning. ROM reads go through
//     fixed low-RAM trampolines ($0380 refill, $02AB restore), never direct.
//
// ABI: parameters arrive at $CF00 (ROM_PARAM_*) and results at $CF08, same as
// the roomload/bmptext impls. The shared dispatcher at $8000 reads $CF07
// (function ID) and fans out; IDs >= CONV_FIRST ($50) reach this module.

#include "mi64_types.h"
#include "compat.h"
#include "romcall.h"

// ROM param block — must match romcall_asm.s + romcall.h layout
#define ROM_PARAM_A (*(volatile u8*)0xCF04)   // PARAM_A
#define ROM_PARAM_B (*(volatile u8*)0xCF05)   // PARAM_B
#define ROM_PARAM_C (*(volatile u8*)0xCF06)   // PARAM_C
#define ROM_PARAM_E (*(volatile u8*)0xCF0A)   // PARAM_E
#define ROM_RESULT  (*(volatile u8*)0xCF08)

// ============================================================================
// ui_draw_arrow — draw a scroll-arrow glyph directly to the bitmap.
// In Bank 18 to save MAIN space. Pure RAM writer — no ROM reads,
// no callbacks — so it is bank-relocation-safe as-is.
//
// Args via param block: PARAM_A=row, PARAM_B=col, PARAM_C=direction
// (0=up, 1=down), PARAM_E=color.
//
// Offset math uses repeated addition (NOT multiplication — cc65 mult emits a
// runtime call that is unsafe in this ROM bank; see the file header and
// rom_get_object_name's "use addition instead" idiom).
// ============================================================================
void conv_draw_arrow_impl(void)
{
    u8 row   = ROM_PARAM_A;
    u8 col   = ROM_PARAM_B;
    u8 dir   = ROM_PARAM_C;
    u8 color = ROM_PARAM_E;
    u16 attr_off;
    u16 bmp_off;
    u8 *dst;
    u8 k;

    // attr_off = row*40 + col  (repeated add; row <= 24, cold path)
    attr_off = col;
    for (k = 0; k < row; k++) attr_off += 40;

    // bmp_off = attr_off * 8  (three self-adds, no shift helper)
    bmp_off = attr_off;
    bmp_off += bmp_off;
    bmp_off += bmp_off;
    bmp_off += bmp_off;

    dst = (u8*)(BITMAP_ADDR + bmp_off);
    if (dir == 0) {
        // Up arrow (triangle pointing up)
        dst[0] = 0x00; dst[1] = 0x00;
        dst[2] = 0x3C; dst[3] = 0x3C;
        dst[4] = 0xFF; dst[5] = 0xFF;
        dst[6] = 0x00; dst[7] = 0x00;
    } else {
        // Down arrow (triangle pointing down)
        dst[0] = 0x00; dst[1] = 0x00;
        dst[2] = 0xFF; dst[3] = 0xFF;
        dst[4] = 0x3C; dst[5] = 0x3C;
        dst[6] = 0x00; dst[7] = 0x00;
    }
    // Screen RAM upper nibble = fg color; color RAM = color.
    *(u8*)(SCREEN_RAM + attr_off) = (color << 4);
    *(u8*)(COLOR_RAM + attr_off) = color;
}

// ============================================================================
// conv_recolor_option_impl — recolor one dialogue option in place (hover).
// In Bank 18 to save MAIN space.  Pure RAM reader/writer:
//   reads dlg_row_to_option[] ($0C18, fixed low RAM, visible cart-on)
//   writes COLOR_RAM ($D800).
// No MAIN calls, no MAIN RODATA — bank-relocation-safe as-is.
//
// Args via param block: PARAM_A = option_idx, PARAM_E = color.
// For each of the 6 dialogue rows whose dlg_row_to_option[r] == option_idx,
// write `color` to Color RAM cols 0-38 of row (UI_VERB_ROW + r).
// attr_off = (UI_VERB_ROW + r) * 40 is maintained by repeated addition (cc65
// multiply emits a runtime call that is unsafe in this ROM bank — see
// conv_draw_arrow_impl and the file header).
// ============================================================================
#define DLG_ROW_TO_OPTION ((volatile u8*)0x0C18)   // $0C18-$0C1D, mirrors dialogue.h DLG_ROW_BASE
#define DLG_ROW_LEN       ((volatile u8*)0x19A6)   // $19A6-$19AB, mirrors dialogue.h DLG_ROW_LEN_BASE
#define UI_RECOLOR_VERB_ROW 19                      // mirrors ui.h UI_VERB_ROW

void conv_recolor_option_impl(void)
{
    u8 option_idx = ROM_PARAM_A;
    u8 color      = ROM_PARAM_E;
    u8 r;
    u16 attr_off;

    // attr_off = UI_RECOLOR_VERB_ROW * 40 (= 760) via repeated add.
    attr_off = 0;
    for (r = 0; r < UI_RECOLOR_VERB_ROW; r++) attr_off += 40;

    for (r = 0; r < 6; r++) {
        if (DLG_ROW_TO_OPTION[r] == option_idx) {
            u8 *col_ptr = (u8*)(COLOR_RAM + attr_off);
            u8 c;
            // Only as far as the text was actually drawn: past it the cells
            // belong to the room image in a fullscreen room, and recolouring
            // them tints the artwork with no way back (de-highlight would
            // write the option colour, not the image's own).  See
            // dialogue.h dlg_row_len.
            u8 n = DLG_ROW_LEN[r];
#if GAME_UI_FONT
            col_ptr += 2;           // options start right of the arrows
            if (n > 38) n = 38;     //  (ui.h DLG_TEXT_COL)
#else
            if (n > 39) n = 39;
#endif
            for (c = 0; c < n; c++) col_ptr[c] = color;
        }
        attr_off += 40;
    }
}

// ============================================================================
// conv_fetch_global_impl — fetch_dialogue_message's global-script path.
// Hand-asm since 2026-10-30: game/conv_fetch_global.s (the 1.5 KB
// optimize(off) C body it replaces is in git history; the .s header carries
// the spec).  Reached via CONV_FUNC_FETCH_GLOBAL.
// ============================================================================
