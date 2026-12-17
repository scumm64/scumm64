// Engine state and services a personality's scene-click handler uses
// (ui_scene_click).  Declarations only.

#ifndef SCENE_CLICK_H
#define SCENE_CLICK_H

#include "mi64_types.h"
#include "romcall.h"

// Scroll enable flag (shared with scroll_rom.s)
#define scroll_enabled (*(volatile u8*)0xCFED)

// Cursor position, relocated out of MAIN DATA into fixed low RAM on
// 2026-09-21.  cursor_tick steps it
// from the raster IRQ and from the SID pump, and BOTH run with the cart
// mapped over $8000-$BFFF — where MAIN DATA reads back as cart ROM.  Still
// plain `int` lvalues, so all use sites are unchanged.
#define cursor_x (*(volatile int*)CURSOR_X_ADDR)
#define cursor_y (*(volatile int*)CURSOR_Y_ADDR)

int sprite_to_game_x(int sprite_x);
int sprite_to_game_y(int sprite_y);

// Actor click detection (obj_class.s)
extern u8 actor_get_at(int gx, int gy);
// Cached NPC slot → object ID (set from bundle on PUTACTINROOM)
// Not at $0C12-$0C15: that aliases VM_GETDIST_THING_A/B.
#define npc_slot0_obj_id (*(volatile u16*)0x1DF0)
#define npc_slot1_obj_id (*(volatile u16*)0x1DF2)

// Actor→object lookup (obj_class.s assembly)
// Input: actor_id. Output: aol_obj_id, aol_walk_x, aol_walk_y.
extern u16 aol_obj_id;
extern u16 aol_walk_x;
extern u8  aol_walk_y;
extern void __fastcall__ actor_obj_lookup(u8 actor_id);

// $A000-$BFFF read as BASIC ROM. If an IRQ fires in that window, any
// variable in the DATA segment can be transiently corrupted. NPC positions
// are only written on room change (not every frame), so corruption persists.
// See also: npc_slot0_actor ($02D8), vm_npc0_walk_active ($02D6) etc.
// So they live in fixed low RAM at $0C00, outside the DATA segment.
#define npc1_x          (*(volatile int*)0x0C00)
#define npc1_y          (*(volatile int*)0x0C02)
#define npc2_x          (*(volatile int*)0x0C04)
#define npc2_y          (*(volatile int*)0x0C06)

// Ego position / walk state (game.c)
extern int actor_x;
extern int actor_y;
extern u8 walking;

// Re-path NPC walkers before an ego walk starts (npc_walk.s)
void ego_walk_kick_npcs(void);

#endif /* SCENE_CLICK_H */
