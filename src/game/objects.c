// SCUMM64 Object System - Implementation
// Data-driven object/item handling

#include "objects.h"
#include "ui.h"
#include "romcall.h"  // For VM script dispatch
#include "compat.h"   // For PEEK

// Room transition (game_change_room.s)
extern void game_change_room(u8 room_id, int spawn_x, int spawn_y);

// Assembly: generic dynamic-name expansion (verb_dispatch.s). Names may
// embed the text pipeline's 0x01 <var_idx> escape (converter-emitted, e.g.
// MI1's '#####' money placeholder → 0x01+194); expands to the var's decimal
// value in $03C0. Returns src unchanged when no escape present.
extern const char* __fastcall__ name_expand_escapes(const char* src);

// ============================================================================
// Object Definitions (const, ROM)
// ============================================================================

// Object table lives in Bank 3 ROMH — obj_get_initial_room() reads a slot's
// static room straight from it (LOWCODE helper in sprite_rom.s).  The old
// obj_table_init_from_rom() room-copy into RAM is gone (room byte dropped).

// ============================================================================
// Room Object Instances
// Now loaded from ROM bundles - hardcoded data removed to save memory
// ============================================================================

extern void apos_init(void);    // game/actor_pos.s

// ============================================================================
// Runtime State (RAM)
// Initialized to move from BSS to DATA (BSS at $BD00+ shadowed by ROMH)
// ============================================================================

// Pinned at $1DF4 in the OBJ_CORE segment — the VM's per-slot
// getOwner resolve (vm_tick_phase1.s OBJ_STATE_OWNER = $1DF5) hardcodes this
// base because the VM ROM is a separate link.  When obj_state floated in BSS,
// any BSS layout shift silently desynced that equate (off-by-one-object
// owner reads).  NOT crt0-zeroed (only the BSS segment is) — obj_init()
// clears every record explicitly, which it always did.
#pragma bss-name(push, "OBJ_CORE")
ObjectState obj_state[MAX_OBJECTS];
#pragma bss-name(pop)

// current_room_objects is now a macro in objects.h pointing to fixed address 0xCF18


// ============================================================================
// Object Lookup Functions
// ============================================================================

#pragma code-name(push, "HICODE")   // cold: boot-only, see below
// HICODE: sole caller is boot_init (game.c).  Not reached from ROM-side code or an IRQ, so
// $01=$35 holds (eligibility rule 1 in c64_4000.cfg).  Note the tables
// it zeroes are read from ROM-side code — that is fine, the DATA lives
// in pinned low RAM; only this initialiser moved.
void obj_init(void)
{
    u16 i;

    // Clear the whole unified table — OWNER_ROOM (0x0F) matches SCUMM
    // convention.  OBJ_CORE is not crt0-zeroed, so explicit init is
    // mandatory.  Direct index is valid now (single array); the loop counter
    // is u16 because MAX_OBJECTS (236) still fits u8 but a future bump past
    // 255 must not silently wrap.
    //
    // The loop STARTS AT 0.  It used to start at 1 under a comment claiming
    // "obj_state[0] stays zero (id 0 is the null-object sentinel)" — but
    // nothing zeroes it: OBJ_CORE is outside the crt0-cleared BSS, so slot 0
    // held boot garbage ($FF/$FF on two independent cold boots).
    // obj_get_state_val() masks $3F, so getState(0) answered 63 instead of
    // SCUMM's 0, and every guard that evaluates getState() on a var that
    // happens to be 0 — `getState(VAR_ME) == n` in every door's walk-to
    // handler, SC_025's `getState(Local[0]) == 0` open gate — read that
    // garbage and branched on RAM contents.  ScummVM's _objectStateTable[0]
    // is 0 like every other entry.
    for (i = 0; i < MAX_OBJECTS; i++) {
        obj_state[i].state = 0;
        obj_state[i].owner = OWNER_ROOM;
    }

    // Arm the objimg draw-queue flag once at boot (OBJ_DIRTY_FLAG at $CB44 —
    // formerly ext_state.dirty_any; relocated out of the grown obj_state
    // table).  One harmless full scan beats trusting garbage.
    *(volatile u8*)OBJ_DIRTY_FLAG_ADDR = 1;

    // The corroding-mug dynamic-class overlay (MUG_DYN_CLASS_BASE, zeroed
    // AFTER the obj_state fill above so each mug reads as fresh), the
    // persistent ext-state overlay (PERSIST_VAL, gfx/conv_persist.s) and
    // per-actor elevation (ACTOR_ELEV_LO/HI, HIRAM: a warm reset keeps it) are zeroed by
    // rom_vm_init's boot seed, which main() runs after this —
    // vm/vm_fetch.s boot_seed (moved out of MAIN).
    // Per-actor NPC position memory (romcall.h ACTOR_POS_*) is HIRAM too, so
    // a warm reset would keep it: every actor starts "never placed".
    apos_init();

    // Initialize current room objects to NULL
    // Will be set by room bundle loader before first room is entered
    current_room_objects = (const RoomObject*)0;
}
#pragma code-name(pop)


