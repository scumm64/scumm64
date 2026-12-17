// SCUMM64 Room Bundle loader - ROM Module (Bank 4, ROML $8000)
//
// This file once held the BmpActor bitmap-actor subsystem (actor_*_impl,
// draw_actor, restore_background, test/walk frame tables) plus the
// util/fastcopy.s blitters it used.  Its MAIN-side wrappers were
// dead-stripped (never wired to a caller); the bank-side bodies
// (~7 KB of Bank 4) were removed.  Restore from git if ever needed.

#include "romcall.h"

// ============================================================================
// Room Bundle Module Implementation
// ============================================================================

// Bundle format constants (must match room_bundle.h)
// NOTE: Use ASCII hex values because cc65 char constants are PETSCII!
#define ROOM_BUNDLE_MAGIC_0 0x4D  // ASCII 'M'
#define ROOM_BUNDLE_MAGIC_1 0x49  // ASCII 'I'
#define ROOM_BUNDLE_MAGIC_2 0x36  // ASCII '6'
#define ROOM_BUNDLE_MAGIC_3 0x34  // ASCII '4'
#define ROOM_BUNDLE_VERSION_MIN 1  // Minimum supported version
#define ROOM_BUNDLE_VERSION_MAX 8  // Maximum supported version (v8 adds the scenery
                                   // short-row table; header stays 45 B, count at byte 44)

// Fixed memory locations for room data
// LOADED_WALKDATA at $CFA2 (safe from actor/scroll temp at $CF10-$CF17)
#define LOADED_WALKDATA_ADDR  0xCFA2
#define CURRENT_ROOM_OBJECTS_ADDR 0xCF18  // Pointer storage
#define CURRENT_WALKDATA_ADDR 0xCF1A      // Pointer storage
#define CURRENT_SCALE_Y_ADDR  0xCF1C      // 2-byte pointer to Y thresholds
#define CURRENT_SCALE_VAL_ADDR 0xCF1E     // 2-byte pointer to scale values (moved from $CF20 to avoid VM state conflict)

// Script info storage (set by bundle loader, read by game_change_room.s)
#define ROOM_SCRIPTS_BASE_ADDR  0xCF70  // u16: scripts section base address

// Bundle header sizes
#define BUNDLE_HEADER_SIZE_V1 22
#define BUNDLE_HEADER_SIZE_V2 30

// Script "none" value
#define SCRIPT_NONE 0xFFFF

// RoomWalkData struct: box_count (1 byte) + boxes pointer (2 bytes) = 3 bytes
// Located at $CFA2-$CFA4
#define WALKDATA_BOX_COUNT (*(volatile u8*)LOADED_WALKDATA_ADDR)

// Forward declarations
void bundle_load_impl(void);

// Direct ROM param addresses (no struct access = no cc65 runtime)
// RomCallParams at $CF00: param_x(2), param_y(2), param_a(1), param_b(1), param_c(1), param_d(1), result(1)
#define ROM_PARAM_X_ADDR    0xCF00
#define ROM_PARAM_Y_ADDR    0xCF02
#define ROM_PARAM_RESULT    0xCF08

// NOTE: bundle_validate_impl removed - bundle_load_impl does its own validation

// Temporary storage for calculations (in $CF region, unused area)
// NOTE: $CFE0 is used by MASK_BPR - use $CFD2 instead to avoid conflict
#define TEMP_WOFF_ADDR  0xCFD2

