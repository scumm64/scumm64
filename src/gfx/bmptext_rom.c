// SCUMM64 Bitmap Text ROM Module
// Font data and text rendering functions that execute from EasyFlash ROM
//
// cc65 ROM execution constraints (CRITICAL!):
// - NO LOCAL VARIABLES
// - NO MULTIPLICATION (generates runtime calls that fail in ROM!)
// - NO COMPLEX EXPRESSIONS
// - Only simple reads/writes and constant operations

#include "mi64_types.h"
#include "romcall.h"

// Assembly helpers
void __fastcall__ get_font_ptr_asm(u8 c);
void setup_string_ptr(void);  // Copies BT_STR ($CF11-$CF12) to ZP string pointer
void setup_bitmap_ptr(void);  // Copies BT_BMP ($CF13-$CF14) to ZP bitmap pointer + $2000 base
u8 read_string_byte(void);  // Reads byte from ZP string pointer
void write_font_to_bitmap(void);  // Writes FONT_TMP to ZP bitmap pointer, OR'd with $AA
void render_var_escape(void);       // Render 0x01 escape: reads var_idx, draws decimal digits
u8 __fastcall__ var_to_digits(u8 var_idx);  // Convert VM global to decimal digits, return count

// Variable substitution working RAM
#define VAR_DIGIT_CNT     (*(volatile u8*)0x09E1)
#define ESCAPE_MARKER     0x01

// ============================================================================
// ROM Parameters - addresses pre-computed by RAM wrapper!
// ============================================================================
#define ROM_PARAM_STR_LO  (*(volatile u8*)0xCF00)
#define ROM_PARAM_STR_HI  (*(volatile u8*)0xCF01)
#define ROM_PARAM_BMP_LO  (*(volatile u8*)0xCF02)  // Bitmap address lo
#define ROM_PARAM_BMP_HI  (*(volatile u8*)0xCF03)  // Bitmap address hi
#define ROM_PARAM_CX      (*(volatile u8*)0xCF04)
#define ROM_PARAM_COLOR   (*(volatile u8*)0xCF06)
#define ROM_PARAM_CHAR    (*(volatile u8*)0xCF0A)
#define ROM_PARAM_SCR_LO  (*(volatile u8*)0xCF0B)  // Screen RAM address lo
#define ROM_PARAM_SCR_HI  (*(volatile u8*)0xCF0E)  // Screen RAM address hi (for cy > 6)
#define ROM_RESULT        (*(volatile u8*)0xCF08)

// Font pointer set by assembly helper
// NOTE: Moved from $CF0C-$CF0D to avoid conflict with MASK_ACTIVE
// NOTE: Moved from $CF9B-$CF9C to avoid conflict with verb_state array at $CF95-$CF9F
// NOTE: Moved from $C00B-$C00C to avoid conflict with mask buffer at $C000-$CBFF
#define FONT_PTR_LO       (*(volatile u8*)0x09CB)
#define FONT_PTR_HI       (*(volatile u8*)0x09CC)

// Working variables in fixed RAM
// NOTE: $CF10-$CF17 conflicts with ACTOR_DRAW_* in bmpactor_rom!
// NOTE: $CF92-$CF9F conflicts with VM_MSG_ACTIVE, VM_VERB_OP/ID, verb_state!
// NOTE: $C000-$C00C conflicts with mask buffer!
// Using $09C0-$09CF instead (after sprite data at $0800-$09BF, before bitmap at $2000)
#define BT_COUNT          (*(volatile u8*)0x09C0)
#define BT_STR_LO         (*(volatile u8*)0x09C1)
#define BT_STR_HI         (*(volatile u8*)0x09C2)
#define BT_BMP_LO         (*(volatile u8*)0x09C3)
#define BT_BMP_HI         (*(volatile u8*)0x09C4)
#define BT_SCR_LO         (*(volatile u8*)0x09C5)
#define BT_SCR_HI         (*(volatile u8*)0x09C6)
#define BT_LEN            (*(volatile u8*)0x09C7)
#define BT_CX             (*(volatile u8*)0x09C8)

