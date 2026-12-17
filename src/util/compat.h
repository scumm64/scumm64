// Compiler compatibility header for cc65
#ifndef COMPAT_H
#define COMPAT_H

#include "mi64_types.h"
#include <string.h>

// ============================================================================
// Memory Map - VIC Bank 0 ($0000-$3FFF)
// ============================================================================

// Avoid conflicts with c64.h (included transitively via cbm.h)
#ifdef COLOR_RAM
#undef COLOR_RAM
#endif

#define SCREEN_RAM      0x0400      // Screen RAM (1000 bytes)
#define SPRITE_BASE     0x0800      // Sprite data area
#define BITMAP_ADDR     0x2000      // Bitmap (8000 bytes)
#define COLOR_RAM       0xD800      // Color RAM (1000 bytes)

// ============================================================================
// VIC-II Registers
// ============================================================================

#define VIC_SPR_X       0xD000      // Sprite X positions (8 sprites, 2 bytes each)
#define VIC_SPR_Y       0xD001      // Sprite Y positions
#define VIC_SPR_XMSB    0xD010      // Sprite X MSB (bit 8 for each sprite)
#define VIC_RASTER      0xD012      // Raster counter
#define VIC_SPR_ENABLE  0xD015      // Sprite enable bits
#define VIC_CTRL2       0xD016      // Control register 2 (XSCROLL, CSEL, MCM)
#define VIC_SPR_PRIORITY 0xD01B     // Sprite-background priority
#define VIC_SPR_MCOLOR  0xD01C      // Sprite multicolor mode
#define VIC_BORDER      0xD020      // Border color
#define VIC_SPR_MC0     0xD025      // Sprite multicolor 0 (shared, bit-pair 01)
#define VIC_SPR_MC1     0xD026      // Sprite multicolor 1 (shared, bit-pair 11)
#define VIC_SPR_COLOR   0xD027      // Sprite colors (8 bytes; per-sprite, bit-pair 10)

// ============================================================================
// CIA Registers
// ============================================================================

#define CIA1_PRA        0xDC00      // Port A (keyboard/joystick)
#define CIA1_PRB        0xDC01      // Port B (keyboard)
#define CIA1_DDRA       0xDC02      // Data direction A
#define CIA1_ICR        0xDC0D      // Interrupt control
#define CIA1_CRA        0xDC0E      // Control register A
#define CIA1_CRB        0xDC0F      // Control register B
#define CIA2_PRA        0xDD00      // Port A (VIC bank, serial)
#define CIA2_DDRA       0xDD02      // Data direction A
#define CIA2_ICR        0xDD0D      // Interrupt control
#define CIA2_CRA        0xDD0E      // Control register A
#define CIA2_CRB        0xDD0F      // Control register B

// ============================================================================
// EasyFlash Registers
// ============================================================================

#define EASYFLASH_BANK    0xDE00    // Bank select (0-63)
#define EASYFLASH_CONTROL 0xDE02    // Control register

// EasyFlash control values
#define EF_8K_MODE  0x06            // ROML only at $8000
#define EF_16K_MODE 0x07            // ROML at $8000, ROMH at $A000
#define EF_KILL     0x04            // Disable cartridge

// ============================================================================
// ROM Bank Assignments
// ============================================================================


// ============================================================================
// Memory Access Macros
// ============================================================================

#ifndef POKE
#define POKE(addr,val) (*(volatile unsigned char*)(addr) = (unsigned char)(val))
#define PEEK(addr)     (*(volatile unsigned char*)(addr))
#endif

// ============================================================================
// External Data (from viewdata.s)
// ============================================================================

extern const u8 View0Data[];
extern const u8 View1Data[];
extern const u8 AlleyData[];

// ============================================================================
// CIA Initialization (defined as macro for C89 compatibility)
// ============================================================================

#define cia_init() do { \
    POKE(CIA1_ICR, 0x7f); \
    POKE(CIA2_ICR, 0x7f); \
    POKE(CIA1_PRA, 0x7f);  /* Port-A latch: bit 7 LOW selects keyboard \
                              column 7 (SPACE row), other bits high. \
                              Combined with DDRA=$80 below, bit 7 drives \
                              column 7 permanently low; bits 0-4 stay \
                              input for joystick port 2 (directions + \
                              fire).  Doing the full keyboard scan would \
                              need DDRA=$FF, but VICE's joystick \
                              emulation reads the PRA latch instead of \
                              the pin level when bits are outputs, so \
                              flipping DDRA breaks the cursor.  Driving \
                              only column 7 is enough for SPACE-skip and \
                              keeps the joystick alive. */ \
    POKE(CIA1_DDRA, 0x80); \
    POKE(CIA1_CRA, 0x08); \
    POKE(CIA1_CRB, 0x08); \
    POKE(CIA2_PRA, 0x07); \
    POKE(CIA2_DDRA, 0x3f); \
    POKE(CIA2_CRA, 0x08); \
    POKE(CIA2_CRB, 0x08); \
    (void)PEEK(CIA1_ICR); \
    (void)PEEK(CIA2_ICR); \
} while(0)

#endif // COMPAT_H
