// SCUMM64 Room Bundle Loader
// Loads room data (objects, walkboxes) from binary bundles
// Implementation is in ROM module (bmpactor_rom.c), called via romcall.c

#ifndef ROOM_BUNDLE_H
#define ROOM_BUNDLE_H

#include "mi64_types.h"
#include "objects.h"
#include "walkbox.h"
#include "romcall.h"

// Bundle format magic and version
#define ROOM_BUNDLE_MAGIC_0 'M'
#define ROOM_BUNDLE_MAGIC_1 'I'
#define ROOM_BUNDLE_MAGIC_2 '6'
#define ROOM_BUNDLE_MAGIC_3 '4'
#define ROOM_BUNDLE_VERSION_MIN 1  // Minimum supported version

// ROM bank locations for room bundles
// Bundles are stored at offset 0x1D00 in view banks (address $9D00)
#define BUNDLE_ROM_OFFSET   0x1D00

// Room bundle header (22 bytes for v1, 30 bytes for v2, 35 bytes for v3)
// All multi-byte values are little-endian
typedef struct {
    u8 magic[4];          // "MI64"
    u8 version;           // Format version (1, 2, or 3)
    u8 room_id;           // SCUMM room ID
    u16 width;            // Room width in game pixels
    u8 height;            // Room height in game pixels
    u8 num_views;         // Number of 160px views
    u8 num_objects;       // Number of objects
    u8 num_walkboxes;     // Number of walkboxes
    u16 flags;            // Reserved flags
    // Scale data (8 bytes) - for actor perspective scaling
    u8 scale_y[4];        // Y thresholds (top to bottom)
    u8 scale_val[4];      // Scale percentages (255=100%)
    // Version 2+ fields (8 bytes):
    u16 entry_script;     // Offset to entry script (0xFFFF = none)
    u16 exit_script;      // Offset to exit script (0xFFFF = none)
    u16 scripts_offset;   // Offset from bundle start to bytecode
    u16 scripts_size;     // Size of scripts section in bytes
    // Version 3+ fields (5 bytes):
    u8 obj_scripts_count; // Number of object script entries
    u16 obj_scripts_offset; // Offset from bundle start to object scripts table
    u16 name_table_offset;  // Offset to name table (0 = no names)
} RoomBundleHeader;

// Header size constants for offset calculations
#define ROOM_BUNDLE_HEADER_SIZE    35  // Current version

// Script offset value meaning "no script"
#define SCRIPT_NONE 0xFFFF

// Room bundle info (returned after loading)
// NOTE: Must match the layout expected by bundle_load_impl in ROM
typedef struct {
    u8 room_id;
    u16 width;
    u8 height;
    u8 num_views;
    u8 num_objects;
    u8 num_walkboxes;
    const RoomObject* objects;
    const WalkBox* walkboxes;
} RoomBundleInfo;

// ============================================================================
// Room bundle API - calls into ROM module
// ============================================================================

// NOTE: room_bundle_validate removed - bundle_load does its own validation
// Legacy code can use the local implementation in room_bundle.c if needed

// Get pointer to walkboxes section in bundle
// Walkboxes start after header + (num_objects+1)*11
// num_objects is at offset 10 in header
#define room_bundle_get_walkboxes(data) \
    ((const WalkBox*)((data) + ROOM_BUNDLE_HEADER_SIZE + (((u16)((data)[10]) + 1) * 11)))

// Object script table entry (5 bytes each)
// Format: obj_id(2), verb_id(1), script_offset(2)
typedef struct {
    u16 obj_id;
    u8 verb_id;
    u16 script_offset;
} ObjScriptEntry;

#endif // ROOM_BUNDLE_H