// Constants
#define SCREEN_RAM        0x0400
#define COLOR_RAM         0xD800
#define VIEW_COLS         40

// Multicolor pixel patterns
#define PX0 0xC0
#define PX1 0x30
#define PX2 0x0C
#define PX3 0x03
#define PX01 (PX0|PX1)
#define PX12 (PX1|PX2)
#define PX23 (PX2|PX3)
#define PX02 (PX0|PX2)
#define PX13 (PX1|PX3)
#define PX03 (PX0|PX3)
#define PX012 (PX0|PX1|PX2)
#define PX123 (PX1|PX2|PX3)
#define PX013 (PX0|PX1|PX3)
#define PX023 (PX0|PX2|PX3)
#define PX0123 0xFF
#define PX__ 0x00

// ============================================================================
// Font Data
// ============================================================================

const u8 font_basic[] = {
    PX__, PX__, PX__, PX__, PX__, PX__, PX__, PX__,  // Space
    PX12, PX12, PX12, PX12, PX12, PX__, PX12, PX__,  // !
    PX03, PX03, PX03, PX__, PX__, PX__, PX__, PX__,  // "
    PX13, PX0123, PX13, PX13, PX0123, PX13, PX__, PX__,  // #
    PX12, PX0123, PX01, PX12, PX23, PX0123, PX12, PX__,  // $
    PX03, PX03, PX12, PX12, PX12, PX03, PX03, PX__,  // %
    PX12, PX03, PX03, PX12, PX03, PX03, PX123, PX__,  // &
    PX12, PX12, PX12, PX__, PX__, PX__, PX__, PX__,  // '
    PX23, PX12, PX01, PX01, PX01, PX12, PX23, PX__,  // (
    PX01, PX12, PX23, PX23, PX23, PX12, PX01, PX__,  // )
    PX__, PX13, PX12, PX0123, PX12, PX13, PX__, PX__,  // *
    PX__, PX12, PX12, PX0123, PX12, PX12, PX__, PX__,  // +
    PX__, PX__, PX__, PX__, PX__, PX12, PX12, PX01,  // ,
    PX__, PX__, PX__, PX0123, PX__, PX__, PX__, PX__,  // -
    PX__, PX__, PX__, PX__, PX__, PX12, PX12, PX__,  // .
    PX23, PX23, PX12, PX12, PX12, PX01, PX01, PX__,  // /
    PX12, PX03, PX03, PX03, PX03, PX03, PX12, PX__,  // 0
    PX12, PX012, PX12, PX12, PX12, PX12, PX0123, PX__,  // 1
    PX012, PX23, PX23, PX12, PX01, PX01, PX0123, PX__,  // 2
    PX0123, PX23, PX23, PX12, PX23, PX23, PX012, PX__,  // 3
    PX23, PX023, PX013, PX0123, PX23, PX23, PX23, PX__,  // 4
    PX0123, PX01, PX012, PX23, PX23, PX23, PX012, PX__,  // 5
    PX123, PX01, PX01, PX012, PX03, PX03, PX12, PX__,  // 6
    PX0123, PX23, PX23, PX12, PX12, PX12, PX12, PX__,  // 7
    PX12, PX03, PX03, PX12, PX03, PX03, PX12, PX__,  // 8
    PX12, PX03, PX03, PX123, PX23, PX23, PX012, PX__,  // 9
    PX__, PX12, PX12, PX__, PX12, PX12, PX__, PX__,  // :
    PX__, PX12, PX12, PX__, PX12, PX12, PX01, PX__,  // ;
    PX23, PX12, PX01, PX01, PX12, PX23, PX__, PX__,  // <
    PX__, PX0123, PX__, PX__, PX0123, PX__, PX__, PX__,  // =
    PX01, PX12, PX23, PX23, PX12, PX01, PX__, PX__,  // >
    PX12, PX03, PX23, PX12, PX12, PX__, PX12, PX__,  // ?
};