// Load a room bundle from memory - minimal version
// param_x = bundle_data pointer
// param_y = info pointer (can be 0 to skip, info filling removed to save space)
// result = 1 on success, 0 on failure
// NOTE: NO local variables, NO struct access - cc65 runtime doesn't work in ROM!
void bundle_load_impl(void)
{
    // CRITICAL: Save BUNDLE_PTR to a fixed location FIRST, before ANY operations
    // that could corrupt $CF00 (cc65 runtime calls use ZP for temps)
    #define SAVED_BUNDLE_PTR_ADDR 0xCFD8
    *(volatile u16*)SAVED_BUNDLE_PTR_ADDR = *(volatile u16*)ROM_PARAM_X_ADDR;

    // From now on, use SAVED_BUNDLE_PTR instead of BUNDLE_PTR
    #define SPTR (*(volatile u16*)SAVED_BUNDLE_PTR_ADDR)

    // Temp storage for calculations (define early, used throughout)
    #define TEMP_CALC_ADDR 0xCFD0

    // Validate magic using direct indexed access
    // NOTE: Use ASCII hex values (0x4D='M', 0x49='I', 0x36='6', 0x34='4')
    if (((const u8*)SPTR)[0] != 0x4D) {
        *(volatile u8*)ROM_PARAM_RESULT = 0;
        return;
    }
    if (((const u8*)SPTR)[1] != 0x49) {
        *(volatile u8*)ROM_PARAM_RESULT = 0;
        return;
    }
    if (((const u8*)SPTR)[2] != 0x36) {
        *(volatile u8*)ROM_PARAM_RESULT = 0;
        return;
    }
    if (((const u8*)SPTR)[3] != 0x34) {
        *(volatile u8*)ROM_PARAM_RESULT = 0;
        return;
    }
    // Check version (accept 1 or 2)
    if (((const u8*)SPTR)[4] < ROOM_BUNDLE_VERSION_MIN) {
        *(volatile u8*)ROM_PARAM_RESULT = 0;
        return;
    }
    if (((const u8*)SPTR)[4] > ROOM_BUNDLE_VERSION_MAX) {
        *(volatile u8*)ROM_PARAM_RESULT = 0;
        return;
    }

    // Store version at $CFE6 for RAM code to check
    *(volatile u8*)0xCFE6 = ((const u8*)SPTR)[4];

    // Scale data lives in bundle at offsets 14-21, set pointers to it
    // Even-aligned addresses work with 16-bit writes
    *(volatile u16*)CURRENT_SCALE_Y_ADDR = SPTR + 14;
    *(volatile u16*)CURRENT_SCALE_VAL_ADDR = SPTR + 18;

    // Objects start after header (22 for v1, 30 for v2, 37 for v3/v4,
    // 45 for v5+).  v5 added actor→object table (3 bytes) and v6 added
    // LS table fields (5 bytes).  build_room.py only emits v6 today, so
    // v5+ collapses to 45 — keeping a separate v5=40 branch overflows
    // ROML by 5 bytes.  If pre-v6 bundles ever resurface, regenerate them.
    #define TEMP_HDR_SIZE_ADDR 0xCFE8
    if (*(volatile u8*)0xCFE6 >= 5) {
        *(volatile u16*)TEMP_HDR_SIZE_ADDR = 45;
    } else if (*(volatile u8*)0xCFE6 >= 3) {
        *(volatile u16*)TEMP_HDR_SIZE_ADDR = 37;
    } else if (*(volatile u8*)0xCFE6 >= 2) {
        *(volatile u16*)TEMP_HDR_SIZE_ADDR = BUNDLE_HEADER_SIZE_V2;
    } else {
        *(volatile u16*)TEMP_HDR_SIZE_ADDR = BUNDLE_HEADER_SIZE_V1;
    }
    // NOTE: Use byte-by-byte write - 16-bit writes fail in ROM context!
    *(volatile u16*)TEMP_CALC_ADDR = SPTR + *(volatile u16*)TEMP_HDR_SIZE_ADDR;
    *(volatile u8*)CURRENT_ROOM_OBJECTS_ADDR = *(volatile u8*)TEMP_CALC_ADDR;
    *(volatile u8*)(CURRENT_ROOM_OBJECTS_ADDR + 1) = *(volatile u8*)(TEMP_CALC_ADDR + 1);

    // Calculate walkbox offset: header_size + (num_objects+1)*11 [+ scenery]
    // Use compact multiplication: n*11 = (n<<3) + (n<<1) + n
    #define TEMP_N_ADDR 0xCFE2
    *(volatile u8*)TEMP_N_ADDR = ((const u8*)SPTR)[10] + 1;  // n = num_objects + 1
    *(volatile u16*)TEMP_WOFF_ADDR = ((u16)(*(volatile u8*)TEMP_N_ADDR) << 3) +
                                     ((u16)(*(volatile u8*)TEMP_N_ADDR) << 1) +
                                     (*(volatile u8*)TEMP_N_ADDR) +
                                     *(volatile u16*)TEMP_HDR_SIZE_ADDR;

    // v8: the scenery short-row table sits between the object table's 11-byte
    // terminator and the walkboxes, so the boxes move down by its length,
    // count*5 + 2 (rows plus a 2-byte zero terminator).  This is the ONLY
    // section base the engine computes instead of reading from the header,
    // which is exactly why the table was put here: a scanner that walks the
    // object table to its terminator is then 11 bytes short of the scenery
    // base and continues into it with no pointer and no arithmetic (see
    // gfx/conv_drawobj.s and game/objimg_dirty.s).  Count is header byte 44,
    // zero on v7 and on any v8 room with no qualifying objects.
    if (((const u8*)SPTR)[44]) {
        *(volatile u8*)TEMP_N_ADDR = ((const u8*)SPTR)[44];   // n = scenery_count
        *(volatile u16*)TEMP_WOFF_ADDR = *(volatile u16*)TEMP_WOFF_ADDR +
                                         ((u16)(*(volatile u8*)TEMP_N_ADDR) << 2) +
                                         (*(volatile u8*)TEMP_N_ADDR) + 2;
    }

    // Set walkdata: box_count is at bundle offset 11
    WALKDATA_BOX_COUNT = ((const u8*)SPTR)[11];

    // boxes_ptr = bundle_base + woff
    // NOTE: Use byte-by-byte writes - 16-bit writes fail in ROM context!
    // Calculate into TEMP_CALC_ADDR, then write bytes separately
    *(volatile u16*)TEMP_CALC_ADDR = SPTR + *(volatile u16*)TEMP_WOFF_ADDR;
    *(volatile u8*)(LOADED_WALKDATA_ADDR + 1) = *(volatile u8*)TEMP_CALC_ADDR;        // low byte
    *(volatile u8*)(LOADED_WALKDATA_ADDR + 2) = *(volatile u8*)(TEMP_CALC_ADDR + 1);  // high byte

    // Point current_walkdata to our static walkdata struct (even-aligned, 16-bit OK)
    *(volatile u16*)CURRENT_WALKDATA_ADDR = LOADED_WALKDATA_ADDR;

    *(volatile u8*)ROM_PARAM_RESULT = 1;
}
