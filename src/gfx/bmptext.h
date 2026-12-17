// SCUMM64 Bitmap Text System
// Draw text directly into multicolor bitmap

#ifndef BMPTEXT_H
#define BMPTEXT_H

#include "mi64_types.h"

// Maximum message dimensions for save/restore buffer
#define MAX_MSG_ROWS      5   // Support up to 5 lines of dialogue

// Initialize bitmap text system
void bmptext_init(void);

// Draw a string at cell position
// Returns number of characters drawn
u8 bmptext_string(u8 cx, u8 cy, const char* str, u8 color);

// Save the bitmap area before drawing text (for later restore)
// Saves 2 rows starting at cy
void bmptext_save(u8 cy);

// Restore previously saved bitmap area
void bmptext_restore(void);

// Draw message with auto-save/restore support
// Message appears centered, saves background, auto-restores after timeout
void bmptext_message(const char* msg, u8 cy);
void bmptext_message_color(const char* msg, u8 cy, u8 color);

// Call each frame - handles message timeout and restore
void bmptext_tick(void);

// Clear any active message immediately
void bmptext_clear(void);

// Check if a message is currently being displayed
u8 bmptext_is_active(void);

// Cancel text without restoring (use when switching rooms)
void bmptext_cancel(void);

// Flag set when bmptext_restore() runs - signals bitmap actors to re-save background
extern u8 bmptext_restored_flag;

#endif