const u8 font_upper[] = {
    PX12, PX03, PX03, PX0123, PX03, PX03, PX03, PX__,  // A
    PX012, PX03, PX03, PX012, PX03, PX03, PX012, PX__,  // B
    PX123, PX01, PX01, PX01, PX01, PX01, PX123, PX__,  // C
    PX012, PX03, PX03, PX03, PX03, PX03, PX012, PX__,  // D
    PX0123, PX01, PX01, PX012, PX01, PX01, PX0123, PX__,  // E
    PX0123, PX01, PX01, PX012, PX01, PX01, PX01, PX__,  // F
    PX123, PX01, PX01, PX013, PX03, PX03, PX123, PX__,  // G
    PX03, PX03, PX03, PX0123, PX03, PX03, PX03, PX__,  // H
    PX0123, PX12, PX12, PX12, PX12, PX12, PX0123, PX__,  // I
    PX0123, PX23, PX23, PX23, PX23, PX03, PX12, PX__,  // J
    PX03, PX03, PX02, PX01, PX02, PX03, PX03, PX__,  // K
    PX01, PX01, PX01, PX01, PX01, PX01, PX0123, PX__,  // L
    PX03, PX0123, PX0123, PX03, PX03, PX03, PX03, PX__,  // M
    PX03, PX03, PX012, PX0123, PX023, PX03, PX03, PX__,  // N
    PX12, PX03, PX03, PX03, PX03, PX03, PX12, PX__,  // O
    PX012, PX03, PX03, PX012, PX01, PX01, PX01, PX__,  // P
    PX12, PX03, PX03, PX03, PX03, PX02, PX13, PX__,  // Q
    PX012, PX03, PX03, PX012, PX02, PX03, PX03, PX__,  // R
    PX123, PX01, PX01, PX12, PX23, PX23, PX012, PX__,  // S
    PX0123, PX12, PX12, PX12, PX12, PX12, PX12, PX__,  // T
    PX03, PX03, PX03, PX03, PX03, PX03, PX12, PX__,  // U
    PX03, PX03, PX03, PX03, PX03, PX12, PX12, PX__,  // V
    PX03, PX03, PX03, PX03, PX0123, PX0123, PX03, PX__,  // W
    PX03, PX03, PX12, PX12, PX12, PX03, PX03, PX__,  // X
    PX03, PX03, PX03, PX12, PX12, PX12, PX12, PX__,  // Y
    PX0123, PX23, PX12, PX12, PX12, PX01, PX0123, PX__,  // Z
};

const u8 font_lower[] = {
    PX__, PX__, PX123, PX23, PX123, PX03, PX123, PX__,  // a
    PX01, PX01, PX012, PX03, PX03, PX03, PX012, PX__,  // b
    PX__, PX__, PX123, PX01, PX01, PX01, PX123, PX__,  // c
    PX23, PX23, PX123, PX03, PX03, PX03, PX123, PX__,  // d
    PX__, PX__, PX12, PX03, PX0123, PX01, PX12, PX__,  // e
    PX123, PX01, PX0123, PX01, PX01, PX01, PX01, PX__,  // f
    PX__, PX__, PX123, PX03, PX123, PX23, PX12, PX__,  // g
    PX01, PX01, PX012, PX03, PX03, PX03, PX03, PX__,  // h
    PX12, PX__, PX12, PX12, PX12, PX12, PX12, PX__,  // i
    PX12, PX__, PX12, PX12, PX12, PX12, PX01, PX__,  // j
    PX01, PX01, PX03, PX02, PX01, PX02, PX03, PX__,  // k
    PX01, PX12, PX12, PX12, PX12, PX12, PX123, PX__,  // l
    PX__, PX__, PX0123, PX0123, PX03, PX03, PX03, PX__,  // m
    PX__, PX__, PX012, PX03, PX03, PX03, PX03, PX__,  // n
    PX__, PX__, PX12, PX03, PX03, PX03, PX12, PX__,  // o
    PX__, PX__, PX012, PX03, PX012, PX01, PX01, PX__,  // p
    PX__, PX__, PX123, PX03, PX123, PX23, PX23, PX__,  // q
    PX__, PX__, PX012, PX03, PX01, PX01, PX01, PX__,  // r
    PX__, PX__, PX123, PX01, PX12, PX23, PX012, PX__,  // s
    PX12, PX12, PX0123, PX12, PX12, PX12, PX123, PX__,  // t
    PX__, PX__, PX03, PX03, PX03, PX03, PX123, PX__,  // u
    PX__, PX__, PX03, PX03, PX03, PX12, PX12, PX__,  // v
    PX__, PX__, PX03, PX03, PX0123, PX0123, PX03, PX__,  // w
    PX__, PX__, PX03, PX12, PX12, PX12, PX03, PX__,  // x
    PX__, PX__, PX03, PX03, PX123, PX23, PX12, PX__,  // y
    PX__, PX__, PX0123, PX23, PX12, PX01, PX0123, PX__,  // z
};

