// SCUMM64 Object System - Header
// Data-driven object/item handling

#ifndef OBJECTS_H
#define OBJECTS_H

#include "mi64_types.h"

// Object flags
#define OBJ_PICKUPABLE   0x01
#define OBJ_OPENABLE     0x02
#define OBJ_TALKABLE     0x04
#define OBJ_PERSON       0x08
#define OBJ_LOCKED       0x10
#define OBJ_INVISIBLE    0x20

// Owner constants — must match SCUMM v5 conventions:
// Scripts compare GETOWN results against these values directly
#define OWNER_ROOM       0x0F  // Object is in its room (SCUMM OF_OWNER_MASK)
#define OWNER_PLAYER     EGO_ACTOR_ID  // in the player's inventory (game_limits.h)
// Other values = owned by that actor ID (e.g., 13 = cook)

// Maximum objects with full tracking (inventory items, NPCs, stateful objects).
// SCUMM object IDs reach ~1185, but most are room-only hotspots.  Only objects
// that are ever setState/setOwner/pickup targets get a COMPACT id (< MAX_OBJECTS)
// assigned whole-game in data/object_defs.json.  Objects with IDs >= MAX_OBJECTS
// are room-only (no state tracking).
//
// Storage layout (object-model migration): a SINGLE unified table
//   obj_state[MAX_OBJECTS], stride 2 {u8 state, u8 owner}, pinned at $1DF4.
// The former split (obj_state[40] core + obj_state_ext[18] + a linear ext_state
// table for ids >= 58) collapsed into this one whole-game compact id space.
// The per-slot room byte was dropped — obj_get_initial_room() serves it from
// the ROM obj_table instead (room is static, never mutated at runtime).
#include "game_limits.h"   /* MAX_OBJECTS — generated from game.json "limits" */

// Object definition (const, stored in ROM)
typedef struct {
    u16 id;                   // Unique object ID (0=end marker, up to 995)
    u8 flags;                 // OBJ_* flags
    u8 initial_room;          // Starting room (0=global/inventory item)
    const char* name;         // Display name (lowercase)
    const char* look_text;    // "Look at" response (NULL=use handler)
} ObjectDef;

// Room object instance (position/hotspot in a room)
typedef struct {
    u16 obj_id;               // SCUMM object ID (0=end marker) - range 0-995
    u16 x;                    // Hotspot X position (game coordinates, multi-screen)
    u8 y;                     // Hotspot Y position (0-143)
    u16 w;                    // Hotspot width (can span screens)
    u8 h;                     // Hotspot height
    u16 walk_x;               // Walk-to X position (multi-screen)
    u8 walk_y;                // Walk-to Y position
} RoomObject;

// Per-object runtime state (RAM, mutable).  2 bytes — the room byte was
// dropped in the object-model migration (served from the ROM obj_table via
// obj_get_initial_room()).  stride-2 addressing ($1DF4 + id*2) is hand-synced
// into the accessor asm (see objects.c note).
typedef struct {
    u8 state;     // 0=default, 1-15=animation/alt states (bit6 positioned, bit7 dirty)
    u8 owner;     // OWNER_ROOM, OWNER_PLAYER, or actor ID
} ObjectState;

// Single whole-game object state table, pinned at $1DF4 (OBJ_CORE segment).
// Direct obj_state[id] indexing is valid for 0 < id < MAX_OBJECTS; use
// obj_get_state(id) / OBJ_STATE(id) when id may be 0 or out of range (returns
// NULL for those).
extern ObjectState obj_state[MAX_OBJECTS];

// objimg draw-queue arm (formerly ext_state.dirty_any at $1ED0, which now falls
// inside the grown obj_state table).  Relocated to $CB44 (OBJ_AUX, freed by the
// obj_state_ext deletion).  Set by every setState dirty-bit writer; read+cleared
// by objimg_draw_dirty (hand-synced literal in obj_state_val.s / conv_set_state.s
// / objimg_dirty.s — keep in lockstep).
#define OBJ_DIRTY_FLAG_ADDR 0xCB44

// Static home room of a stateful object, read from the ROM obj_table (the room
// byte was dropped from the RAM ObjectState).  0 if the id has no table entry.
// LOWCODE asm helper in sprite_rom.s.
u8 __fastcall__ obj_get_initial_room(u16 obj_id);

// Resolve an obj_id to its ObjectState slot.  Routes through obj_get_state()
// which returns NULL for id 0 / id >= MAX_OBJECTS; dereferencing NULL traps,
// so callers that might pass those must null-check via obj_get_state directly.
#define OBJ_STATE(id)  (*obj_get_state(id))

// Current room's object list (set by room loader or ROM bundle loader)
// Stored at fixed address 0xCF18 so ROM module can write to it directly
#define current_room_objects (*(const RoomObject* volatile *)0xCF18)

// Object state value accessors.  All ids now live in the single unified
// obj_state[] table (id < MAX_OBJECTS); ids >= MAX_OBJECTS are room-only and
// these no-op / return 0.  The former linear ext_state table for ids >= 58
// (and its persistent overlay) is retired by the whole-game compact id space.
u8 obj_get_state_val(u16 obj_id);             // Returns 0-15, default 0 (SCUMM initial)
u8 obj_get_state_raw(u16 obj_id);             // Raw byte incl. dirty 7 / positioned 6 / class-24 reveal 5
void obj_set_state_val(u16 obj_id, u8 state); // Sets .state (masking preserved)

// Object system functions
void obj_init(void);
ObjectState* obj_get_state(u16 obj_id);
const char* obj_get_name(u16 obj_id);

// Name override functions (dynamic name changes via setObjectName)
const char* name_override_get(u16 obj_id);
void name_override_set(u16 obj_id, const char* name);
// Room change: drop the names of objects no actor owns (ScummVM nukes them).
void name_override_room_change(void);

// Untouchable class (SCUMM class 24) — 32-byte bitmask at $CEC4
// Indexed by the object's INDEX in current_room_objects (byte = i>>3,
// bit = i&7), NOT by obj_id — index bits are alias-free for low-byte id
// collisions and >255 ids.  Seeded from static class-24 data on every
// room entry (obj_seed_untouchable), mutated synchronously by the VM's
// OP_SETSTATE $FE/$FF sentinels (vm_fetch.s → Bank 18 conv_untouch.s).
#define UNTOUCH_BASE 0xCEC4

// Untouchable class (class 24) — assembly helpers (obj_class.s)
void obj_clear_all_untouchable(void);
void obj_seed_untouchable(void);
void process_pending_setstate(void);

// Room object functions
const RoomObject* obj_get_at(int game_x, int game_y);
// obj_load_room() removed - objects now loaded from ROM bundles

// Inventory helpers (work through object system)
u8 __fastcall__ obj_is_in_inventory(u8 obj_id);   // game/obj_state_val.s

#endif