ObjectState* obj_get_state(u16 obj_id)
{
    if (obj_id == 0 || obj_id >= MAX_OBJECTS) {
        return (ObjectState*)0;
    }
    return &obj_state[obj_id];
}

// obj_get_state_val() / obj_get_state_raw() / obj_set_state_val() are hand-asm
// (game/obj_state_val.s).  Single unified table now: direct id*2 index for
// id < MAX_OBJECTS, no-op / 0 for id >= MAX_OBJECTS.  The masked getter hides
// the conv_set_state.s dirty bit 7 and the conv_drawobj.s positioned bit 6.
//
// objimg_draw_dirty() — the setState dirty-bit drain — is hand-asm too
// (game/objimg_dirty.s): it scans the unified table for bit-7 entries and
// blits/erases them, gated by OBJ_DIRTY_FLAG (the former ext_state.dirty_any).

// Get current room ID for ROM name lookup
// Defined in game.c
extern u8 current_room;

// ============================================================================
// Name Override Table — hand-asm in game/name_override.s, keyed by the full
// 16-bit object id (the old C table kept only the low byte, so renaming pool
// object 40059 = $9C7B to "river" also renamed inventory banana 123 = $7B).
// ============================================================================

// Assembly: scan bundle name table at $0C20 for room object names
extern const char* bundle_get_name(u16 obj_id);

const char* obj_get_name(u16 obj_id)
{
    const char* ov;

    // (The 0xE000|actor_id virtual-actor ids used to be answered here with a
    // hardcoded "pirate" — an engine constant naming one game's content, and
    // the exact thing CONTRIBUTING.md's engine/game rule forbids.  They are >=
    // MAX_OBJECTS, so the bundle name table below now serves them from
    // actor_obj_map.json's "name" like any other actor.)

    // Check name override — copies to $03C0 if found
    ov = name_override_get(obj_id);

    // Bundle name table in RAM.  Two id windows reach it: room objects
    // (>= MAX_OBJECTS) and, since 2026-09-10, ACTORS (< COMPACT_ID_BASE).
    // SCUMM shares one id space between objects and actors — ids below
    // NUM_ACTORS ARE actors, which is why the converter's compact map starts
    // at COMPACT_ID_BASE — and `actorOps <a> Name "..."` gives an actor a name
    // that getObjectName(a) then returns.  SCUMM64's VM parses and discards that
    // sub-op, so a room that needs its actor named carries the name in its own
    // bundle instead (build_room.py, from actor_obj_map.json).  Room 021's
    // monkey is the case in point: SC_023 resolves the hover to actor 2, and
    // without this the sentence line renders "Look at" with no object.
    //
    // The middle window [COMPACT_ID_BASE, MAX_OBJECTS) is deliberately NOT
    // served from here: those are compact object ids, and only the ROM name
    // bank's copy carries the \x01 count/name escapes that
    // name_expand_escapes() resolves ("### pieces of eight").  135 bundle
    // entries fall in that window; serving them here would freeze the
    // placeholder on screen.
    if (!ov) {
        if (obj_id >= COMPACT_ID_BASE && obj_id < MAX_OBJECTS) {
            // Compact object id.  Bank 25 ROM name bank, keyed by the object's
            // static home room (from the ROM obj_table) so a picked-up item
            // still resolves its name.  Room 0 (global item) falls back to
            // current_room.
            u8 initial_room = obj_get_initial_room(obj_id);
            u8 lookup_room = initial_room ? initial_room : current_room;
            ov = rom_get_object_name(obj_id, lookup_room);
        } else {
            ov = bundle_get_name(obj_id);
        }
    }

    // Expand 0x01 <var> escapes so every consumer (sentence line,
    // inventory window, bmptext) sees the final string. NULL passes
    // through unchanged.
    return name_expand_escapes(ov);
}

// obj_get_flags() + its obj_table_rom_lookup LOWCODE helper dead-stripped
// (no callers; the Bank-3 ROMH obj_table itself stays).
//
// obj_get_initial_room() is now a LOWCODE asm helper in sprite_rom.s that
// scans the ROM obj_table for the id and returns its static room (0 if none).
// The room byte was dropped from the RAM ObjectState in the object-model
// migration, so it is served straight from ROM.

// ============================================================================
// Room Object Functions
// ============================================================================

// obj_get_at() converted to hand-asm — see game/obj_get_at.s (MAIN space
// reclaim). Same point-in-hotspot / last-match / touchable+owner
// semantics; the untouchable bit-test is inlined there. Prototype in objects.h.

// obj_load_room() removed - room objects now loaded from ROM bundles

// ============================================================================
// Inventory Helpers
// ============================================================================

// obj_pickup() dead-stripped — no caller; PICKUP is applied by
// the VM (vm_fetch.s _vm_pickup_state_sync) and the inventory drain.
// obj_drop() dead-stripped — no caller; SCUMM scripts drop items
// via setOwner, not through an engine-side helper.

// obj_is_in_inventory: hand-asm in game/obj_state_val.s since 2026-10-30
// (50 B of C for a two-byte lookup); prototype in objects.h.