// Pointer for screen writes at $CF8A-$CF8B
#define SCR_PTR_LO  (*(volatile u8*)0xCF8A)
#define SCR_PTR_HI  (*(volatile u8*)0xCF8B)

// NOTE: Font data is now copied to FONT_TMP_0-7 by the assembly helper
// (get_font_ptr_asm), so we don't need copy_font_to_temp anymore

// ============================================================================
// String Drawing - addresses pre-computed, simple loop
void bmptext_string_impl(void)
{
    // Copy string pointer from ROM params to working area
    BT_STR_LO = ROM_PARAM_STR_LO;
    BT_STR_HI = ROM_PARAM_STR_HI;

    // Set up other params
    BT_BMP_LO = ROM_PARAM_BMP_LO;
    BT_BMP_HI = ROM_PARAM_BMP_HI;
    BT_SCR_LO = ROM_PARAM_SCR_LO;
    BT_SCR_HI = ROM_PARAM_SCR_HI;
    BT_COUNT = 0;
    BT_CX = ROM_PARAM_CX;

    // Simple loop - no multiplication, just addition
    while (BT_CX < VIEW_COLS) {
        // Set up ZP pointer RIGHT before reading (to avoid cc65 corruption)
        setup_string_ptr();

        // Read character from string using assembly helper
        ROM_PARAM_CHAR = read_string_byte();
        if (ROM_PARAM_CHAR == 0) break;

        // Variable substitution escape: 0x01 + var_idx → render decimal number
        if (ROM_PARAM_CHAR == ESCAPE_MARKER) {
            render_var_escape();  // advances BT_STR, renders digits, updates all pointers
            continue;
        }

        // Get font data - assembly copies directly to FONT_TMP_0-7
        get_font_ptr_asm(ROM_PARAM_CHAR);

        // CRITICAL: Set up ZP bitmap pointer using assembly helper
        // This avoids cc65 corrupting ZP locations with C expressions
        setup_bitmap_ptr();
        // Draw 8 bytes to bitmap using assembly helper - MUST follow ZP setup immediately
        write_font_to_bitmap();

        // Set up screen pointer: $0400 + BT_SCR_HI:BT_SCR_LO
        SCR_PTR_LO = BT_SCR_LO;
        SCR_PTR_HI = 0x04 + BT_SCR_HI;

        // Set screen and color RAM using simpler pointer dereference
        *(volatile u8*)((u16)SCR_PTR_HI << 8 | SCR_PTR_LO) = 0x00;
        // Color RAM: $D800 + offset
        *(volatile u8*)(0xD800 + ((u16)BT_SCR_HI << 8) + BT_SCR_LO) = ROM_PARAM_COLOR & 0x0F;

        // Increment string pointer in BT_STR (since we re-setup ZP each iteration)
        BT_STR_LO = BT_STR_LO + 1;
        if (BT_STR_LO == 0) BT_STR_HI = BT_STR_HI + 1;

        // Bitmap: +8 bytes per character
        BT_BMP_LO = BT_BMP_LO + 8;
        if (BT_BMP_LO < 8) BT_BMP_HI = BT_BMP_HI + 1;  // Carry

        // Screen/color: +1 per character
        BT_SCR_LO = BT_SCR_LO + 1;
        if (BT_SCR_LO == 0) BT_SCR_HI = BT_SCR_HI + 1;

        BT_CX = BT_CX + 1;
        BT_COUNT = BT_COUNT + 1;
    }

    ROM_RESULT = BT_COUNT;
}

