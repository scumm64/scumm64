// SCUMM64 Walk-Box System
// SCUMM-style walkable area constraints with pathfinding

#ifndef WALKBOX_H
#define WALKBOX_H

#include "mi64_types.h"

// Constants
#define MAX_WALKBOXES   64      // = gfx/walkbox_asm.s MAX_WALKBOXES
#define MAX_PATH_NODES  16
#define NO_BOX          255

// Walk-box vertex (corner point)
// Coordinates are scaled by 2 (actual = stored * 2) to fit in u8
// This gives range 0-510 for x (enough for 320 game coords)
typedef struct {
    u8 x, y;
} WalkVertex;

// Walk-box definition (ROM, per room)
// Convex quadrilateral with 4 corners (SCUMM-style)
// 17 bytes total. Layout must match build_room.py WalkBox.to_bytes and
// walkbox_asm.s BOX_SIZE / BOX_FLAGS_OFF / BOX_ADJ0 / BOX_NUM_ADJ,
// plus the hardcoded record advance in game_change_room.s (flags shadow).
typedef struct {
    WalkVertex ul;          // Upper-left corner
    WalkVertex ur;          // Upper-right corner
    WalkVertex lr;          // Lower-right corner
    WalkVertex ll;          // Lower-left corner
    u8 flags;               // SCUMM flags byte (bit 7 = INVISIBLE / locked)
    u8 adjacent[8];         // IDs of connected boxes (NO_BOX = none)
} WalkBox;

// Room walk data (ROM)
typedef struct {
    u8 box_count;
    const WalkBox* boxes;
} RoomWalkData;

// Walk state (RAM)
typedef struct {
    u8 path[MAX_PATH_NODES];    // Box IDs to traverse
    u8 path_len;                // Number of boxes in path
    u8 path_index;              // Current position in path
    u8 current_box;             // Box actor is currently in
    int waypoint_x, waypoint_y; // Current movement target (intermediate or final)
    int final_x, final_y;       // Ultimate destination
    u8 active;                  // Currently walking?
} WalkState;

// Global state
extern WalkState walk_state;

// Current room's walk data (set by room loader or ROM bundle loader)
// Stored at fixed address 0xCF1A so ROM module can write to it directly
#define current_walkdata (*(const RoomWalkData* volatile *)0xCF1A)

// Scale table for actor perspective scaling (4 Y thresholds + 4 scale values)
// These are pointers to data in the bundle (at offsets 14 and 18)
// Access as arrays: current_scale_y[0..3], current_scale_val[0..3]
// NOTE: Must not conflict with VM state at $CF20-$CF5F!
#define current_scale_y   (*(const u8* volatile *)0xCF1C)   // Pointer to Y thresholds
#define current_scale_val (*(const u8* volatile *)0xCF1E)   // Pointer to scale values

// Room walk data is now loaded from ROM bundles
// Hardcoded data (alley_walkdata, dock_walkdata) has been removed

// Initialize walk system
void walk_init(void);

// walk_load_room() removed - walkdata now loaded from ROM bundles

// Find which box contains a point (returns NO_BOX if none)
u8 walk_find_box(int x, int y);

// Check if a point is walkable
u8 walk_is_walkable(int x, int y);

// Find path from one box to another (BFS)
// Returns path length (0 = no path found)
u8 walk_find_path(u8 start_box, u8 end_box);

// Start walking to a target position
// Handles pathfinding and waypoint setup
void walk_start(int target_x, int target_y, int* actor_x, int* actor_y);

// Update walk movement each frame
// Returns 1 if still walking, 0 if arrived
u8 walk_update(int* actor_x, int* actor_y);

// Get the scale factor for current position (for future actor scaling)
u8 walk_get_scale(int x, int y);

// Snap a point to the nearest walkable position
void walk_snap_to_walkable(int* x, int* y);

#endif
