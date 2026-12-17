// SCUMM64 Bitmap Actor System
// Draw actors as tiles into multicolor bitmap instead of sprites

#ifndef BMPACTOR_H
#define BMPACTOR_H

#include "mi64_types.h"

// Actor dimensions in cells (8x8 pixels each)
#define ACTOR_CELL_H    4       // 32 pixels tall

// With half-cell horizontal shift, can span +1 cell
#define ACTOR_SAVE_H    5       // Max cells tall (sub-cell Y positioning)

// Maximum concurrent bitmap actors
#define MAX_BMP_ACTORS  4

typedef struct {
    // Position in game coordinates
    int x, y;

    // Cell position (computed from x,y)
    u8 cell_x, cell_y;

    // Sub-cell offset (0-7 for smooth movement)
    u8 sub_x;           // 0 or 4 for half-cell
    u8 sub_y;           // 0-7 for smooth vertical

    // State
    u8 flags;
    u8 direction;       // DIR_DOWN, DIR_UP, etc.
    u8 anim_frame;      // Current frame in walk cycle
    u8 anim_timer;      // Countdown to next frame

    // Previous position (for dirty rect)
    u8 prev_cell_x, prev_cell_y;
    u8 prev_sub_x, prev_sub_y;

    // Z-order (lower = further back, drawn first)
    u8 z_order;
} BmpActor;

// Actor frame data format:
// For each frame, we store 2 shift variants (aligned and half-shifted)
// Each variant: ACTOR_CELL_W * ACTOR_CELL_H cells
// Each cell: 8 bytes bitmap data
// Screen/color RAM values stored separately (shared across frames)

typedef struct {
    const u8* bitmap_data;      // Pointer to bitmap frames in ROM
    const u8* screen_data;      // Screen RAM colors (per cell)
    const u8* color_data;       // Color RAM values (per cell)
    u8 frame_count;             // Frames per direction
    u8 anim_speed;              // Frames between animation updates
} ActorGfx;

// Global actor array
extern BmpActor bmp_actors[MAX_BMP_ACTORS];

// Initialize the bitmap actor system
void bmpactor_init(void);

// Create a new actor, returns actor index or 0xFF if full
u8 bmpactor_create(int x, int y, u8 direction);

// Destroy an actor
void bmpactor_destroy(u8 idx);

// Move actor to new position (handles dirty tracking)
void bmpactor_move(u8 idx, int new_x, int new_y);

// Set actor direction
void bmpactor_set_dir(u8 idx, u8 direction);

// Start/stop animation
void bmpactor_animate(u8 idx, u8 enable);

// Update all actors (call once per frame)
// Handles animation timing and dirty rect updates
void bmpactor_update(void);

// Draw all visible actors (call after update, before raster split)
// Draws back-to-front based on z_order
void bmpactor_draw_all(void);

// Erase all actors (restore backgrounds)
// Call this before drawing if actors moved
void bmpactor_erase_all(void);

#endif // BMPACTOR_H