// ============================================================================
// Segment Drawing - draw centered text for wait marker messages
// Called by rom_bmptext_segment() after string copied to RAM buffer
// Uses MSG_* state at $09CD+ and draws centered on MSG_LINE_CY
// ============================================================================

// NOTE: MSG_LINE_CY and MSG_WAIT_COLOR already defined in romcall.h
void seg_place(void);   // gfx/seg_place.s

void bmptext_segment_impl(void)
{
    // String is already in RAM buffer, pointer in ROM_PARAM_STR_LO/HI

    // Step 1: Count string length (accounting for variable escape width)
    BT_STR_LO = ROM_PARAM_STR_LO;
    BT_STR_HI = ROM_PARAM_STR_HI;
    BT_LEN = 0;

    while (BT_LEN < VIEW_COLS) {
        ROM_PARAM_CHAR = *(volatile u8*)((u16)BT_STR_HI << 8 | BT_STR_LO);
        if (ROM_PARAM_CHAR == 0) break;
        if (ROM_PARAM_CHAR == ESCAPE_MARKER) {
            // Skip 0x01 marker
            BT_STR_LO = BT_STR_LO + 1;
            if (BT_STR_LO == 0) BT_STR_HI = BT_STR_HI + 1;
            // Read var_idx and count its decimal digits
            ROM_PARAM_CHAR = *(volatile u8*)((u16)BT_STR_HI << 8 | BT_STR_LO);
            var_to_digits(ROM_PARAM_CHAR);
            BT_LEN = BT_LEN + VAR_DIGIT_CNT;
            // Skip past var_idx
            BT_STR_LO = BT_STR_LO + 1;
            if (BT_STR_LO == 0) BT_STR_HI = BT_STR_HI + 1;
            continue;
        }
        BT_STR_LO = BT_STR_LO + 1;
        if (BT_STR_LO == 0) BT_STR_HI = BT_STR_HI + 1;
        BT_LEN = BT_LEN + 1;
    }

    // Steps 2+3: start column from MSG_ANCHOR, and the line's screen/bitmap
    // offsets (gfx/seg_place.s)
    seg_place();

    // Step 4: Draw string using same loop as bmptext_string_impl
    BT_STR_LO = ROM_PARAM_STR_LO;
    BT_STR_HI = ROM_PARAM_STR_HI;
    BT_COUNT = 0;

    // Use the color from message state
    ROM_PARAM_COLOR = MSG_WAIT_COLOR;

    while (BT_CX < VIEW_COLS) {
        // Set up ZP pointer RIGHT before reading
        setup_string_ptr();

        // Read character
        ROM_PARAM_CHAR = read_string_byte();
        if (ROM_PARAM_CHAR == 0) break;

        // Variable substitution escape: 0x01 + var_idx → render decimal number
        if (ROM_PARAM_CHAR == ESCAPE_MARKER) {
            render_var_escape();
            continue;
        }

        // Get font data
        get_font_ptr_asm(ROM_PARAM_CHAR);

        // Draw to bitmap
        setup_bitmap_ptr();
        write_font_to_bitmap();

        // Set screen and color RAM
        SCR_PTR_LO = BT_SCR_LO;
        SCR_PTR_HI = 0x04 + BT_SCR_HI;
        *(volatile u8*)((u16)SCR_PTR_HI << 8 | SCR_PTR_LO) = 0x00;
        *(volatile u8*)(0xD800 + ((u16)BT_SCR_HI << 8) + BT_SCR_LO) = ROM_PARAM_COLOR & 0x0F;

        // Increment pointers
        BT_STR_LO = BT_STR_LO + 1;
        if (BT_STR_LO == 0) BT_STR_HI = BT_STR_HI + 1;

        BT_BMP_LO = BT_BMP_LO + 8;
        if (BT_BMP_LO < 8) BT_BMP_HI = BT_BMP_HI + 1;

        BT_SCR_LO = BT_SCR_LO + 1;
        if (BT_SCR_LO == 0) BT_SCR_HI = BT_SCR_HI + 1;

        BT_CX = BT_CX + 1;
        BT_COUNT = BT_COUNT + 1;
    }

    ROM_RESULT = BT_COUNT;
}
