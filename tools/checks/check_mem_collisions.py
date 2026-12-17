#!/usr/bin/env python3
"""
SCUMM64 Memory Collision Detector

Comprehensive memory safety checker for the SCUMM64 C64 port.

Features:
  1. Manual allocation table with overlap detection + intentional overlap whitelist
  2. Auto-scan #define addresses from .h/.c files and = $XXXX from .s files
  3. Same-address alias detection — filters out benign .h/.s mirrors, flags real collisions
  4. Cross-reference: #defines not covered by allocation table
  5. Inline volatile address scan (*(volatile u8*)0xXXXX in .c files)
     - Only shows NOT-IN-TABLE addresses by default (--verbose for all)
  6. cc65 linker map (game.map) BSS boundary + segment usage check
  7. Unclaimed-byte finder for critical RAM regions: the allocation table
     plus every symbol (#define, .s/.inc equate, inline C address)
  8. Inline address overlap detection — finds .c addresses that collide with
     each other without allocation table coverage

Usage: python3 tools/checks/check_mem_collisions.py [--verbose]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import re
import sys
import os
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional

# ============================================================================
# Known memory allocations — authoritative map
# Each entry: (start, end_exclusive, name, source_file)
# ============================================================================

ALLOCATIONS = [
    # --- Zero Page ---
    (0x0002, 0x001C, "ZP cc65 runtime", "c64_4000.cfg"),
    (0x0022, 0x0026, "ZP name_copy helper (BASIC workspace)", "docs/cc65-gotchas.md"),
    # zx0's working area is $50-$57 (util/dzx0.s `ZP = $50`) and the KERNAL
    # owns $0090 upward during save/load, so the genuinely-safe ZP windows are
    # $0027-$004F and $0058-$008F.  NEITHER was in this table before
    # 2026-09-20 — it listed $0027-$00EF as one free block, which is how $50-$57
    # read as available.  id_lo[] takes the second window; marker-tested across
    # a room change AND a save/load before the code was written.
    (0x0050, 0x0058, "zx0 decompressor working area (util/dzx0.s ZP=$50)", "util/dzx0.s + rom/romcall_asm.s"),
    (0x0058, 0x0080, "EXT2 id_lo[40] (40 B, zero page; split from the u16 id[] at $1C40 2026-09-20)", "gfx/conv_set_state.s + game/obj_state_val.s + game/objimg_dirty.s + gfx/objimg_draw.s + gfx/conv_drawfamily.s"),
    # $0090-$00EF is the KERNAL's own zero page — STATUS/VERCK at $90/$93, the
    # IEC block $94-$A5, EAL/EAH $AE/$AF, the filename block $B7-$BC, STAL
    # $C1/$C2, and the screen editor above that.  SCUMM64 reaches all of it every
    # time saveload.s opens the KERNAL window at $01=$36.  It was NOT in this
    # table before 2026-09-20, which meant ZP read as one free block from $0027
    # to $00EF — 201 bytes, of which barely a third is usable.  Registering
    # the hostile part is the only thing that makes the free part trustworthy.
    (0x0090, 0x00F0, "KERNAL zero page (STATUS/IEC/filename/screen-editor) — clobbered by every saveload KERNAL excursion", "KERNAL; game/saveload.s"),
    (0x00F0, 0x0100, "ZP cc65 regbank/ptr1-ptr4", "docs/cc65-gotchas.md"),
    (0x00F7, 0x00F9, "ZP_PTR (vm_fetch/verb_dispatch)", "vm/vm_fetch.s"),

    # --- Stack ---
    (0x0100, 0x0200, "6502 hardware stack", "hardware"),

    # --- $0180-$01FF: free (was Mask loader stub until 2026-06-01) ---
    # The 67-byte mask loader stub was moved OUT of the stack page to $18AE.
    # At $0180 it collided with the 6502 stack during deep cutscenes (foyer
    # fight, SP~$86) → wild jump into bitmap RAM.  See gfx/mask_sprite.s.

    # --- $0200-$02FF: ROM trampoline + misc state ---
    (0x0200, 0x021F, "ROM call trampoline (31 bytes, SEI/CLI)", "rom/romcall.c"),
    (0x021F, 0x0235, "Walkbox snap/crossing temps", "gfx/walkbox_asm.s"),
    (0x0235, 0x0238, "Walk target params (x_lo, x_hi, y)", "game/game.c"),
    (0x0238, 0x023A, "Sprite MSB temp (cursor/NPCs)", "game/game.c"),
    (0x023A, 0x025A, "VM local vars slots 0-3 (32 bytes)", "vm/vm_fetch.s"),
    (0x025A, 0x0265, "Camera state (target_x, panning, min/max_x, etc.)", "vm_rom_asm.s"),
    (0x0265, 0x026C, "VM msg_off per slot 0-3 (lo/hi pairs)", "vm/vm_slot_helpers.s"),
    (0x026C, 0x026D, "VM_GSCRIPT_BANK", "vm/vm_slot_helpers.s"),
    (0x026D, 0x026F, "BUF_ORIGIN (micro-buffer origin)", "vm/vm_fetch.s"),
    (0x026F, 0x0270, "VM_GSCRIPT_INDEX_BANK", "vm/vm_rom.c"),
    (0x0270, 0x0275, "NAME_PARAM_ADDR: name-copy helper params (src, dst, count)", "rom/romcall_asm.s"),
    (0x0275, 0x0276, "name_helper_installed flag", "rom/romcall.c"),
    (0x0276, 0x0281, "BOX_FLAGS (legacy 11 bytes, see $1FD0)", "gfx/walkbox_asm.s"),
    # Scroll wide-column RAM-helper parameters: bitmap col offset (lo/hi),
    # screen col, and HELPER_ROWS (18 normal / 25 wide+fullscreen).  Lives in
    # name_helper's vacated turf; well below the KERNAL kbd vector at $028F.
    (0x0283, 0x0285, "scroll wide-col helper: HELPER_SCR_COL + HELPER_ROWS", "gfx/scroll_rom.s"),
    # $0281-$02C0 was name_helper code (relocated 2026-05-11 to $1420 to
    # clear KERNAL's keyboard-decode vector at $028F-$0290).  See entry
    # under "Bundle RAM tail / overflow slack" below.
    # $028F-$0291 is now reserved for KERNAL: $028F-$0290 is the indirect
    # JMP target for SCNKEY ($EB48 stock value); $0291 is shift mode.
    # Anything we place inside this 3-byte range silently breaks every
    # KERNAL-keyboard feature (PEEK($C5), $C6 keybuf, $0277 ASCII, shift
    # state).  Listed so future allocators get a hit instead of repeating
    # a past silent-collision debugging session.
    (0x028F, 0x0292, "KERNAL kbd-decode vector + shift mode (RESERVED)", "rom/romcall_asm.s comment"),
    # Bank-aware install_rom_blob trampoline installed by install_trampoline at
    # boot.  Bank 18 room-load code JSRs $0292 because the equivalent helper
    # can't live inside Bank 18 ROML (mid-copy bank switch to Bank 3 would
    # unmap the caller's own code).
    (0x0292, 0x02AB, "install_rom_blob_keep_cart trampoline (25 bytes)", "rom/romcall_asm.s"),
    # Wraps jsr $0300 with cart-on-Bank-18 restore. Required because the
    # rom_copier and fullscreen_loader blobs end with cart-off — Bank 18
    # callers would land in unmapped RAM on return without this wrapper.
    # 20 bytes ($02AB-$02BE).  Earlier entries here listed 18 bytes; the +2
    # came from a `STA $FB` at $02B3 added to prevent the rom_copier $FB
    # cascade — see comment in romcall_asm.s near rom_blob_call_restore_data.
    (0x02AB, 0x02BF, "rom_blob_call_restore trampoline (20 bytes)", "rom/romcall_asm.s"),
    # $02BF-$02C3 are VM_DRAWOBJ params (conv_drawobj.s). The dog driver's
    # anim_room_active ($02BF) + A_LROOM ($02C2) time-share them as untracked
    # C-defines — exactly as the shipped fixed dog driver did (benign: the mansion
    # has no concurrent drawObject). The per-frame counters that also lived here
    # moved into an anim-arena record (game/anim_arena.s); the arena's own
    # WALK_MASK lives in arena slack at $CBA0, not here.
    (0x02BF, 0x02C4, "DRAW_OBJECT params (obj_lo/hi, x_lo/hi, y)", "gfx/conv_drawobj.s + vm/vm_rom.c"),
    (0x02C4, 0x02D4, "Actor talk colors (16 actors)", "game/game.c"),
    (0x02D4, 0x02D5, "VM_CUTSCENE_OUTER_ARG (outermost cutscene arg for the end script)", "rom/romcall.h + vm/vm_rom.c"),
    (0x02D5, 0x02D6, "VM_MSG_ACTOR", "rom/romcall.h"),
    (0x02D6, 0x02D8, "NPC walk active flags (npc0, npc1)", "rom/romcall.h"),
    (0x02D8, 0x02DA, "NPC slot actors (slot0, slot1)", "rom/romcall.h"),
    (0x02DA, 0x02EC, "Dialogue state (DLG_STATE_BASE, 18 bytes)", "game/dialogue.h"),
    (0x02EC, 0x02ED, "VM_CUTSCENE_SLOT", "vm/vm_tick_phase1.s"),
    (0x02ED, 0x02F0, "PUTACT scratch (x_lo, x_hi, y)", "rom/romcall.h"),
    (0x02F0, 0x02F4, "VM SETSTATE comm ($02F0-$02F3)", "rom/romcall.h"),
    (0x02F4, 0x02F7, "VM GETSTATE comm ($02F4-$02F6)", "rom/romcall.h"),
    (0x02F7, 0x02FB, "VM GETACTOR comm ($02F7-$02FA)", "rom/romcall.h"),
    (0x02FB, 0x02FD, "VM GETINVCOUNT ($02FB-$02FC)", "rom/romcall.h"),
    (0x02FD, 0x0300, "VM FINDINV ($02FD-$02FF)", "rom/romcall.h"),
    (0x0300, 0x0304, "VM_PENDING_SETOBJNAME + obj data", "rom/romcall.h"),
    (0x1DA0, 0x1DA8, "VM msg_off per slot 0-3 (relocated)", "rom/romcall.h"),
    (0x1DA8, 0x1DAC, "DLG_SOURCE + saved_msg_id (relocated)", "rom/romcall.h"),
    (0x1DAF, 0x1DB0, "NEST_DEPTH (current nest depth, 0..2)", "rom/romcall.h"),
    (0x1DB0, 0x1DC0, "INDEXED_ARRAY_249 (verb slot mapping)", "rom/romcall.h"),
    (0x1DC0, 0x1DD0, "INDEXED_ARRAY_33152 (dialogue choice tracking)", "rom/romcall.h"),
    (0x1DD0, 0x1DE0, "INDEXED_ARRAY_32773 (per-actor walk state)", "rom/romcall.h"),
    # $1DE0-$1DEF — VM nested-script execution frames (post-collision
    # relocation 2026-04-29). 2 frames × 8 bytes.  Not lower: $1DC0-$1DDF are
    # read by converted scripts through LDA_INDEXED (invisible in the IR), and
    # nest frames there overwrote actor walk state and broke SC_002's verbs.
    (0x1DE0, 0x1DF0, "NEST_FRAME_BASE (4 frames × 4 bytes)", "rom/romcall.h"),
    # NPC_SLOT{0,1}_OBJ (4 bytes) — relocated from $0C12-$0C15 which
    # aliased VM_GETDIST_THING_A/B. GETDIST was silently clobbering the
    # NPC→obj_id map every time a distance was queried.
    (0x1DF0, 0x1DF4, "NPC_SLOT0/1_OBJ_LO/HI (4 bytes)", "game/drain_putact.s"),
    # obj_state[MAX_OBJECTS] PINNED here (was floating BSS at $1E80 — a BSS
    # shift desynced vm_tick_phase1.s's OBJ_STATE_OWNER hardcode and getOwner
    # read obj_state[N-1].owner).
    # vm_tick_phase1.s OBJ_STATE_OWNER = $1DF5 — keep in sync.
    # Object-model migration 2026-07-26: unified 2-B/slot whole-game table,
    # grew 120 → 472 B (consumed the old EXT_STATE $1E6C + reserved BSSRAM
    # $1ED1 regions).  Entries 0..19 are dead (lowest real object id = 20) and
    # still host the MUG_DYN_CLASS ($1DF7-$1E00) overlay (relocated to OBJ_AUX
    # in phase 4).  $1DF4 + 236*2 = $1FCC.
    (0x1DF4, 0x1FCC, "obj_state[MAX_OBJECTS] (472 B, stride 2 {state,owner}, OBJ_CORE segment, linker-pinned; $1DF7-$1E00 = MUG_DYN_CLASS overlay)", "c64_4000.cfg + game/objects.c + vm/vm_tick_phase1.s + game/obj_state_val.s + gfx/conv_set_state.s + game/objimg_dirty.s + gfx/objimg_draw.s"),
    # --- $E000-$FFFF: RAM under the KERNAL (MAIN-only; see c64_4000.cfg) ---
    # Access contract for EVERY row below: writes always land in RAM whatever
    # $01 says, but READS return KERNAL ROM while HIRAM is set ($01=$37 during
    # ROM calls, and observed during play).  So anything here is MAIN-only,
    # and a ROM-side/IRQ reader is a bug, not a layering preference.
    # These two rows track c64_4000.cfg exactly — update them together.
    # (They lagged the cfg by a page from 2026-08-13 to 2026-09-12: the table
    # said HITAIL $E000-$ED00 / BSS $ED00-$EFFF while the cfg had already
    # moved to $EDFF / $EE00.  Nothing validates a row against its source.)
    (0xE000, 0xFA00, "HITAIL: RODATA+DATA+HICODE run image (6.5 KB, loaded from bank 0 ROMH by util/boot0.s; MAIN-only data + evicted cold MAIN code). A VMTRACE/ORPHANTRACE build links 6 KB and puts its ring at $F800-$F9FF (vm/vmtrace.inc)", "c64_4000.cfg HITAIL"),
    # VMTRACE ring — DEBUG BUILD ONLY (`make VMTRACE=1`), but registered
    # UNCONDITIONALLY on purpose.  A row that only exists in debug builds
    # would let a normal build allocate here and then corrupt the tracer (or
    # be corrupted BY it) in exactly the build you reach for when hunting a
    # bug.  The ring is written from Bank 17 and writes to $E000-$FFFF punch
    # through to RAM regardless of $01, so an overlap here is silent.
    # Registered here: c64_4000.cfg still calls $F180-$FFF8 "free for
    # future MAIN-only fixed-address data" (true when written, stale since
    # the ring landed 2026-09-03), and this table had no row for the zone at
    # all — so both the cfg comment and the checker read as FREE.
    # BSS moved $EE00 -> $F800 on 2026-09-12 so HITAIL could take the whole
    # $E000-$EFFF range, and DLG_DYN_TEXT then moved $F000 -> $FE00 so it
    # could take $F000-$F1FF too.  ORDERING INVARIANT: BSS must stay below
    # DLG_DYN_TEXT, and c64_4000.cfg caps HIRAM at $FDFF so BSS growth into
    # it is a link error rather than a silent overwrite of dialogue text.
    # $FA00-$FA4F: per-actor chore state, carved off the bottom of HIRAM on
    # 2026-10-21 (at $F800; slid up 2 pages 2026-10-30 so HITAIL could grow).  Fixed because bank 17
    # STORES it; MAIN reads it at $01=$35.
    (0xFA00, 0xFA10, "ACTOR_TALK_START[16] actorOps TalkAnimNr start chore (Bank 17 STORES; MAIN reads; boot-seeded, load resets to default)", "rom/romcall.h"),
    (0xFA10, 0xFA20, "ACTOR_TALK_STOP[16] actorOps TalkAnimNr stop chore (Bank 17 STORES; MAIN reads; boot-seeded, load resets to default)", "rom/romcall.h"),
    (0xFA20, 0xFA30, "ACTOR_CHORE[16] last posted startAnimActor chore, $FF = none since the room change (Bank 17 STORES; game_change_room clears)", "rom/romcall.h"),
    (0xFA30, 0xFA40, "ACTOR_CHORE_SER[16] CHORE_SERIAL of that post (Bank 17 STORES; consumers compare)", "rom/romcall.h"),
    (0xFA40, 0xFA50, "ACTOR_FACING[16] pending direction command, SCUMM64 facing, $FF = none (Bank 17 STORES; MAIN applies + clears; game_change_room clears)", "rom/romcall.h"),
    (0xFA50, 0xFC65, "cc65 BSS (HIRAM region $FA50 up to the object-state bitset; MI1 $FC64 — game_limits.mk GAME_HIRAM_SIZE; MAIN-only data — reads need $01=$35 or monitor `bank ram`)", "c64_4000.cfg HIRAM"),
    # Whole-game object-state bitset (game/objbits.s, SAV_VERSION 10): fixed
    # block carved off the top of HIRAM, just below the verb label store
    # (game_limits OBJBITS_ADDR/BYTES; MI1 123 B).  MAIN reads it with $01=$35;
    # the objimg seed drops to $35 for its one read; boot_seed zeroes it.
    (0xFC65, 0xFCE0, "OBJBITS object-state bitset (123 B, MI1; game_limits OBJBITS_ADDR; saved via OBJBITS_STAGE)", "game/objbits.s + game/game_limits.inc"),
    (0xFE00, 0xFF80, "DLG_DYN_TEXT[6][64] (MAIN-only readers/writers, outside the rom_copier sweep; relocated from $F000 2026-09-12)", "rom/romcall.h"),
    (0xFF80, 0xFFA0, "ACTOR_ELEV_LO/HI[16] per-actor elevation (VM writes from Bank 17; MAIN-only reads)", "rom/romcall.h"),
    (0xFFA0, 0xFFBE, "ACTOR_POS_XLO/Y/XHI per-actor NPC position memory, actors 2..15 (MAIN-only; game/actor_pos.s)", "rom/romcall.h"),
    (0xFFBE, 0xFFBF, "VM_WALKOBJ_DIST walkActorToActor dist mailbox (OP_WALKDIST writes from Bank 17; face_actor.s reads; $FF = empty, set by apos_init)", "rom/romcall.h"),
    (0xFCE0, 0xFE00, "VERB_LABELS verb label store, 18 x 16 B (MI1, verb 60 'Hypnotize' added 2026-10-19; game_limits VERB_LABELS_ADDR = $FE00 - 16 x labels, HIRAM capped below it; Bank 17 writes VERB_TEXT_INLINE)", "game/game_limits.h"),
    (0xFFBF, 0xFFC3, "VERB_DIRTY verb-table-changed flags, one byte each (OP_VERB_OPS STORES only from Bank 17/18 — a read returns KERNAL ROM; MAIN ORs + clears + ui_verbs_changed; zeroed at boot)", "rom/romcall.h"),
    (0xFFC3, 0xFFD3, "ACTOR_COSTUME[16] per-actor costume id, 0 = room default, $FF = setCostume(0) hidden (OP actorOps Costume STORES from Bank 17; npc_masks.s/vm_queries.s read; zeroed at boot)", "rom/romcall.h"),
    (0xFFD3, 0xFFE3, "ACTOR_SPRCOL[16] per-actor Palette override, $80 | C64 colour (actorOps Palette STORES from Bank 17; sprite_rom.s reads with $01=$35; boot-seeded with ACTOR_COSTUME; GAME_ACTOR_PALETTE)", "rom/romcall.h"),
    # $FFD3-$FFF8 (38 B) free for future MAIN-only fixed-address data.
    (0xFFF9, 0x10000, "boot NMI-park RTI byte ($FFF9) + hardware NMI/IRQ RAM vectors $FFFA-$FFFF (ef_startup_cc65.s / snd_irq_install)", "util/ef_startup_cc65.s + snd/snd_irq.s"),
    # DLG_DYN_TEXT: 6 dialog-choice slots × 64 B for dynamic-text choices
    # (Stage 2 of dynamic dialog strings).  Lives in the slack region
    # between the extended engine_state_save zone ($1460-$172D) and the
    # BSS2/cc65-stack pair ($1900-$1AFF).  Outside the save zone — insult
    # fights stay in one room across the dialog, so rom_copier's wipe of
    # $0B40-$1C3F doesn't lose the text in practice.
    # DLG_DYN_TEXT relocated to $F000 2026-07-26 (high-RAM step 3); the
    # COL tables moved into its old home (step-3 chain).
    (0x172E, 0x17AE, "COL_BANK_TABLE (128 B, wide-scroll column->bank; 160->128 2026-11-08, 512-px rooms max)", "gfx/scroll_rom.s"),
    (0x17AE, 0x182E, "COL_SLOT_TABLE (128 B, wide-scroll column->slot; 160->128 2026-11-08)", "gfx/scroll_rom.s"),
    (0x182E, 0x185E, "VM local vars high-half (48 bytes, idx 4-6 all 8 slots, stride 6; moved from $3F43 2026-11-08: VSP UI base. Freed by the 160->128 column-table shrink; outside the bundle copier sweep $0C20-$141F)", "vm/vm_fetch.s"),
    (0x185E, 0x1867, "classOfIs comm (obj/count/classes/result, 9 bytes; moved from $3F73 2026-11-08)", "rom/romcall.h + rom/romcall_asm.s"),
    (0x1867, 0x1868, "classOfIs preposition-overlay delta (COI_PREP_DELTA; moved from $3F7C)", "rom/romcall_asm.s"),
    (0x1868, 0x1869, "cross-room getVerb scan-only flag (vm_queries.s/vm_rom.c; moved from $3F40)", "game/vm_queries.s + vm/vm_rom.c"),
    # Mask loader stub (76 B; 67 B until the 2026-10-15 shadow-first flips)
    # relocated here 2026-06-01 from $0180 (was in
    # the 6502 stack page; deep cutscenes stomped it).  Copied fresh on every
    # mask load, so the rom_copier wipe of $0B40-$1C3F between room loads is
    # harmless.  See gfx/mask_sprite.s LOCATION HISTORY.
    # BOX_FLAGS: $1FD0 -> $1BE0 (2026-09-16) -> $186E (2026-09-19, page $1C
    # cleared for VM_SCRIPT_WINDOW).  $186E-$18AD is the 64-byte slack between
    # COL_SLOT_TABLE ($17CE-$186D) and the mask loader stub ($18AE) left by
    # DLG_DYN_TEXT's move to $FE00 — an exact fit, non-swept.
    (0x186E, 0x18AE, "BOX_FLAGS (64 B, bit7=locked; relocated from $1BE0 2026-09-19)", "gfx/walkbox_asm.s"),
    (0x18AE, 0x18FA, "Mask loader stub (76 B, relocated from $0180)", "gfx/mask_sprite.s"),
    # SC_001-native boot Phase 1: per-slot cutscene-resume PC, set by
    # OP_BEGINOVERRIDE, restored by ESC handler.  16 slots × 2 bytes.
    # Relocated 2026-05-16 from $CB22 (was inside mh_copy20's mask-buffer
    # write zone — wide-room scrolls wiped the table).
    (0x1B00, 0x1B10, "CUTSCENE_PTR_LO[16] (Phase 1 ESC abort)", "vm/vm_slot_helpers.s"),
    (0x1B10, 0x1B20, "CUTSCENE_PTR_HI[16] (Phase 1 ESC abort)", "vm/vm_slot_helpers.s"),
    # Wide-room coarse-scroll column tables (160 cols each). Hardcoded in
    # scroll_rom.s; were MISSING from this map, which falsely reported
    # $1B20-$1C5F as a 320-byte free gap (it is not).
    (0x1B20, 0x1B60, "BFS_VISITED (64 B, aliased with cmf_*/bfs_temp_path)", "gfx/walkbox_asm.s"),
    (0x1B60, 0x1BA0, "BFS_PARENT (64 B)", "gfx/walkbox_asm.s"),
    (0x1BA0, 0x1BE0, "BFS_QUEUE (64 B; relocated from $0340 2026-09-16 — 64 B there would hit BMPTEXT_STR_BUF $037C)", "gfx/walkbox_asm.s"),
    # $1BE0-$1BFF is the 32 B BOX_FLAGS vacated on 2026-09-19.  SLOTPROF_OPS
    # took the first two bytes after its previous home ($1FE0)
    # turned out to be inside WS_PATH's new span.  REGISTERING IT HERE IS THE
    # POINT: that collision happened because the counter was never in this
    # table at all — only its companion SLOTPROF_TAB was — so the FREE row
    # below it was correct about everything that had been declared and wrong
    # about reality.  A debug-only tenant is still a tenant.  The remaining
    # 30 B is the intended home for VM_SCRIPT_WINDOW's origin + valid state
    # (~10 B), which must live OUTSIDE the window
    # so a zeroed origin cannot falsely claim page 0 is cached.
    (0x1BE0, 0x1BE2, "SLOTPROF_OPS (u16 whole-VM opcode counter; `make SLOTPROF=1` only — treat as permanently allocated)", "vm/slotprof.inc"),
    # 2 bytes taken 2026-09-21 by the IRQ input latch.  They had to be below
    # $D000 — the raster IRQ fires with $01 = $37 during ROM-bank calls,
    # where $E000+ reads return KERNAL ROM — and EVERY byte this table
    # reported FREE in pages $02/$03/$CF was occupied on inspection:
    # $0304/$0305 = dlg_page_up/down_verb, $0285 = VM_SETTLED_CAM_VAR2,
    # $CFDD/$CFDE = ROOM_MSG_TBL_LO/HI, $CFF0 = VM_SELF_RESTART,
    # $CFFC = FIRST_ROOM_INIT_DONE, $CFDA = scroll PREV_COARSE.  Those
    # rows are still wrong; this one is not.
    (0x1BE2, 0x1BE4, "INPUT_CLICK_PENDING + INPUT_FIRE_PREV (raster-IRQ fire latch)", "snd/snd_irq.s + game/game.c + rom/romcall.h"),
    (0x1BE4, 0x1BEE, "cursor_x/cursor_y + click x/y latch + cursor_tick frame gate & joy scratch (IRQ-stepped cursor, Phase 2)", "game/move_clamp_cursor.s + game/game.c + rom/romcall.h"),
    (0x1BEE, 0x1BF5, "EGO_BOX_STAMP: x lo/hi, y lo/hi, box, room, stepped-flag of the ego's last walker step (room 0 = none); getActorWalkBox and the scale lookup answer the walker's box while the ego is still there", "gfx/walkbox_asm.s + gfx/scroll_dispatch.s"),
    (0x1BF5, 0x1BF6, "VM_SCROLL_BUDGET: screen scrolled this pass, VM services one running script per tick (MAIN vm_msg_tick.s writes, Bank 17 _vm_run_all_slots reads)", "game/vm_msg_tick.s + vm/vm_slot_helpers.s"),
    (0x1BF6, 0x1BF9, "FREE (3 B of RAM below VM_SCRIPT_WINDOW; earmarked for the window's origin/valid state)", "gfx/walkbox_asm.s"),
    (0x1BF9, 0x1BFE, "TEXT_SLOT_DEF: slot-0 text position default (x, y, flags; saved, region 6)", "rom/romcall.h + vm/vm_slot_helpers.s + game/saveload.s"),
    # $1BFE-$1BFF: the NPC setCostume mailbox lived here until 2026-10-19 (now
    # the per-actor ACTOR_COSTUME table at $FFC3); free again.
    # --- $1C00-$1CFF: VM global-script streaming window -----------------------
    # THE reclamation of 2026-09-19.  A
    # page-aligned 256 B cache of the executing script's bytecode.  Nothing
    # below $D000 was free and page-aligned, so this page was CLEARED: EXT2
    # ($1C40-$1CB9) split to $3FA0 + $0BC7, BOX_FLAGS ($1BE0-$1C1F) to $186E,
    # the actor speed cache ($1CC0-$1CCF) to $CB46, VM_OWN_OVF ($1CD0) to
    # $CB56, WS_PATH ($1CE0-$1CFF) to $1FE0.
    # Why it satisfies the window contract:
    #   - below $D000, outside $8000-$BFFF (cart) and $E000+ (KERNAL shadow),
    #     so Bank-17 code can read it in every bank context;
    #   - page-aligned, contiguous, exclusively owned (the refill stub does
    #     STA $1C00,Y for Y=0..255 with no carry handling);
    #   - outside the save vector AND outside engine_state_save Windows 1/2/3
    #     ($1460-$172D, $1900-$19C7, $1B00-$1B1F) — it is pure cache and
    #     restoring a stale copy would be wrong;
    #   - survives a whole VM tick: no walkbox BFS, blit, objimg or name-lookup
    #     tenant remains in the page, and the rom_copier sweep that used to
    #     cover $0B40-$1C3F is DEAD (marker-tested, see
    #     gfx/walkbox_asm.s).
    # LIVE since 2026-09-20 (step B0): the 32-byte micro-buffer moved here
    # from $0334.  The destination is a LITERAL inside the $031C copy stub
    # (refill_data, rom/romcall_asm.s) and is mirrored by GSCRIPT_BUF in
    # rom/romcall.h, vm/vm_slot_helpers.s and vm/vm_tick_phase1.s - four
    # places, no cross-check possible, so change them together.
    (0x1C00, 0x1C20, "GSCRIPT_BUF / VM micro-buffer (32 B: streaming script window, gscript index entries, bundle headers; relocated from $0334 2026-09-20)", "rom/romcall_asm.s + rom/romcall.h + vm/vm_slot_helpers.s"),
    (0x1C20, 0x1CF0, "VM_SCRIPT_WINDOW reserved remainder (208 B; for the chunked residency window). An iMUSE cart keeps its player state here: snd/fmtc_state.inc", "snd/fmtc_state.inc"),
    (0x1CF0, 0x1D00, "SLOTPROF_TAB (16 x u8 per-slot service counters; `make SLOTPROF=1` only — moved from $1FD0 2026-10-17)", "vm/slotprof.inc"),
    # $1B80-$1C3F: free in-sweep transient scratch (step-3 chain leftovers)
    (0x030F, 0x031C, "VM_GSCRIPT_INDEX (13 bytes)", "rom/romcall.h"),
    # Refill stub squats in the KERNAL indirect-vector page ($0314-$0333).
    # Source template lives in LOWCODE (not RODATA, which links into $A000-$BFFF
    # and reads back as BASIC ROM / cart ROMH while it is copied) — see the
    # foyer-crash fix in rom/romcall_asm.s.
    (0x031C, 0x0334, "Refill routine (21 B, in KERNAL vector page)", "rom/romcall_asm.s"),
    # The VM micro-buffer LEFT $0334 on 2026-09-20 for $1C00 (see the
    # VM_SCRIPT_WINDOW block below).
    # What is still here: the script-start staging area ($0335-$0339,
    # row below) and bmptext_font.s's BMPTEXT_STR_BUF equate.  NOTE THE
    # (Fixed: gfx/bmptext_font.s said BMPTEXT_STR_BUF = $0334 while
    # rom/romcall_asm.s fills $037C, so _subst_impl expanded nothing -- MI2's
    # alley number printed blank in proportional talk text.  Found
    # 2026-09-20; both now say $037C, the entry below.)
    (0x0335, 0x033A, "Script-start staging area (rom_off, msg_off, script_id)", "vm/vm_slot_helpers.s"),
    # ($0320-$032C was the dead bmpactor scroll_init IRQ stub; its writer was
    # gutted 2026-07-12 and the module removed 2026-10-19.)

    # --- $0340-$03FF: Sprite mask temp / walkbox BFS / misc ---
    (0x0340, 0x03C0, "LC CANVAS + HBUF (limb compositor scratch, 128 B)", "lc/lc_bank.s"),
    (0x0340, 0x0370, "walkbox scratch / NAME_DATA_BUF / point_in_box scratch (BFS_QUEUE left for $1BA0 2026-09-16)", "gfx/walkbox_asm.s"),
    # Bundle copier installs a 60-byte copy routine (template at $0340) that
    # extends to $037B. install_bundle_copier reinstalls it on every
    # load_room_bundle call, so writing to $0340-$037B during runtime is
    # both unsafe (clobbers in-flight code) and ephemeral (next room load
    # rewrites the bytes from the template).  Listed here so the FREE GAP
    # detector below stops reporting $0370-$037B as free.
    (0x0340, 0x037C, "Bundle copier installation (60 bytes)", "game/bundle_copier.s"),
    # NOTE: $03AC-$03BF was tried as a debug trace area and found UNSAFE —
    # text-rendering buffers overflow into this region (observed "SWORD"
    # bleed-through during MI1 dialogue).  Don't reuse for trace data.
    # NOTE: $1D04-$1D0F was tried as trace area and crashed dialogue —
    # something in the SC_70 dialog-init path (probably resourceRoutines
    # cleanup) reads/writes this region.  Don't reuse for trace.
    # classOfIs comm area (relocated 2026-06-02 from $CFB2-$CFBA, which
    # aliased bmptext FONT_TMP — see romcall.h VM_CLASSOFIS_*). 9 bytes in
    # the gap between high-half local vars ($3F43-$3F72) and the $3F80
    # opcode-trace/scratch region; off-screen (render window ends $3F40),
    # outside bundle range, touched by nothing in the per-frame path.
    # ($3F7D-$3F7F remain slack; $3F7C was claimed 2026-09-14 by the
    # preposition-overlay delta, below.) The OP_FOLLOWCAM/PUTACTINROOM debug
    # trace that previously occupied this gap is gone (now uses per-actor
    # _room at $1CD1-$1CDF).
    # classOfIs comm moved to $185E 2026-11-08 (VSP: $3F40-$3F7F is displayed UI bitmap now)
    # Sentence-preposition overlay delta for the in-flight classOfIs request
    # (COI_PREP_DELTA). Call-local: latched at eval_classofis entry, spent
    # before it returns — never live across calls.
    # COI_PREP_DELTA moved to $1867 2026-11-08
    (0x037C, 0x03AC, "BMPTEXT_STR_BUF (48 bytes)", "rom/romcall_asm.s"),
    (0x0380, 0x0389, "REFILL_FROM_RAM trampoline (9 bytes, bank-safe refill)", "rom/romcall_asm.s"),
    (0x0398, 0x039B, "REFILL_PARAM_LO/HI/BANK", "rom/romcall.c"),
    (0x03C0, 0x0400, "NAME_OBJ_BUF / OBJ_NAME_BUFFER (64 bytes)", "game/objects.c"),
    (0x03D0, 0x03DE, "Walkbox BFS loop temps", "gfx/walkbox_asm.s"),
    (0x03DE, 0x03E2, "Saved actor coords", "gfx/walkbox_asm.s"),
    (0x03E2, 0x03EA, "Walkbox snap-to-reachable frontier temps", "gfx/walkbox_asm.s"),

    # --- $0400-$07FF: Screen RAM ---
    (0x0400, 0x07E8, "Screen RAM (1000 bytes)", "util/compat.h"),
    # $07E8-$07F7 is the unused screen-RAM tail; $07F8-$07FF is the VIC
    # sprite POINTER table (game.c SPRITE_PTRS).  Registered because it kept
    # reading as free: any "clear the screen" that fills four whole pages
    # from $0400 overshoots the 1000-byte screen by 24 bytes and zeroes every
    # sprite pointer (conv_vmops.c blank-screen fill; the
    # fullscreen loader blob's 4-page $C000→$0400 copy is the same shape).
    (0x07E8, 0x0800, "Screen-RAM tail + VIC sprite pointer table", "game/game.c"),

    # --- $0800-$0BFF: Sprite data ---
    (0x0800, 0x0C00, "Sprite data area (cursor + actors)", "util/compat.h"),
    # PUTACT queue relocated $09C0 → $1D10 (sprite 6 data overflowed into
    # $09C0 during NPC z-mask rendering) — see rom/romcall.h and the
    # $1D10-$1D1C entry below.
    (0x09CB, 0x09CD, "FONT_PTR (lo/hi)", "gfx/bmptext_font.s"),
    (0x09CD, 0x09D9, "MSG display state", "rom/romcall.h"),
    (0x09D9, 0x09DA, "MSG_SAVED_I (rom_bmptext_segment loop index)", "rom/romcall_asm.s"),
    (0x09DA, 0x09DC, "MSG_ANCHOR / MSG_NEXT_ANCHOR (message line anchor)", "rom/romcall.h + gfx/seg_place.s"),
    (0x09DC, 0x0A00, "SEG_LINE_BUF tail (var-digit/SUBST scratch $09DE-$09E9, MSG_GUARD_CL/CR $09EA/B, MSG_NARRATOR/latch/timer hi $09EC-$09EE)", "rom/romcall.h + gfx/bmptext_timer.s"),
    # True extents measured 2026-07-11 (were "~200 B"/"$0AD0-$0B80" sketches):
    # scroll column helper = 190 B, mask helper = 125 B starting at $0AC2
    # (119 B until 2026-10-15: the two bank flips became shadow-first so the
    # SID IRQ can interrupt the copy).
    # The mask helper's tail ($0B00-$0B3E) crosses the documented $0B00
    # helper ceiling (clear of today's $0B40 rom_copier sweep); mitigated by
    # a per-use reinstall in _mask_load_wide_impl (install_mask_helper).
    (0x0A00, 0x0AC1, "Scroll RAM helper (190 B; 193 B with GAME_LIGHTS, asserted below LIGHTS_MASK)", "gfx/scroll_rom.s"),
    (0x0AC1, 0x0AC2, "LIGHTS_MASK: per-column $FF/$00 from the lit rectangle; ANDed into the column helper's screen/colour bytes (games with game.json lights)", "rom/romcall.h + gfx/scroll_rom.s"),
    (0x0B3A, 0x0B40, "Lights: FL_COLONLY (Bank 8 flag) + FL_TMP (objimg_draw scratch) + lit rectangle FL_WC0/WC1/R0/R1 (world cols x rows); past MW_END $0B33, below the $0B40 sweep", "rom/romcall.h + game/lights.s + gfx/scroll_rom.s + gfx/objimg_draw.s"),
    (0x0AC2, 0x0B00, "Wide-mask loader RAM helper (59 B strided copy installed from Bank 18 on first use, asserted < $0B00)", "gfx/mask_wide_rom.s"),
    (0x0B00, 0x0B20, "Lights row-copy RAM stub FL_STUB (16 B; games with game.json lights)", "gfx/scroll_rom.s"),
    (0x0B20, 0x0B3A, "Wide-mask loader state MW_VARS $0B20-$0B33 (lights state follows at $0B3A); asserts keep both below the $0B40 rom_copier sweep", "gfx/mask_wide_rom.s"),
    # Limb compositor (docs/archive/design_runtime_limb_compositor.md): inputs,
    # result, limb state, scalars, ZP $B0-$BF save.  Its canvas + decimation
    # buffer reuse $0340-$03BF only inside a compositor ROM call (SEI'd;
    # nothing else runs), like the other transient users of that window.
    # One or the other (gen_game_limits.py refuses both): the painted extra
    # NPCs (GAME_XNPC) use sprite blocks 45/46, $0B40-$0BBF.
    (0x0B40, 0x0BC4, "limb compositor RAM from $0B48 (lc/lc_ram.inc), or painter B's sprite blocks 45/46 (game.json limits.extra_npc_sprites), or the full-size ego's third cell (tall_sprites, game/tall.inc: 45 TEMP, 46 shown)", "lc/lc_ram.inc + game/lc_draw.s + lc/lc_bank.s / game/npc_extra.s / game/tall.inc"),
    (0xFFE3, 0xFFF3, "LC_RING_ACT/CHORE[8] limb compositor post ring (Bank 17 + talk_line_post STORE; lc_draw.s reads)", "rom/romcall.h + lc/lc_ram.inc"),
    (0x0BC4, 0x0BC7, "faceActor mailbox (actor + target obj id)", "rom/romcall.h"),
    # EXT2 val[]/count/ovf half, relocated 2026-09-19 from $1C90-$1CB9 to clear
    # page $1C for VM_SCRIPT_WINDOW.  Split from id[] (now $3FA0) at zero code
    # cost: all four were already independent equates in every consumer.
    (0x0BC7, 0x0BF1, "EXT2 val[40] + count + ovf (42 B; relocated from $1C90 2026-09-19)", "gfx/conv_set_state.s + game/obj_state_val.s + game/objimg_dirty.s + gfx/objimg_draw.s + gfx/conv_drawfamily.s"),
    # $1D00-$1D1F: gap between the rom_copier view sweep (ends $1C3F) and
    # (2026-07-10) the Bank-17→18 call stub's new home — relocated here from
    # mid-stack $1A00; the eval-underflow diag that held this slot was
    # retired (vm_fetch.s capture code deleted; guard kept).
    # bit variables ($1D20) — survives room loads without a save window.
    (0x1D00, 0x1D10, "Bank-17->18 cart-on trampoline + canary (VM_BANK18_CALL_ADDR; relocated 2026-07-10 from mid-stack $1A00)", "rom/romcall_asm.s"),
    (0x1D10, 0x1D1D, "PUTACT queue (count + 3 entries; relocated from $09C0)", "rom/romcall.h"),
    # XROOM_SRC relocated from $0C1F 2026-07-06: the old home was inside the
    # rom_copier view sweep and read back as an arbitrary view-data byte after
    # every regular LDROOM — a nonzero leftover hijacked intro dialogue
    # routing.
    (0x1D1D, 0x1D1E, "XROOM_SRC (cross-room msg source latch)", "rom/romcall.h"),
    (0x1D20, 0x1D46, "Retired BIT_VARS block: global class-24 store CL24_VALID/VAL (2 x 19 B at $1D20); saveload region 1", "gfx/conv_class24.s"),
    # Local[7+] frames (2026-10-17, docs/archive/plan_vm_high_locals.md): the spare
    # tail of the same block, marker-tested over a part-1 replay.  Still inside
    # saveload region 1 (a load overwrites it; the slot map is not saved).
    (0x1D46, 0x1DA0, "LF frames: SCUMM Local[7..MAX_LOCAL] frame pool (90 B, LOCAL_FRAMES x LOCAL_FRAME_BYTES; saveload region 1)", "vm/vm_local_frames.inc"),

    # --- $0C00-$0C1F: NPC state + dialogue row map ---
    (0x0C00, 0x0C12, "NPC state (npc1/npc2 x,y,target,walking)", "game/game.c"),
    (0x0C12, 0x0C18, "VM_GETDIST params", "vm/vm_slot_helpers.s"),
    # $0C1F (after DLG_ROW_BASE) is unowned and must STAY empty of persistent
    # state: the rom_copier view sweep ($0B40-$1C3F) overwrites it every
    # regular LDROOM.  XROOM_SRC lived there until 2026-07-06 and was
    # poisoned by exactly that.
    (0x0C18, 0x0C1F, "DLG_ROW_BASE (row-to-option map)", "game/dialogue.h"),

    # --- $0C20+: Bundle RAM buffer ---
    # Bundle copier writes 8 pages ($0C20-$141F).  Cap was 17 ($0C20-$1D1F)
    # before streaming made the upper range available; the freed slack now
    # backs the BSS2 region ($1900-$19FF) and the cc65 software stack
    # ($1A00-$1AFF, 256 B post-2026-05-18 shrink) — see c64_4000.cfg.  Max
    # observed non-script bundle today: room 053 foyer, 1091 B (5 pages).
    (0x0C20, 0x1420, "Bundle RAM buffer (8 pages max; was 17 pre-streaming)", "game/game.c"),
    # $1420-$18FF: reclaimed slack — overflow buffer below cc65 stack.
    # Mostly empty; first ~1184 bytes of cc65 stack overflow drop into the
    # tail of this region before hitting bundle data.  name_helper sits at
    # the head ($1420-$145F, 64 B); it's reinstalled before every use so
    # an unlikely stack overflow that reaches it self-heals on the next
    # name lookup.  See rom/romcall_asm.s; it moved here from $0281
    # (overlapped KERNAL kbd-decode vector at $028F-$0290).
    (0x1420, 0x1460, "name_helper code (64 B, relocated 2026-05-11)", "rom/romcall_asm.s"),
    # SC_001 native boot Phase 3: verb_table[] populated by OP_VERB_OPS (0x7A)
    # and read by ui_draw_verbs. 5-field SOA layout × 43 slots + 2 global
    # UI-color bytes. See rom/romcall.h for the verb_id → slot mapping.
    (0x1460, 0x1539, "verb_table[] (layout v2: 4 per-game arrays, <= 215 B, + hi/dim color)", "rom/romcall.h"),
    # $1539: VM_SETSCREEN_REQ (1 byte, declared in rom/romcall.h).
    # --- $1540-$1697: F2′ VM slot 8-15 metadata block (2026-05-14) ---
    # Relocated here from $C9C8-$CB1F because that range sits inside
    # mh_copy20's scroll-mask write zone — slot 8-15 live state got
    # clobbered on every wide-room camera scroll.  Sub-layout:
    #   $1540-$1577  slot 8-15 struct array   (8 × 7  =  56 B)
    #   $1578-$15B7  slot 8-15 low locals     (8 × 8  =  64 B)
    #   $15B8-$15E7  slot 8-15 high locals    (8 × 6  =  48 B)
    #   $15E8-$15F7  slot 8-15 ROM offsets    (8 × 2  =  16 B)
    #   $15F8-$1607  slot 8-15 msg offsets    (8 × 2  =  16 B)
    #   $1608-$1687  slot 8-15 eval-save      (8 × 16 = 128 B)
    #   $1688-$1697  SCRIPT_ID_TABLE[0..15]   (16 B, full table)
    # Safety: bundle copier capped at 8 pages ends at $141F (locked, see
    # bundle_copier.s).  cc65 stack at $1A00-$1AFF (sp=$1B00, 256 B
    # post-2026-05-18 shrink) would need >777 B of overflow in a single
    # C function to reach $1697 — even larger margin than the old 512-B
    # stack offered (~521 B then).  Same risk verb_table[] accepts.
    (0x1540, 0x1698, "VM slot 8-15 metadata + SCRIPT_ID_TABLE (F2′ relocation)", "vm/vm_slot_helpers.s"),
    (0x1698, 0x1699, "VM_SLOT_FREEZE_PROOF_MASK_HI (F2′: slots 8-15 global bits)", "rom/romcall.h"),
    (0x1699, 0x16A9, "STACKPTR_SAVE (16 B, 1 per slot — F2′ relocation from $C8E4)", "vm/vm_slot_helpers.s"),
    # Dynamic-string dialog Stage 1 (2026-05-16): SCUMM string_ops loadString
    # buffer + length.  Placed
    # above the rom_copier engine-state save zone ($1460-$16A8) so it
    # doesn't need save/restore; comfortably below cc65 stack high-water.
    (0x16A9, 0x16AA, "STRING_LOAD_LEN (u8: current loadString length)", "rom/romcall.h"),
    (0x16AA, 0x170A, "STRING_LOAD_BUF (96 B: current loadString text + NUL)", "rom/romcall.h"),
    # MI1 insult-fight active-pool indexed array (Var[309 + index]).  See
    # tools/convert/scumm2mi64/util.py:_INDEXED_ARRAY_MAP for rationale.
    (0x170A, 0x172A, "INDEXED_ARRAY_309 (insult pool, 16 entries x 2 B)", "scumm2mi64/util.py"),
    # SCUMM string slot 29 backing store (insult-fight reply lookup table).
    # Carved from the upper half of the old 512-B cc65 stack region after
    # the 2026-05-18 stack shrink.  Shrunk 256 → 200 B on 2026-05-21 (the
    # $5A canary fill at bytes 200..255 was reclaimed for obj_state_ext);
    # a cc65 stack overflow now corrupts obj_state[57] rather than leaving
    # a canary signature.
    (0x1900, 0x1970, "str29_buf (112 B, STR29 segment, insult-fight reply lookup; shrunk from 194 — fixed 105-B insult table, max script offset 104)", "c64_4000.cfg + game/game.c"),
    (0x1970, 0x19A0, "PERSIST_VAL: persistent ext-state overlay values (48 B, id>=58 allowlist; inside engine_state_save Window 2; saveload region 4)", "rom/romcall.h + gfx/conv_persist.s"),
    (0x19A0, 0x19A2, "dlg_dirty + dlg_keep_scroll (deferred menu repaint / scroll carry)", "game/dialogue.h"),
    (0x19A2, 0x19A5, "dlg_src_bank/tbl_lo/tbl_hi: dialogue menu message source, pinned at DIALOGUE_BEGIN (reclaimed from str29 slack)", "game/dialogue.h + game/game.c"),
    (0x19A5, 0x19A6, "dlg_bg_saved: fullscreen dialogue background parked in $C000 (holds current_room+1)", "game/dialogue.h + game/game.c"),
    (0x19A6, 0x19AC, "dlg_row_len[6]: drawn text width per menu row (bounds the hover recolor)", "game/dialogue.h + game/conv_rom.c"),
    (0x19AC, 0x19C2, "str29-carve reserved slack (22 B, swept by Window 2)", "c64_4000.cfg BSS2 comment"),
    (0x19C2, 0x19C3, "VM_PENDING_MSG_OWNER (own-slot gate for raw pending msg; reclaimed from str29 slack)", "rom/romcall.h + vm/vm_rom.c"),
    (0x19C3, 0x19C8, "doSentence args mailbox SENT_MBX_* (verb+objA+objB, 5 B; reclaimed from str29 slack)", "rom/romcall.h + vm/vm_rom.c"),
    # cc65 software stack, grown 240 → 312 B on 2026-06-12 after the
    # instrument-proven ≥284 B overflow.
    # obj_state_ext, which lived at $19C8-$19FF, was evicted to $CB44.
    # The Bank-17→18 call stub that sat mid-span at $1A00-$1A0F was
    # relocated OUT of the stack to $1D00 on 2026-07-10 (deep frames
    # overwrote it and a dip + stub call in the same tick executed corrupted
    # bytes — the $80BB CPU-JAM family; see rom/romcall_asm.s
    # VM_BANK18_CALL_ADDR).  The whole span is plain stack again.
    (0x19C8, 0x1B00, "cc65 software stack (floor $19C8, sp=$1B00 grows down; 312 B; bottom 56 B double as the per-frame fence)", "c64_4000.cfg + game/game.c"),
    # Walkbox BFS scratch lives in bundle-RAM tail. Relocated from
    # $0370-$03CF (a walkbox regression fix) because that home collided
    # with REFILL_FROM_RAM / BMPTEXT_STR_BUF / NAME_OBJ_BUF.

    # NOTE: the row that used to sit at $1CD0 claimed ACTOR_ROOM_TABLE
    # was "STILL LIVE" there.  It was not — the table moved to $CEE6 on
    # 2026-09-09 and every consumer (game_change_room.s, drain_putact.s,
    # conv_drawfamily.s) equates it to $CEE6.  The only live byte was
    # VM_OWN_OVF ($1CD0, now $CB56).  A stale row like that hides free RAM from
    # FREE GAPS; see the header note on this table being hand-maintained.

    # --- $2000-$3FFF: Bitmap ---
    (0x2000, 0x3F80, "VIC bitmap: view rows 0-17 + UI rows 18-24", "util/compat.h"),
    (0x3F83, 0x3F88, "Room change indicators (current_room etc.)", "game/game.c"),
    # $3F88-$3F9F: cross-room message + bundle-load scratch.  $3F98 (ROM base
    # hi offset) and $3F9A (bundle ROMH page offset) are written by the
    # Bank-18 load_room_bundle body (game/roomload_rom.c, Phase C move) and
    # read by game.c (get_room_info param staging reuses $3F98 transiently;
    # cross_room_read_message reuses $3F9A-$3F9F as adder scratch).
    (0x3F88, 0x3FA0, "Bundle/message scratch ($3F98 ROM base, $3F9A ROMH page off, msg adders)", "game/game.c + game/roomload_rom.c"),
    # *** $3FA0-$3FFF IS IN ACTIVE USE DURING ROOM LOAD.  NOT FREE. ***
    # Marker-tested at 8-byte granularity across one real room
    # change: ALL TWELVE probes in $3FA0-$3FFF were written — contiguous,
    # complete coverage of 96 bytes — and they read back as CONTENT, not
    # zeros ($3FC0 -> $73, $3FE0 -> $70).  That is a staging buffer in use,
    # not a fill or an overrun.  The owning routine is not named here: the
    # watchpoint backtrace runs out through the $1D00 Bank-17->18 trampoline,
    # and $8000-$BFFF addresses past that point are BANK 18, so resolving
    # them against vm_rom.lbl produces confident-looking nonsense.  Naming it
    # needs bank 18's label file.
    #
    # WHY THIS ROW EXISTS AT ALL: the range was simply absent from this table,
    # and the VIC-bitmap row above ends at $3F40 (8000 displayed bytes of the
    # 8192-byte window).  "Not listed" plus "the VIC does not display it" read
    # as free, and EXT2 id[] was moved here on 2026-09-19 — wiping every
    # identity-object registration on room entry and shipping an empty SCUMM
    # bar.  Reverted.
    #
    # NOTE on $3F40-$3F9F: the same test shows that range PATCHY ($3F40,
    # $3F48, $3F58, $3F78 survive; others are written).  That is the declared
    # tenants being rewritten by their own owners on room change, NOT a hazard
    # underneath them.  An earlier reading of this as "a live hazard under the
    # declared tenants" was wrong — written is not clobbered.
    (0x3FA0, 0x4000, "IN USE during room load (staging buffer, 96 B, fully written every room change; owner unnamed — needs bank-18 labels)", "marker-tested 2026-09-19"),

    # --- $4000-$9FFF: Game code (cc65 output) ---
    (0x4000, 0xA000, "Game CODE+RODATA+DATA segments", "c64_4000.cfg"),
    # VMSTATE: pinned inside MAIN, hand-coded by Bank 17 (vm/vm_main_state.s
    # asserts the layout).  Moved 2026-10-19 from $C800-$C8E4, which sat in
    # the z-mask buffer.
    (0x4060, 0x407C, "VMSTATE: VM slots 4-7 structures (4 x 7 B)", "vm/vm_main_state.s"),
    (0x407C, 0x409C, "VMSTATE: VM slots 4-7 local vars low-half (32 bytes)", "vm/vm_main_state.s"),
    (0x409C, 0x40AC, "VMSTATE: VM slots 4-7 rom_off + msg_off (2 x 8 B)", "vm/vm_main_state.s"),
    (0x40AC, 0x40BC, "VMSTATE: shared eval stack (8 x 16-bit, one page)", "vm/vm_main_state.s"),
    (0x40BC, 0x413C, "VMSTATE: eval stack save (8x16 bytes, slots 0-7)", "vm/vm_main_state.s"),
    (0x413C, 0x413D, "VMSTATE: GATE_BITS (phase1 waiter-gate census)", "vm/vm_main_state.s"),
    (0x413D, 0x414D, "VMSTATE: VM_ACTOR_SPRSRC[16] per-actor main spr colour | $10 (actorOps Palette; GAME_ACTOR_PALETTE)", "vm/vm_main_state.s"),
    (0x414D, 0x415D, "VMSTATE: VM_ACTOR_CLASS[16] per-actor NeverClip/forceClip/ignoreBoxes + class 21/22 bits (OP_ACTOR_CLASS; saved, SAV_VERSION 9)", "vm/vm_main_state.s"),
    (0x415D, 0x415F, "VMSTATE: NPC_BOX[2] NPC slots' stored walkbox (Bank 8 _walk_npc_box_impl; derived, not saved)", "vm/vm_main_state.s + gfx/walkbox_asm.s"),
    (0x415F, 0x416D, "VMSTATE: NPC_BOX key (actor/room/walked[2], xy[8])", "vm/vm_main_state.s + gfx/walkbox_asm.s"),
    (0x416D, 0x416E, "VMSTATE: VM_ROOMCHG_SERIAL CHORE_SERIAL at the pending room-change request (Bank 17/18 store; game_change_room keeps newer chore posts)", "vm/vm_main_state.s + game/game_change_room.s"),
    (0x416E, 0x4171, "VMSTATE: VM_CAMERA_MOVING / _ENGAGE / _BUSY follow-camera latch, OP_FOLLOWCAM handshake, WAIT_CAMERA flag (ScummVM camera._movingToActor)", "vm/vm_main_state.s + game/game.c + game/cam_gate.s + vm/vm_tick_phase1.s"),

    # --- $A000-$BFFF: CODE+DATA tail (shadowed by ROMH during ROM calls) ---
    # Pre-2026-05-06 the cc65 software stack also lived here at $B800-$BFFF;
    # it has since been relocated to $1900-$1AFF (see entry above) because
    # cc65-stack reads while cart was on returned ROM bytes instead of RAM.
    (0xA000, 0xC000, "Game CODE+RODATA+DATA tail (shadowed by ROMH)", "c64_4000.cfg"),

    # --- $C000-$CFFF: RAM variables ---
    (0xC000, 0xC002, "Mask y_start/y_end", "gfx/mask_sprite.s"),
    (0xC002, 0xC900, "Mask buffer data (capped at 9 pages = 2302 bytes)", "gfx/mask_sprite.s"),
    # Slots 4-7 VM state, the eval stack and the slot 0-7 eval saves lived at
    # $C800-$C8E4 until 2026-10-19; now in MAIN VMSTATE ($4060, rows above).
    # BSS occupies $1DF0-$1FFF (linker-managed).  Hardcoded walkbox addresses
    # MUST be AFTER BSS end.  (WS_PATH moved up into the bundle-RAM tail at
    # $1CE0; see entry above.)
    # $1FCD-$1FCF: three bytes capped out of OBJ_CORE (c64_4000.cfg).  $1FCD was
    # the anim-chore mailbox's actor byte until 2026-10-21, when per-actor
    # tables replaced the latch; it is the global post counter now (bank 17
    # increments it, so it must be low RAM).  $1FCE is free; $1FCF is the ego
    # costume mailbox.
    (0x1FCD, 0x1FCE, "CHORE_SERIAL chore-post counter (OP_ANIMCOSTUME inc from Bank 17; MAIN reads; plan_planted_chore_sequences M1)", "rom/romcall.h + vm/vm_fetch.s"),
    (0x1FCF, 0x1FD0, "VM_EGO_COSTUME_PENDING ego setCostume mailbox", "rom/romcall.h + vm/vm_rom.c"),
    # $1FD0-$1FDF is claimed by SLOTPROF_TAB in a `make SLOTPROF=1` build only
    # (vm/slotprof.inc: per-slot service counters).  Left listed as FREE because
    # the SHIPPING build does not write it — but anything permanent taken from
    # here should start at $1FE0 so the debug counters keep working.
    # $1FD0-$1FDF is SLOTPROF_TAB in a `make SLOTPROF=1` build only
    # (vm/slotprof.inc).  Its companion counter SLOTPROF_OPS lived at $1FE0
    # until 2026-09-19 and was NEVER REGISTERED here, which is why $1FE0-$1FFF
    # read as free when page $1C was reclaimed and WS_PATH was moved into it.
    # The counter now lives at $1BE0.  Register debug allocations too.
    # 2026-10-17: SLOTPROF_TAB moved to $1CF0 and $1FD0 became LF_MAP.
    (0x1FD0, 0x1FE0, "LF_MAP: slot -> Local[7+] frame map (16 x frame lo byte, 0 = none)", "vm/vm_local_frames.inc"),
    # WS_PATH: $1FA0 -> $1CE0 (BSS corruption) -> $1FE0 (2026-09-19, page $1C
    # cleared for VM_SCRIPT_WINDOW).  The old $1FA0 failure mode is gone: cc65
    # BSS moved to $F800/HIRAM on 2026-09-12, and OBJ_CORE is pinned and ends
    # at $1FCB, so $1FE0-$1FFF is plain non-swept RAM again.
    (0x1FE0, 0x2000, "WS_PATH walk path (32 bytes; relocated from $1CE0 2026-09-19)", "gfx/walkbox_asm.s"),
    # STACKPTR_SAVE was here ($C8E4-$C8F3) but relocated to $1699 in F2′
    # (2026-05-14) — slot 8-15 entries at $C8EC-$C8F3 sat inside the
    # mask-copier write zone and corrupted on every wide-room load.
    # RAM UNDER I/O: only reachable with $01=$34 (I/O banked out, SEI).
    # The fullscreen dialogue menu parks rows 18-24 of the artwork here --
    # it used to sit at $C000-$C9D7, over the live VM state at $C800-$C8E3.
    (0xD000, 0xD9D8, "bmptext save buffer under I/O: layout 1 (fullscreen dialogue bg, bitmap+screen, to $D9D7) OR layout 0 (message bg, bitmap+screen+colour, to $D7CF) -- one owner at a time (bmptext_save hands layout 1 back first)", "gfx/bmptext_save_region.s"),
    # $C9C8-$CB20 (344 B): formerly the slot 8-15 expansion block, but
    # F2′ (2026-05-14) relocated all of it to $1540-$1697.  See
    # vm/vm_slot_helpers.s.
    #
    # CAUTION: this range is NOT free — the *entire* span $C002-$CB41 is
    # in mh_copy20's scroll-mask write zone (scroll_rom.s, clamped to 144
    # rows) AND the first 10 pages ($C000-$C9FF) are also in mask_sprite.s
    # loader_stub's write zone.  Any persistent state parked here will be
    # silently overwritten during wide-room camera scrolls.  Treat as
    # mask scratch only.  Do not re-allocate without first auditing
    # mh_copy20 and loader_stub.
    # $C9C8-$C9EF: saveload.s scratch (hdr 12 B, fname 13 B, $02A1 stash,
    # slot/mode/sum/count/index/err/req/ver/nreg/loadmode/varmb bytes)
    # time-shares the HEAD of the mask-copier scratch — only live inside a
    # single blocking disk op, which never overlaps a scroll or mask load,
    # and no save-vector region intersects them.  Overlap with the scratch
    # entry below is intentional (whitelisted in is_intentional).
    # (Range was stale at $C9EC for a while: VERTMP/NREGEFF $C9EC/$C9ED
    # predate the 2026-07-24 extension that also added LOADMODE/VARMB.)
    (0xC9C8, 0xC9F4, "saveload scratch (44 B incl. EGO_* header staging $C9F0-$C9F3, time-shares mask scratch)", "game/saveload.s"),
    (0xC9F4, 0xCA6F, "saveload scratch: OBJBITS_STAGE, the object-state bitset staging copy (123 B, MI1; live only inside one disk op, time-shares mask scratch)", "game/saveload.s"),
    (0xC9C8, 0xCB20, "Mask copier scratch (formerly slot 8-15 expansion block — F2′ relocated to $1540)", "gfx/scroll_rom.s + gfx/mask_sprite.s"),
    # $CB20/$CB21 held VM_CUTSCENE_OWNER_HI / FREEZE_TEMP_HI (the F2′ split for
    # the 16-slot expansion) until both moved to EF cart RAM $DF11/$DF12 (the
    # MI2 coffin cutscene lost its owner bit to a wide-mask load; 2026-11-07
    # for FREEZE_TEMP_HI).  They are mask write zone now, like $CB22+ below.
    # $CB22-$CB41 is inside mh_copy20's mask-buffer write zone (wide-room
    # scrolls write up to $CB41 — 144-row clamp, scroll_rom.s) and got
    # CUTSCENE_PTR wiped when it lived at $CB22 (relocated to $1DF4
    # 2026-05-16).
    # $CB42-$CB43: oversized-global-script (SC_056) msg-id high bytes — the
    # only stable slack above the mask write cap, below OBJ_AUX ($CB44).
    # $CB22-$CB41 is INSIDE mh_copy20's wide-mask write zone: the mask buffer
    # runs $C002 + 144 rows x 20 B = $CB42, so a wide room with a full-height
    # mask writes right up to $CB41.  Listed because an unlisted range reads
    # as free — see the $3FA0 regression of 2026-09-19.
    (0xCB20, 0xCB42, "wide-mask write zone tail (mask buffer runs to $CB41 on a 144-row mask) — NOT free", "gfx/scroll_rom.s mh_copy20"),
    (0xCB42, 0xCB43, "MSGID_HI_FETCH (SC_056 oversized-script msg-id hi)", "rom/romcall.h"),
    (0xCB43, 0xCB44, "DLG_MSGID_HI_BITS (SC_056 dialogue per-choice msg-id hi bits)", "rom/romcall.h"),
    # OBJ_AUX ($CB44): freed by the obj_state_ext deletion (object-model
    # migration 2026-07-26).  Hosts OBJ_DIRTY_FLAG (the objimg draw-queue arm,
    # formerly ext_state.dirty_any at $1ED0 which now falls inside the grown
    # obj_state table).  Phase 4 also relocates MUG_DYN_CLASS into this region.
    # Above the mask write cap ($CB41), below the walkbox walker backing
    # ($CB82), outside the rom_copier stomp zone.  bmpactor SAVE_BUFFER_3
    # ($CB58-$CC1F) nominally overlaps but is dead code (save_background
    # disabled; the walkbox walker backing at $CB82+ relies on the same fact).
    (0xCB44, 0xCB45, "OBJ_DIRTY_FLAG (objimg draw-queue arm; objects.h OBJ_DIRTY_FLAG_ADDR)", "objects.h + game/obj_state_val.s + gfx/conv_set_state.s + game/objimg_dirty.s"),
    # Relocated 2026-09-19 from $1CC0/$1CD0 to clear page $1C for
    # VM_SCRIPT_WINDOW.  Above the wide-mask write cap ($CB41) and below the
    # (dead) bmpactor actor-save reserve at $CB58, so this span is stable RAM
    # in every cart mode and is never swept.
    (0xCB46, 0xCB56, "Actor speed flat table (16 actors x 1B, indexed by actor_id; relocated from $1CC0 2026-09-19)", "gfx/walkbox_asm.s + gfx/actor_speed.s"),
    (0xCB56, 0xCB57, "VM_OWN_OVF (setOwner-on-unstorable-id drop counter; relocated from $1CD0 2026-09-19)", "rom/romcall.h + vm/vm_rom.c"),
    (0xCB57, 0xCB7F, "EXT2 id_hi[40] (40 B; split from the u16 id[] at $1C40 2026-09-20)", "gfx/conv_set_state.s + game/obj_state_val.s + game/objimg_dirty.s + gfx/objimg_draw.s + gfx/conv_drawfamily.s"),
    # $CB80-$CBFF: LIVE walkbox walker backing (relocated here 2026-05-04). The
    # old "bmpactor actor state / saved_cx/cy/w" rows that sat here were STALE
    # FICTION — bmpactor save_background() is disabled and ERASE_ALL/DRAW_ALL are
    # never issued (dead code). The walker save/load (walkbox_asm.s) actually owns
    # these bytes, per-frame whenever an actor walks. The future anim-arena
    # (game/anim_arena.s — NOT yet wired into the
    # build) will time-share these bytes via admission control once Slice 2 lands.
    (0xCB82, 0xCBC2, "Walkbox walker scalar backing (2 slots x 32 B)", "gfx/walkbox_asm.s"),
    (0xCBC2, 0xCC00, "Walkbox walker path backing (2 slots x 31 B)", "gfx/walkbox_asm.s"),
    (0xCC00, 0xCC1F, "Walker 2/3 path backing (31 B, GAME_XNPC games only: Loom; the dead actor save buffer 3)", "gfx/walkbox_asm.s + tools/build/gen_game_limits.py VM_XN_WSPATH"),
    (0xCC20, 0xCE20, "VM globals (256 x 16-bit = 512 bytes)", "vm/vm_fetch.s"),
    (0xCE20, 0xCEC4, "MSG_BUFFER (164 bytes)", "rom/romcall.h"),
    (0xCEC4, 0xCEE4, "Untouchable bitmask (32 bytes)", "game/obj_class.s"),
    # Only SRC_LO/SRC_HI are live; the dst/len bytes the old comment claimed
    # at $CEE6-$CEE8 moved to NAME_PARAM_ADDR ($0272-$0274) in the asm rewrite.
    (0xCEE4, 0xCEE6, "room_rom_copy RRC_SRC_LO/HI (2 bytes)", "game/room_msg.s"),

    # --- $CF00-$CFFF: ROM call params + VM state ---
    (0xCF00, 0xCF02, "ROM param_x (lo/hi)", "rom/romcall.h"),
    (0xCF02, 0xCF04, "ROM param_y (lo/hi)", "rom/romcall.h"),
    (0xCF04, 0xCF05, "ROM param_a", "rom/romcall.h"),
    (0xCF05, 0xCF06, "ROM param_b", "rom/romcall.h"),
    (0xCF06, 0xCF07, "ROM param_c / PARAM_BASE_BANK", "rom/romcall.h"),
    (0xCF07, 0xCF08, "ROM param_d (func_id)", "rom/romcall.h"),
    (0xCF08, 0xCF09, "ROM result", "rom/romcall.h"),
    (0xCF09, 0xCF0A, "Scroll result2 (coarse direction)", "rom/romcall.h"),
    (0xCF0A, 0xCF0B, "Scroll result3 (column number)", "rom/romcall.h"),
    (0xCF0B, 0xCF0C, "PARAM_BANK (scroll/mask)", "rom/romcall.h"),
    (0xCF0C, 0xCF0D, "MASK_ACTIVE", "gfx/mask_sprite.s"),
    (0xCF0D, 0xCF10, "Walkbox params a/b/result", "gfx/walkbox_asm.s"),
    (0xCF10, 0xCF12, "MASK_RING_P0 / MASK_NVALID: mask_sprite per-sprite rolling-buffer indices (Bank 4; were the dead bmpactor ACTOR_DRAW_* scratch)", "gfx/mask_sprite.s"),
    (0xCF18, 0xCF1A, "current_room_objects (ptr)", "game/objects.h"),
    (0xCF1A, 0xCF1C, "current_walkdata (ptr)", "gfx/walkbox.h"),
    (0xCF1C, 0xCF1E, "current_scale_y (ptr)", "gfx/walkbox.h"),
    (0xCF1E, 0xCF20, "current_scale_val (ptr)", "gfx/walkbox.h"),
    (0xCF20, 0xCF28, "VM_STATE scratch (8 bytes)", "rom/romcall.h"),
    (0xCF28, 0xCF30, "CHAIN_LOCALS_TMP_HH (8 bytes, high-half chain save)", "vm/vm_slot_helpers.s"),
    (0xCF30, 0xCF31, "STACK_PTR (eval stack index)", "vm/vm_fetch.s"),
    (0xCF31, 0xCF4E, "VM slots 0-3 (4x7 = 28 bytes + ACTIVE_SLOT)", "vm/vm_slot_helpers.s"),
    (0xCF4E, 0xCF50, "VM_PC (lo/hi)", "vm/vm_fetch.s"),
    (0xCF50, 0xCF51, "VM_HALTED (working halt flag)", "vm/vm_rom.c"),
    (0xCF51, 0xCF52, "VM_DELAY_COUNT_HI (delay frames hi)", "vm/vm_slot_helpers.s"),
    (0xCF52, 0xCF54, "TEMP_RESULT (lo/hi)", "vm/vm_fetch.s"),
    (0xCF54, 0xCF58, "VM scratch ($CF54-$CF57)", "vm/vm_rom.c"),
    (0xCF58, 0xCF59, "VM_YIELD_FLAG", "vm/vm_fetch.s"),
    (0xCF59, 0xCF5A, "VM_DELAY_COUNT", "vm/vm_slot_helpers.s"),
    (0xCF5A, 0xCF5B, "VM_GLOBAL_IDX", "vm/vm_fetch.s"),
    (0xCF5B, 0xCF5D, "VM_GLOBAL_VAL (lo/hi)", "vm/vm_fetch.s"),
    (0xCF5D, 0xCF5E, "VM_FETCH_OFFSET", "vm/vm_fetch.s"),
    (0xCF5E, 0xCF5F, "VM_OPCODE", "vm/vm_fetch.s"),
    (0xCF5F, 0xCF60, "VM_PARAM_MASK", "vm/vm_fetch.s"),
    (0xCF60, 0xCF6A, "VM pending room/walk comm", "rom/romcall.h"),
    (0xCF6A, 0xCF6C, "VM pending msg (type+flag)", "rom/romcall.h"),
    (0xCF6C, 0xCF6E, "ROOM_ENTRY_SCRIPT (u16)", "rom/romcall.h"),
    (0xCF6E, 0xCF70, "ROOM_EXIT_SCRIPT (u16)", "rom/romcall.h"),
    (0xCF70, 0xCF72, "ROOM_SCRIPTS_BASE (u16)", "rom/romcall.h"),
    (0xCF72, 0xCF74, "VM_SCRIPT_BASE (lo/hi)", "rom/romcall.h"),
    (0xCF74, 0xCF86, "Walk state (WS_ACTIVE..WS_FINAL_Y_HI)", "gfx/walkbox_asm.s"),
    (0xCF86, 0xCF87, "MASK_FRAME_CTR", "game/game.c"),
    (0xCF88, 0xCF8D, "VM_SENTENCE_VERB/OBJ etc.", "rom/romcall.h"),
    (0xCF8D, 0xCF90, "Dialogue cmd/choice/msg", "rom/romcall.h"),
    (0xCF90, 0xCF91, "SCRIPT_DELAY_STEP (nominal engine tick)", "game/frame_clock.s"),
    (0xCF91, 0xCF92, "VM_RR_STATE (slot budget nibble + RR cursor)", "vm/vm_slot_helpers.s"),
    (0xCF92, 0xCF93, "VM_MSG_ACTIVE", "rom/romcall.h"),
    (0xCF95, 0xCF96, "VM_PENDING_PICKUP", "rom/romcall.h"),
    (0xCF96, 0xCF99, "VM_SETOWN (pending+obj+owner)", "rom/romcall.h"),
    (0xCF99, 0xCF9A, "GETOWN_RESOLVE_TMP (per-slot getOwn scratch; $CF9A free)", "vm/vm_tick_phase1.s"),
    (0xCF9B, 0xCF9F, "VM_FINDOBJ (x_lo+x_hi+y+result)", "rom/romcall.h"),
    (0xCF9F, 0xCFA1, "VM_PENDING_CHAIN (flag+id)", "rom/romcall.h"),
    (0xCFA1, 0xCFA2, "VM_WALK_ACTIVE", "rom/romcall.h"),
    (0xCFA2, 0xCFA3, "LOADED_WALKDATA_ADDR", "gfx/bmpactor_rom.c"),
    (0xCFA3, 0xCFA5, "VM_GETVERB pending (obj_lo/hi)", "rom/romcall.h"),
    (0xCFA5, 0xCFA6, "VM_CUTSCENE_ACTIVE", "rom/romcall.h"),
    (0xCFA6, 0xCFAA, "VM_OVERRIDE (active+addr_lo/hi+skip)", "rom/romcall.h"),
    # COIWRAP, the OP_CLASSOFIS resume trampoline that used to live at
    # $CEE9-$CEF6, was retired on 2026-09-02 when MAINCALL took
    # over; this table kept reserving its bytes for a week afterwards
    # because ALLOCATIONS is hand-maintained and nothing validates an entry
    # against the source.  $CEE6-$CEF5 now holds the per-actor _room mirror.
    (0xCEE6, 0xCEF6, "Per-actor room table (current_room mirror at [0]; 15 actors at [1..15])", "rom/romcall.h + vm/vm_fetch.s + game/game_change_room.s"),
    (0xCEF6, 0xCEF7, "EGO_POSITIONED (ScummVM _egoPositioned: the entry script placed the ego)", "rom/romcall.h + game/drain_putact.s + game/game_change_room.s"),
    (0xCEF7, 0xCEFA, "VM_WALKOBJ (actor+obj_lo+obj_hi)", "rom/romcall.h"),
    (0xCEFA, 0xCEFC, "VM_LDROOM_PRESERVE_ACTORS + SAVED_EGO_ROOM", "rom/romcall.h"),  # moved off $CFFA/$CFFB (aliased VM_PRINT_AT_ROW/COLOR)
    (0xCEFC, 0xCEFE, "bmptext bad-save_cy latch + count", "gfx/bmptext.c"),  # restore-guard forensics
    (0xCEFE, 0xCEFF, "snapshot-checksum mismatch count", "game/game.c"),  # forensics ($CEFF freed when the stack-fence watermark was removed)
    (0xC632, 0xC634, "roomload snapshot checksum temps (load-local; moved from $C5ED when the stack save grew to $C4CD-$C604 + W3 to $C610)", "game/roomload_rom.c"),  # forensics
    (0xCFAA, 0xCFAE, "VM_STARTOBJ (done+obj_lo/hi+verb)", "rom/romcall.h"),
    (0xCFAE, 0xCFB1, "VM_TALKCOLOR_ACTOR ($CFAF, actorOps target); $CFAE/$CFB0 ex-mailbox, retired 2026-10-20, unverified free", "rom/romcall.h"),
    (0xCFB0, 0xCFB3, "Scroll helper bitmap offset + screen_col", "gfx/scroll_rom.s"),
    (0xCFB1, 0xCFB2, "VM_STOP_WALK_ACTOR", "rom/romcall.h"),
    (0xCFB3, 0xCFB4, "FONT_TMP (bmptext)", "gfx/bmptext_font.s"),
    (0xCFB4, 0xCFBB, "VM actor animation state", "rom/romcall.h"),
    (0xCFBB, 0xCFBF, "VM_GETVERB (obj_lo/hi+verb+result)", "rom/romcall.h"),
    (0xCFBF, 0xCFC0, "Walkbox crossing results", "gfx/walkbox_asm.s"),
    (0xCFC0, 0xCFC6, "STARTOBJ_ARG (count+args)", "rom/romcall.h"),
    (0xCFC6, 0xCFC7, "_walk_truncated flag", "gfx/walkbox_asm.s"),
    (0xCFC7, 0xCFC8, "_walk_arrived_adj flag", "gfx/walkbox_asm.s"),
    (0xCFC8, 0xCFCA, "_ego_walk_speed_x/y", "gfx/walkbox_asm.s"),
    (0xCFCA, 0xCFCD, "Walkbox crossing/BFS temps", "gfx/walkbox_asm.s"),
    (0xCFCD, 0xCFCE, "ACTIVE_WALK_SLOT (Phase 1 NPC walkbox)", "gfx/walkbox_asm.s"),
    (0xCFD0, 0xCFD2, "TEMP_CALC_ADDR", "gfx/bmpactor_rom.c"),
    (0xCFD2, 0xCFD4, "TEMP_WOFF_ADDR", "gfx/bmpactor_rom.c"),
    (0xCFD4, 0xCFD5, "CHAIN_LOCALS_TMP", "vm/vm_slot_helpers.s"),
    # Countdown armed by OP_STG writing to Global[0]; decremented (and
    # yield suppressed) by vm_check_yield. Protects the `STG V0 … consumer`
    # staging window that SCUMM scripts use for var-form opcodes.
    (0xCFD5, 0xCFD6, "NO_YIELD_GUARD", "vm/vm_fetch.s"),
    (0xCFD7, 0xCFD8, "scaled_x", "gfx/walkbox_asm.s"),
    (0xCFD6, 0xCFD7, "NEST_PENDING_CALLEE (Phase 3 nested-script)", "vm/vm_slot_helpers.s"),
    (0xCFD8, 0xCFDA, "SAVED_BUNDLE_PTR_ADDR", "gfx/bmpactor_rom.c"),
    (0xCFDB, 0xCFDC, "OP_START_SCRIPT_V nest gate (Phase 3)", "vm/vm_rom.c"),
    (0xCFDC, 0xCFDD, "Saved script_num (START/CHAIN_GLOBAL)", "vm/vm_rom.c"),
    (0xCFDF, 0xCFE0, "VM_PENDING_VERB_SCRIPT", "rom/romcall.h"),
    (0xCFE0, 0xCFE1, "INIT_BANK / MASK_BPR", "vm/vm_slot_helpers.s + gfx/scroll_rom.s"),
    (0xCFE1, 0xCFE2, "VM_OPCODE_COUNT", "vm/vm_fetch.s"),
    (0xCFE2, 0xCFE3, "PHASE1_RESULT_BITS / TEMP_N_ADDR", "vm/vm_tick_phase1.s"),
    (0xCFE3, 0xCFE4, "ROOM_SCRIPT_BANK", "vm/vm_slot_helpers.s"),
    (0xCFE4, 0xCFE6, "ROOM_SCRIPT_ROM_OFF (lo/hi)", "vm/vm_slot_helpers.s"),
    (0xCFE6, 0xCFE7, "Bundle version byte", "gfx/bmpactor_rom.c"),
    (0xCFE7, 0xCFE8, "PENDING_SENTENCE", "rom/romcall.h"),
    (0xCFE8, 0xCFE9, "TEMP_HDR_SIZE_ADDR", "gfx/bmpactor_rom.c"),
    (0xCFE9, 0xCFEA, "CACHED_OP", "vm/vm_rom.c"),
    (0xCFEA, 0xCFEC, "scroll_x (16-bit)", "rom/romcall.h"),
    (0xCFED, 0xCFEE, "scroll_enabled", "game/scene_click.h"),
    (0xCFEE, 0xCFEF, "scroll_coarse", "rom/romcall.h"),
    (0xCFEF, 0xCFF0, "scroll_fine", "rom/romcall.h"),
    (0xCFF1, 0xCFF5, "ws_dxf (4 bytes, i32 deltaXFactor)", "gfx/walkbox_asm.s"),
    (0xCFF5, 0xCFF7, "ws_xfrac (2 bytes, u16 xfrac accumulator)", "gfx/walkbox_asm.s"),
    (0xCFF7, 0xCFF8, "VM_GETDIST_OWNER", "vm/vm_slot_helpers.s"),
    (0xCFF8, 0xCFF9, "CMP_RESULT", "vm/vm_fetch.s"),
    # VM_PRINT_AT col/row/color — relocated here 2026-06-01 from $1FA0-$1FA2,
    # where they aliased cc65's bmptext_post_save_callback (BSS grew into the
    # hardcoded address; PRINT_AT then corrupted the callback → foyer crash).
    (0xCFF9, 0xCFFC, "VM_PRINT_AT col/row/color (3 B)", "rom/romcall.h"),
    (0xCFFD, 0xCFFE, "Debug sub-op store", "vm/vm_rom.c"),
    (0xCFFE, 0xD000, "VM_TRACE (trace opcode + addr)", "vm/vm_rom.c"),

    # --- $DF00-$DFFF: EasyFlash cartridge RAM -------------------------------
    # On-cart RAM: always visible while I/O is mapped, unaffected by $DE00
    # bank selects and $DE02 modes (incl. kill), and untouched by the
    # rom_copier view sweep, the bundle copier and the mask copier.  Three
    # separately-linked images address it identically (bank-3 SID driver,
    # MAIN-image IRQ stub, bank-17 VM handlers), so an overlap here has no
    # single owner to notice it — which is exactly how romcall.h's hand-kept
    # census drifted (it claimed $DF40-$DFFF free while SID had grown to
    # $DF79).  src/snd/snd_state.inc is the source of truth for the SID rows;
    # mirror any change there into this table.
    (0xDF00, 0xDF01, "EF_BANK_SHADOW ($DE00 soft shadow)", "rom/efshadow.inc"),
    (0xDF01, 0xDF02, "EF_MODE_SHADOW ($DE02 soft shadow)", "rom/efshadow.inc"),
    (0xDF02, 0xDF11, "SID engine-facing status + Format B bank/base/read vector", "snd/snd_state.inc"),
    (0xDF11, 0xDF12, "VM_CUTSCENE_OWNER_HI (slots 8-15 cutscene owners)", "vm/vm_slot_helpers.s"),
    (0xDF12, 0xDF13, "FREEZE_TEMP_HI (game_change_room SECTION B.5 freeze mask, slots 8-15; transient)", "game/game_change_room.s"),
    (0xDF13, 0xDF1A, "SID music timer accumulator/rate + SND_FETCH_VEC", "snd/snd_state.inc"),
    (0xDF1A, 0xDF33, "snd_sid_shadow (25 B, one per SID register)", "snd/snd_state.inc"),
    (0xDF33, 0xDF43, "snd_rec_buf (16 B; SFX record <= 15 B, fetch clamps)", "snd/snd_state.inc"),
    (0xDF43, 0xDF64, "Format B per-voice state (11 x 3 B)", "snd/snd_state.inc"),
    (0xDF64, 0xDF7A, "SID frame accounting, cmd/stream/SFX cursors", "snd/snd_state.inc"),
    (0xDF7A, 0xDF7B, "PUTACT_QUEUE_COUNT", "rom/romcall.h"),
    (0xDF7B, 0xDFAB, "PUTACT queue (12 entries x 4 B)", "rom/romcall.h"),
    (0xDFAB, 0xDFAD, "PUTACT drain cursor (DPQ_IDX/DPQ_END)", "game/drain_putact.s"),
    (0xDFAD, 0xDFAE, "WALK_ACTOR_ID", "gfx/walkbox_asm.s"),
    (0xDFAE, 0xDFBE, "MAINCALL_VEC[8] (MAIN entry addresses)", "rom/romcall_asm.s"),
    (0xDFBE, 0xDFEF, "MAINCALL trampoline (49 B)", "rom/romcall_asm.s"),
    # VMTRACE_INDEX — DEBUG BUILD ONLY, registered unconditionally for the
    # same reason as the ring at $F200 (see that row).  vmtrace.inc took this
    # byte BECAUSE the checker reported it free and then never registered it,
    # so it kept reading as "the one free byte in the EF page" — which is
    # exactly how a second tenant would have landed on top of the tracer's
    # write pointer.  It is the last free byte of the page either way.
    (0xDFEF, 0xDFF0, "VMTRACE_INDEX (next record, $FF = disarmed/full; DEBUG BUILD ONLY, `make VMTRACE=1`)", "vm/vmtrace.inc"),
    (0xDFF0, 0xDFFC, "SND_MBOX command ring (4 x 3 B)", "snd/snd_state.inc"),
    (0xDFFC, 0xDFFD, "SND_MBOX_HEAD", "snd/snd_state.inc"),
    (0xDFFD, 0xDFFE, "SND_MBOX_TAIL", "snd/snd_state.inc"),
    (0xDFFE, 0xDFFF, "SND_TICK_COUNT", "snd/snd_state.inc"),
    (0xDFFF, 0xE000, "SND_DIAG", "snd/snd_state.inc"),
]


# ============================================================================
# Save-vector guard — persistent state ⊆ save vector
# (docs/archive/plan_save_load_and_cart_handoff.md, work item 1)
#
# The savegame / cart-handoff system serializes exactly the SAVE_VECTOR
# regions below (plus the current_room / ego-position scalars, which the
# serializer reads by symbol).  Any RAM that holds PERSISTENT cross-room
# game state MUST fall inside one of these regions, or it silently drops
# out of savegames with no build error — the project's signature failure
# mode.
#
# When you allocate a new region for cross-room state you must either:
#   (a) place it inside an existing SAVE_VECTOR region, or
#   (b) grow SAVE_VECTOR *and* the on-cart serializer *and*
#       tools/emulator/progress_snapshot.py REGIONS (with a format-version bump)
#       together,
# and in both cases add the region to PERSISTENT_REGIONS below.
# Transient state that is rebuilt on room load is documented in the
# "audited NON-persistent" comment instead — extend that list when you
# audit a new region so the next person doesn't re-litigate it.

SAVE_VECTOR = [
    # (start, end_exclusive, name)
    (0xCC20, 0xCE20, "vars: Var[0..255] (incl. packed literal Bit[] in 140..175 + class bits 176)"),
    (0x1D20, 0x1DA0, "class-24 store (gfx/conv_class24.s) + Local[7+] frames (vm/vm_local_frames.inc) in the retired BIT_VARS block"),
    # Object-model migration 2026-07-26: unified obj_state table, 472 B
    # (2 B/slot); the split obj_state_ext region ($CB44) is gone.  Also carries
    # the MUG_DYN_CLASS overlay ($1DF7-$1E00), saved/restored harmlessly.
    (0x1DF4, 0x1FCC, "obj_state[MAX_OBJECTS] (472 B, 2 B/slot {state,owner}; incl. mug dyn-class overlay $1DF7-$1E00)"),
    # SAV_VERSION 5 (2026-07-26): persistent ext-state overlay values —
    # one byte per Bank-18 allowlist slot (gfx/conv_persist.s).
    (0x1970, 0x19A0, "persist_val[48]: persistent ext-state overlay (allowlist)"),
    # SAV_VERSION 6 (2026-09-16): ScummVM Actor::_room.  Was never saved, so a
    # load forgot which room every NPC was in — unrecoverable, because the map
    # rooms only restart the monkey-follow script behind a
    # `getActorRoom(2) == VAR_ROOM` gate that can never pass once the table
    # reads 0.  Entries 0/1 are rewritten by the room load after a restore.
    (0xCEE6, 0xCEF6, "actor_room[16]: per-actor _room mirror (ACTOR_ROOM_TABLE)"),
    # SAV_VERSION 7 (2026-10-15): the slot-0 text position default
    # — set by scripts once (MI1 SC_007 at boot),
    # so a load without it would lose every speech line's position.
    (0x1BF9, 0x1BFE, "TEXT_SLOT_DEF: slot-0 text position default"),
    # SAV_VERSION 8 (2026-10-20): ScummVM Actor::_talkColor.  Set once per
    # actor (often in an earlier room or on cart 1), so a load or a cart seam
    # without it turned every such NPC white — Guybrush's colour.
    (0x02C4, 0x02D4, "actor_talk_color[16] (ACTOR_TALK_COLOR_BASE)"),
    # SAV_VERSION 9 (2026-10-22): per-actor class state (VM_ACTOR_CLASS).
    # Scripts set it once when they plant an
    # actor, often in an earlier room.
    (0x414D, 0x415D, "actor_class[16] (VM_ACTOR_CLASS)"),
    # SAV_VERSION 10 (2026-11-03): the whole-game object-state bitset
    # (game/objbits.s).  Saved through its low staging copy OBJBITS_STAGE —
    # HIRAM reads as KERNAL ROM inside the IEC window — so the serializer's
    # region points at the stage and this row names the live bits.
    (0xFC65, 0xFCE0, "obj_bits[123]: whole-game object-state bitset (OBJBITS_ADDR, via OBJBITS_STAGE)"),
]

# Anchor symbols: if one of these moves or is renamed, the save vector,
# the on-cart serializer, and progress_snapshot.py must move with it —
# the guard fails the build until they agree again.
SAVE_VECTOR_ANCHOR_SYMBOLS = [
    # (symbol, expected_addr) — from #define scan or .s equate scan
    ("GLOBALS_BASE", 0xCC20),   # vm/vm_fetch.s
    ("CL24_VALID_BASE", 0x1D20),  # rom/romcall.h + gfx/conv_class24.s
]
SAVE_VECTOR_ANCHOR_SEGMENTS = [
    # (linker segment, expected_start, expected_size) — from game.map
    # Object-model migration 2026-07-26: unified table 472 B; OBJ_EXT gone.
    ("OBJ_CORE", 0x1DF4, 0x1D8),
]

# Regions holding PERSISTENT cross-room game state.  Every byte listed
# here must fall inside SAVE_VECTOR.  Audited:
PERSISTENT_REGIONS = [
    (0xCC20, 0xCE20, "SCUMM globals Var[0..255]"),
    (0x1D20, 0x1D46, "class-24 store in the retired BIT_VARS block"),
    (0x1DF4, 0x1FCC, "obj_state (unified 2 B/slot {state,owner} x MAX_OBJECTS + mug dyn-class)"),
    (0x1BF9, 0x1BFE, "slot-0 text position default (TEXT_SLOT_DEF)"),
    (0x02C4, 0x02D4, "per-actor talk colours (ACTOR_TALK_COLOR_BASE)"),
    (0x414D, 0x415D, "per-actor class state (VM_ACTOR_CLASS)"),
    (0xFC65, 0xFCE0, "object-state bitset (OBJBITS_ADDR; EXT2 itself is per-room)"),
]

# Audited NON-persistent regions — re-derived on room load or
# room-local, deliberately NOT in the save vector:
#   $CEC4-$CEE3  untouchable mask — re-seeded from static class-24 data on
#                every room entry (obj_seed_untouchable); runtime setClass
#                on out-of-room objects is a documented no-op.
#   $1E6C-$1ECF  ext_state (ids >= 58) — room-local, cleared by
#                game_change_room.s ($1ECF count write).  Its val[47] at
#                $1E01-$1E2F rides inside the obj_state save region —
#                harmless (room-local, count cleared on room change).
#   $1CD0-$1CDF  per-actor room table — rebuilt on room load.
#   $1460-$1539  verb_table — re-registered by boot/room scripts.
#   class bits   — lowered at build time into Global[140..175]+[176] by
#                scumm2mi64 (bit_to_packed); never a standalone RAM array.


def check_save_vector(segments, defined_symbol_addrs):
    """Assert persistent-state regions ⊆ save vector + anchor integrity.

    segments: parse_game_map() result.
    defined_symbol_addrs: dict name -> addr merged from the .h/.c #define
    scan and the .s equate scan.
    Returns a list of error strings (empty = pass).
    """
    errors = []

    def covered(addr):
        return any(s <= addr < e for s, e, _ in SAVE_VECTOR)

    for ps, pe, pname in PERSISTENT_REGIONS:
        stray = [a for a in range(ps, pe) if not covered(a)]
        if stray:
            errors.append(
                f"PERSISTENT region '{pname}' (${ps:04X}-${pe-1:04X}) has "
                f"{len(stray)} byte(s) OUTSIDE the save vector "
                f"(first stray: ${stray[0]:04X}) — savegames will silently "
                f"lose this state. Grow SAVE_VECTOR + serializer + "
                f"progress_snapshot.py together.")

    for sym, expected in SAVE_VECTOR_ANCHOR_SYMBOLS:
        actual = defined_symbol_addrs.get(sym)
        if actual is None:
            errors.append(
                f"save-vector anchor symbol '{sym}' not found in source scan "
                f"— renamed or removed? Update SAVE_VECTOR_ANCHOR_SYMBOLS "
                f"and the serializer together.")
        elif actual != expected:
            errors.append(
                f"save-vector anchor '{sym}' moved: expected ${expected:04X}, "
                f"source says ${actual:04X}. The serializer and "
                f"progress_snapshot.py still capture the OLD address.")

    if segments:
        for seg, exp_start, exp_size in SAVE_VECTOR_ANCHOR_SEGMENTS:
            info = segments.get(seg)
            if info is None:
                errors.append(
                    f"save-vector linker segment '{seg}' missing from "
                    f"game.map — layout changed under the serializer.")
            elif info['start'] != exp_start or info['size'] != exp_size:
                errors.append(
                    f"save-vector segment '{seg}' moved/resized: expected "
                    f"${exp_start:04X}+{exp_size}, map says "
                    f"${info['start']:04X}+{info['size']}. Update the "
                    f"serializer, progress_snapshot.py and this guard "
                    f"together.")

    return errors


def normalize_addr(a):
    """Ensure addresses are in 16-bit range."""
    return a & 0xFFFF


def check_overlaps(allocations):
    """Find all pairs of overlapping allocations."""
    collisions = []
    n = len(allocations)
    for i in range(n):
        s1, e1, n1, f1 = allocations[i]
        s1 = normalize_addr(s1)
        e1 = normalize_addr(e1)
        for j in range(i + 1, n):
            s2, e2, n2, f2 = allocations[j]
            s2 = normalize_addr(s2)
            e2 = normalize_addr(e2)
            if s1 < e2 and s2 < e1:
                overlap_start = max(s1, s2)
                overlap_end = min(e1, e2)
                collisions.append((overlap_start, overlap_end, n1, f1, n2, f2))
    return collisions


def find_gaps(allocations, range_start, range_end):
    """Find unallocated gaps in a given range."""
    intervals = []
    for s, e, n, f in allocations:
        s = normalize_addr(s)
        e = normalize_addr(e)
        if e > range_start and s < range_end:
            intervals.append((max(s, range_start), min(e, range_end)))
    intervals.sort()
    merged = []
    for s, e in intervals:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    gaps = []
    prev = range_start
    for s, e in merged:
        if s > prev:
            gaps.append((prev, s))
        prev = max(prev, e)
    if prev < range_end:
        gaps.append((prev, range_end))
    return gaps


# ============================================================================
# Auto-scan #define addresses from header files
# ============================================================================

def scan_defines(src_dir, hi=0xD000):
    """Extract all #define NAME 0xXXXX from .h and .c files.

    Scanning .c files catches file-local address defines (e.g. vm_rom.c has
    ~218 local defines) that would otherwise be invisible to alias detection.
    Returns dict: addr -> [(name, file, line)], and name -> addr.
    """
    # Match: #define SYMBOL_NAME  0xABCD  or  #define SYMBOL_NAME  0xAB
    pattern = re.compile(r'^\s*#define\s+(\w+)\s+0x([0-9A-Fa-f]{2,4})\b')
    addr_to_names = defaultdict(list)  # addr -> [(name, file, line)]
    name_to_addr = {}

    # Prefixes that are clearly not addresses (function IDs, flags, sizes, etc.)
    skip_prefixes = ('BANK_', 'EF_', 'SLOT_', 'WAIT_',
                     'VERBOP_', 'ACTOR_FUNC_', 'MASK_FUNC_',
                     'BUNDLE_FUNC_', 'SCROLL_FUNC_', 'SCROLL8_FUNC_',
                     'WALK_FUNC_', 'VM_FUNC_', 'VM_NUM_',
                     'VM_LOCAL_COUNT', 'VM_LOCAL_SLOT_SIZE',
                     'BMPTEXT_FUNC_', 'MSG_MARKER_', 'MSG_DEFAULT_',
                     'MSG_READY', 'MSG_BUFFER_SIZE',
                     'OBJ_NAME_MAX_LEN',
                     'GSCRIPT_BUF_SIZE', 'GSCRIPT_INDEX_ENTRY_SIZE',
                     'GSCRIPT_INDEX_SIZE',
                     'EASYFLASH_',
                     # .c file patterns: opcodes, flags, magic bytes
                     'OP_', 'ROOM_FLAG_', 'ROOM_BUNDLE_MAGIC',
                     'SAVE_BUFFER_SIZE',
                     'ACTOR_')

    for root, dirs, files in os.walk(src_dir):
        if 'deprecated' in root:
            continue
        for fname in files:
            if not (fname.endswith('.h') or fname.endswith('.c')):
                continue
            fpath = os.path.join(root, fname)
            relpath = os.path.relpath(fpath, src_dir)
            try:
                with open(fpath, 'r') as f:
                    for lineno, line in enumerate(f, 1):
                        m = pattern.match(line)
                        if m:
                            name = m.group(1)
                            addr = int(m.group(2), 16)
                            # Skip non-address constants
                            if addr < 0x0100:
                                continue
                            if addr >= hi:
                                continue
                            if any(name.startswith(p) for p in skip_prefixes):
                                continue
                            addr_to_names[addr].append((name, relpath, lineno))
                            name_to_addr[name] = addr
            except (IOError, UnicodeDecodeError):
                pass

    return addr_to_names, name_to_addr


def scan_asm_addresses(src_dir):
    """Extract = $XXXX assignments from .s files. Returns dict: addr -> [(name, file, line)]."""
    pattern = re.compile(r'^(\w+)\s*=\s*\$([0-9A-Fa-f]{4})\b')
    result = defaultdict(list)

    for root, dirs, files in os.walk(src_dir):
        if 'deprecated' in root:
            continue
        for fname in files:
            if not fname.endswith('.s'):
                continue
            fpath = os.path.join(root, fname)
            relpath = os.path.relpath(fpath, src_dir)
            try:
                with open(fpath, 'r') as f:
                    for lineno, line in enumerate(f, 1):
                        stripped = line.strip()
                        if stripped.startswith(';'):
                            continue
                        m = pattern.match(stripped)
                        if m:
                            name = m.group(1)
                            addr = int(m.group(2), 16)
                            if 0x0100 <= addr < 0xD000:
                                result[addr].append((name, relpath, lineno))
            except (IOError, UnicodeDecodeError):
                pass

    return result


_ASM_EQU = re.compile(r'^\s*(\w+)\s*:?=\s*([^;]+?)\s*(?:;.*)?$')
_ASM_TERM = re.compile(r'\s*([+-]?)\s*(\$[0-9A-Fa-f]+|%[01]+|\d+|[A-Za-z_]\w*)\s*')


def _asm_eval(expr, local, glob):
    """Value of `expr` when it is a sum of hex/decimal literals and known
    symbols (same file first, then any file); None for anything else."""
    pos, total, seen = 0, 0, False
    while pos < len(expr):
        m = _ASM_TERM.match(expr, pos)
        if not m or m.end() == pos:
            return None
        sign, tok = m.group(1), m.group(2)
        if seen and not sign:
            return None                     # two terms with no operator
        if tok[0] == '$':
            v = int(tok[1:], 16)
        elif tok[0] == '%':
            v = int(tok[1:], 2)
        elif tok.isdigit():
            v = int(tok)
        elif tok in local:
            v = local[tok]
        elif tok in glob:
            v = glob[tok]
        else:
            return None
        total += -v if sign == '-' else v
        seen, pos = True, m.end()
    return total if seen else None


def scan_asm_symbols(src_dir, lo=0x0100, hi=0x10000):
    """Every address equate in .s and .inc files, with lo <= addr < hi.

    Wider than scan_asm_addresses: .inc files, indented and `:=` equates,
    2-4 digit literals, and equates computed from other symbols
    (`NAME = BASE + 3`), resolved within the file first, then across files,
    until nothing new resolves.  Returns addr -> [(name, file, line)]."""
    files = {}
    for root, dirs, fnames in os.walk(src_dir):
        if 'deprecated' in root:
            continue
        for fname in fnames:
            if fname.endswith(('.s', '.inc')) and 'listing' not in fname:
                fpath = os.path.join(root, fname)
                rel = os.path.relpath(fpath, src_dir)
                eqs = []
                try:
                    with open(fpath, 'r', errors='replace') as f:
                        for lineno, line in enumerate(f, 1):
                            if line.lstrip().startswith(';'):
                                continue
                            m = _ASM_EQU.match(line)
                            if m:
                                eqs.append((m.group(1), m.group(2), lineno))
                except IOError:
                    continue
                files[rel] = eqs
    glob, local = {}, defaultdict(dict)
    resolved = set()
    changed = True
    while changed:
        changed = False
        for rel, eqs in files.items():
            for name, expr, lineno in eqs:
                if (rel, name, lineno) in resolved:
                    continue
                v = _asm_eval(expr, local[rel], glob)
                if v is None:
                    continue
                resolved.add((rel, name, lineno))
                local[rel][name] = v
                glob.setdefault(name, v)
                changed = True
    result = defaultdict(list)
    for rel, eqs in files.items():
        for name, expr, lineno in eqs:
            if (rel, name, lineno) in resolved:
                v = local[rel][name]
                if lo <= v < hi:
                    result[v].append((name, rel, lineno))
    return result


def scan_inline_volatile(src_dir, hi=0xD000):
    """Scan .c files for address usage patterns not backed by #defines.

    Catches three patterns:
      1. *(volatile u8*)0xXXXX  — direct volatile cast
      2. PEEK(0xXXXX)           — read via macro
      3. POKE(0xXXXX, ...)      — write via macro
    """
    patterns = [
        re.compile(r'\*\(volatile\s+u8\s*\*\)\s*0x([0-9A-Fa-f]{4})\b'),
        re.compile(r'\*\(volatile\s+unsigned\s+char\s*\*\)\s*0x([0-9A-Fa-f]{4})\b'),
        re.compile(r'PEEK\(\s*0x([0-9A-Fa-f]{4})\s*\)'),
        re.compile(r'POKE\(\s*0x([0-9A-Fa-f]{4})\s*,'),
    ]
    result = defaultdict(list)  # addr -> [(file, line, context)]

    for root, dirs, files in os.walk(src_dir):
        if 'deprecated' in root:
            continue
        for fname in files:
            if not fname.endswith('.c'):
                continue
            fpath = os.path.join(root, fname)
            relpath = os.path.relpath(fpath, src_dir)
            try:
                with open(fpath, 'r') as f:
                    for lineno, line in enumerate(f, 1):
                        stripped = line.strip()
                        if stripped.startswith('//'):
                            continue
                        for pat in patterns:
                            for m in pat.finditer(line):
                                addr = int(m.group(1), 16)
                                if 0x0100 <= addr < hi:
                                    result[addr].append((relpath, lineno, stripped[:80]))
            except (IOError, UnicodeDecodeError):
                pass

    return result


# ============================================================================
# cc65 linker map parser
# ============================================================================

def parse_game_map(map_path):
    """Parse game.map to extract segment boundaries. Returns dict of segment info."""
    segments = {}
    if not os.path.exists(map_path):
        return segments

    in_segment_list = False
    with open(map_path, 'r') as f:
        for line in f:
            if 'Segment list:' in line:
                in_segment_list = True
                continue
            if in_segment_list:
                # Name                   Start     End    Size  Align
                m = re.match(r'(\w+)\s+([0-9A-Fa-f]+)\s+([0-9A-Fa-f]+)\s+([0-9A-Fa-f]+)\s+([0-9A-Fa-f]+)', line)
                if m:
                    name = m.group(1)
                    start = int(m.group(2), 16)
                    end = int(m.group(3), 16)
                    size = int(m.group(4), 16)
                    segments[name] = {'start': start, 'end': end, 'size': size}
                elif line.strip() == '' and segments:
                    break  # End of segment list
    return segments


def parse_ld65_cfg(path):
    """Parse an ld65 config: returns ({region: {'start','size'}}, {segment: region}).

    Used by the budget report so the region bounds come from the CONFIG, not
    from a hand-maintained table in this file.  That distinction is the whole
    point: the previous budget check hardcoded `stack_start = 0xC000` and went
    silently wrong the day the cc65 stack moved to $19C8 (2026-06-12), printing
    a permanent false CRITICAL for four months.  Anything derivable from the
    cfg must be derived from the cfg.
    """
    mem, seg2mem = {}, {}
    if not os.path.exists(path):
        return mem, seg2mem
    txt = re.sub(r'#[^\n]*', '', open(path, 'r').read())   # strip comments

    def block(name):
        m = re.search(name + r'\s*\{(.*?)\n\}', txt, re.S)
        return m.group(1) if m else ''

    # Weak SYMBOLS defaults, so a size given as a symbol (HITAIL's
    # __HITAIL_CAP__, overridable with ld65 -D) still resolves.  The link's
    # real value, when it differs, comes from the map (region_budgets).
    syms = {}
    for stmt in block('SYMBOLS').split(';'):
        m = re.match(r'\s*(\w+)\s*:.*value\s*=\s*\$([0-9A-Fa-f]+)', stmt, re.S)
        if m:
            syms[m.group(1)] = int(m.group(2), 16)

    for stmt in block('MEMORY').split(';'):
        m = re.match(r'\s*(\w+)\s*:(.*)', stmt, re.S)
        if not m:
            continue
        s = re.search(r'start\s*=\s*\$([0-9A-Fa-f]+)', m.group(2))
        z = re.search(r'size\s*=\s*\$([0-9A-Fa-f]+)', m.group(2))
        size = int(z.group(1), 16) if z else None
        if size is None:
            zs = re.search(r'size\s*=\s*(__\w+__)', m.group(2))
            size = syms.get(zs.group(1)) if zs else None
        if s and size is not None:
            # file = %O  => the region is a real output image with a growth
            # budget.  file = "" => a linker-enforced RESERVATION (fixed-address
            # data pinned for asm), usually sized to an exact fit; free == 0
            # there is the intent, not a problem.
            mem[m.group(1)] = {'start': int(s.group(1), 16),
                               'size': size,
                               'image': '%O' in m.group(2)}

    for stmt in block('SEGMENTS').split(';'):
        m = re.match(r'\s*(\w+)\s*:(.*)', stmt, re.S)
        if not m:
            continue
        r = re.search(r'load\s*=\s*(\w+)', m.group(2))
        if r:
            seg2mem[m.group(1)] = r.group(1)
    return mem, seg2mem


def region_budgets(cfg_path, map_path):
    """Per-region {name, start, size, used, free, holes} for one link unit.

    `used` is measured to the region's segment HIGH-WATER mark, so a region
    with a sentinel pinned at its last byte (Bank 18's PERSISTX) reports
    free=0 and surfaces its real space as a hole instead.
    """
    mem, seg2mem = parse_ld65_cfg(cfg_path)
    segs = parse_game_map(map_path)
    # The size the link actually used: a define=yes region exports
    # __<NAME>_SIZE__ into the map, which sees ld65 -D overrides the cfg
    # text cannot (HITAIL is 6.5 KB in DEBUG_STEP builds, see the Makefile).
    try:
        maptxt = open(map_path).read()
    except OSError:
        maptxt = ''
    out = []
    for rname, r in mem.items():
        if rname in ('ZP', 'ZEROPAGE', 'LOADADDR'):
            continue
        ms = re.search(r'^__%s_SIZE__\s+([0-9A-Fa-f]{6})\s' % rname, maptxt, re.M)
        if ms:
            r = dict(r, size=int(ms.group(1), 16))
        members = sorted(((n, segs[n]) for n, rr in seg2mem.items()
                          if rr == rname and n in segs and segs[n]['size'] > 0),
                         key=lambda kv: kv[1]['start'])
        if not members:
            continue
        hi = max(v['end'] for _, v in members) + 1
        holes, cursor, prev = [], r['start'], None
        for n, v in members:
            if v['start'] - cursor >= 16:
                # `prev` is what the hole sits behind.  A hole behind a 1-2 byte
                # segment is a PLACEHOLDER's growth area (Bank 18's DRAWFAM: a
                # 1-byte terminator that build_crt.py stamps the real table
                # over post-link), so it is NOT allocatable by the linker.
                holes.append((cursor, v['start'] - cursor, prev))
            cursor = max(cursor, v['end'] + 1)
            prev = (n, v['size'])
        tail = r['start'] + r['size'] - hi
        real = [h for h in holes if not (h[2] and h[2][1] <= 2)]
        out.append({'name': rname, 'start': r['start'], 'size': r['size'],
                    'end': hi - 1, 'used': hi - r['start'], 'free': tail,
                    'image': r.get('image', False), 'holes': holes,
                    # the biggest run the linker could actually place into
                    'avail': max([tail] + [h[1] for h in real]),
                    'members': [(n, v['size']) for n, v in members]})
    return sorted(out, key=lambda d: -d['size'])


# ============================================================================
# Alias classification — separate benign from suspicious
# ============================================================================

@dataclass
class AliasGroup:
    """A known intentional same-address usage.

    Each entry documents WHY two or more symbols share an address, so that
    the report can explain the contract and any future breakage is traceable.
    """
    names: set                      # Symbol names expected at the same address
    kind: str                       # "mirror", "temporal", or "sub-alloc"
    rationale: str                  # Why the alias is allowed
    guard: Optional[str] = None     # What enforces safety (for temporal overlaps)

ALIAS_GROUPS = [
    AliasGroup(
        names={"CL24_VALID_BASE", "CL24_VALID"},
        kind="mirror",
        rationale="Global class-24 store base ($1D20), romcall.h / "
                  "gfx/conv_class24.s.",
    ),
    AliasGroup(
        names={"CL24_VAL_BASE", "CL24_VAL"},
        kind="mirror",
        rationale="Global class-24 store value bitmap ($1D33), romcall.h / "
                  "gfx/conv_class24.s.",
    ),
    # -----------------------------------------------------------------------
    # Mirrors — same logical variable, different names in .h / .s / .c
    # -----------------------------------------------------------------------
    AliasGroup(
        names={"BOX_FLAGS_BASE", "BOX_FLAGS", "WALKBOX_FLAGS"},
        kind="mirror",
        rationale="Same walkbox flags base, defined in .h / .s / game_change_room.",
    ),
    AliasGroup(
        names={"TBL_LO", "PULSE_TIMER"},
        kind="temporal",
        rationale="$3F88: cross-room msg-table lo (room_msg.s, live only "
                  "inside one get_room_message call) vs cursor pulse timer "
                  "(obj_class.s, per-frame). A cross-room fetch resets the "
                  "pulse phase — cosmetic only. Pre-existing share: the C "
                  "version POKEd $3F88 raw, invisible to this scanner.",
        guard="temporal exclusion within a frame (single-threaded, no IRQ)",
    ),
    AliasGroup(
        names={"TBL_HI", "PULSE_PHASE"},
        kind="temporal",
        rationale="$3F89: cross-room msg-table hi vs cursor pulse phase — "
                  "same contract as the $3F88 pair above.",
        guard="temporal exclusion within a frame (single-threaded, no IRQ)",
    ),
    AliasGroup(
        names={"ROMBASE", "MSG_SAVED_C"},
        kind="temporal",
        rationale="$3F8C: cross-room ROM base hi (room_msg.s, live during "
                  "the fetch) vs message-segmentation stopping-char temp "
                  "(romcall_asm.s, live during display). Fetch completes "
                  "before display segments the buffer. Pre-existing share "
                  "(raw POKE in the C version).",
        guard="temporal exclusion: fetch, then display",
    ),
    AliasGroup(
        names={"SAVE_BUFFER_1", "HDR"},
        kind="temporal",
        rationale="saveload.s scratch header at $C9C8 time-shares dead "
                  "bmpactor SAVE_BUFFER_1 (save_background() disabled, "
                  "ERASE_ALL/DRAW_ALL never issued) inside the mask-copier "
                  "scratch zone; disk ops never overlap scrolls/mask loads.",
        guard="temporal exclusion: blocking disk op vs per-room mask writes",
    ),
    AliasGroup(
        names={"PUTACT_QUEUE_COUNT", "PUTACT_COUNT"},
        kind="mirror",
        rationale="Same PUTACT queue counter, .h vs .s name.",
    ),
    AliasGroup(
        names={"PUTACT_Q0_ACTOR", "PUTACT_BASE", "PUTACT_Q_BASE"},
        kind="mirror",
        rationale="Same PUTACT queue base/first-actor, .h vs .s vs drain_putact.",
    ),
    AliasGroup(
        names={"VM_SLOTS_HI_ADDR", "SLOTS_HI_BASE"},
        kind="mirror",
        rationale="Same VM slots high-byte table base.",
    ),
    AliasGroup(
        names={"VM_EVAL_STACK", "EVAL_STACK_BASE", "EVAL_STACK_BASE_SH"},
        kind="mirror",
        rationale="Same eval-stack base address.",
    ),
    AliasGroup(
        names={"VM_GLOBALS_ADDR", "GLOBALS_BASE"},
        kind="mirror",
        rationale="Same VM globals base address.",
    ),
    AliasGroup(
        names={"VM_VERB_SCRIPT_OFFSET_LO", "VERB_SCRIPT_LO"},
        kind="mirror",
        rationale="Same verb script offset low byte.",
    ),
    AliasGroup(
        names={"VM_ACTIVE_SLOT", "ACTIVE_SLOT", "ACTIVE_SLOT_ADDR"},
        kind="mirror",
        rationale="Same active-slot index, named differently per module.",
    ),
    AliasGroup(
        names={"VM_YIELD_FLAG", "VM_YIELD_FLAG_ADDR"},
        kind="mirror",
        rationale="Same yield flag, .h vs .s.",
    ),
    AliasGroup(
        names={"ROOM_SCRIPTS_BASE_LO", "ROOM_SCRIPTS", "VM_ROOM_SCRIPTS_LO",
               "ROOM_SB_LO"},
        kind="mirror",
        rationale="Same room-scripts base low byte, named differently per module.",
    ),
    AliasGroup(
        names={"VM_STOP_WALK_ACTOR", "HELPER_BMP_HI"},
        kind="temporal",
        rationale="VM_STOP_WALK_ACTOR used in game loop; HELPER_BMP_HI used "
                  "during ROM scroll helper execution.",
        guard="Scroll helper runs in 16K ROM mode; VM runs in 8K game-loop mode.",
    ),
    AliasGroup(
        names={"ASC_BASE", "ACTOR_SPEED_CACHE_BASE"},
        kind="mirror",
        rationale="The per-actor speed cache ($CB46-$CB55) under two names "
                  "(actor_speed.s / npc_walk.s / vm_fetch.s vs walkbox_asm.s).",
    ),
    AliasGroup(
        names={"MASK_BUFFER_ADDR", "MASK_BUFFER", "MASK_Y_START"},
        kind="mirror",
        rationale="Same mask buffer base address.",
    ),
    AliasGroup(
        names={"ROM_JUMP_TABLE", "ROM_ENTRY_POINT"},
        kind="mirror",
        rationale="Same ROM entry point address.",
    ),

    # -----------------------------------------------------------------------
    # ROMCALL_PARAMS — shared parameter area ($CF00-$CF08) accessed by
    # different module-local names in each .s file
    # -----------------------------------------------------------------------
    AliasGroup(
        names={"ROMCALL_PARAMS", "ROM_PARAM_X_LO", "PARAM_X_LO"},
        kind="sub-alloc",
        rationale="Shared ROM call parameter area, module-local names.",
    ),
    AliasGroup(
        names={"ROM_PARAM_X_HI", "PARAM_X_HI"},
        kind="sub-alloc",
        rationale="ROM call param_x high byte.",
    ),
    AliasGroup(
        names={"ROM_PARAM_Y_LO", "PARAM_Y_LO", "BMP_LO"},
        kind="sub-alloc",
        rationale="ROM call param_y low byte / BMP pointer low.",
    ),
    AliasGroup(
        names={"ROM_PARAM_Y_HI", "PARAM_Y_HI", "BMP_HI"},
        kind="sub-alloc",
        rationale="ROM call param_y high byte / BMP pointer high.",
    ),
    AliasGroup(
        names={"ROM_PARAM_A", "PARAM_A", "PARAM_AX_LO"},
        kind="sub-alloc",
        rationale="ROM call param_a, module-local aliases.",
    ),
    AliasGroup(
        names={"ROM_PARAM_B", "PARAM_B", "PARAM_AX_HI"},
        kind="sub-alloc",
        rationale="ROM call param_b, module-local aliases.",
    ),
    AliasGroup(
        names={"ROM_PARAM_C", "PARAM_C", "PARAM_BASE_BANK", "PARAM_AY_LO",
               "ROM_PARAM_CLR"},
        kind="sub-alloc",
        rationale="ROM call param_c / PARAM_BASE_BANK / bmptext color, module-local aliases.",
    ),
    AliasGroup(
        names={"ROM_PARAM_D", "PARAM_D", "PARAM_AY_HI", "FUNC_ID"},
        kind="sub-alloc",
        rationale="ROM call param_d / func_id, module-local aliases.",
    ),
    AliasGroup(
        names={"RESULT", "PARAM_RESULT"},
        kind="sub-alloc",
        rationale="ROM call result byte.",
    ),

    # -----------------------------------------------------------------------
    # Documented temporal overlaps — different purpose, non-concurrent use
    # -----------------------------------------------------------------------
    # NOTE: VM_WALKOBJ_* / VM_OVERRIDE_* alias groups removed.
    # The "cutscene-only vs walk-to-object" temporal-separation rationale
    # was wrong — every WALKOBJ wrote obj_hi into VM_SKIP_REQUESTED at $CFA9,
    # spuriously triggering the cutscene-skip handler with PC=(actor, obj_lo).
    # Caused the SC_117 r70→r72 cutscene runaway. Fix: WALKOBJ relocated to
    # $CEEA-$CEEC (no longer overlaps OVERRIDE/SKIP).
    AliasGroup(
        names={"VM_TALKCOLOR_VALUE", "HELPER_BMP_LO"},
        kind="temporal",
        rationale="VM_TALKCOLOR_VALUE used in game loop; HELPER_BMP_LO used "
                  "during ROM scroll helper.",
        guard="Scroll helper runs in 16K ROM mode; VM runs in 8K game-loop mode.",
    ),
    AliasGroup(
        names={"STOP_SCRIPT_ID", "INIT_BANK", "MASK_BPR"},
        kind="temporal",
        rationale="STOP_SCRIPT_ID during VM stop, INIT_BANK during slot init, "
                  "MASK_BPR during mask scroll — all non-concurrent phases.",
        guard="Each used in a distinct phase of the game loop.",
    ),
    AliasGroup(
        names={"TEMP_SCRATCH", "SCRATCH_0"},
        kind="mirror",
        rationale="Same scratch temp in VM fetch, different names.",
    ),
    AliasGroup(
        names={"TEMP_BITNUM", "SCRATCH_1"},
        kind="mirror",
        rationale="Same scratch temp in VM fetch, different names.",
    ),

    # PUTACT queue entries share addresses with bmptext font pointers
    # (sprite area sub-allocations, temporal: PUTACT during VM, font during draw)
    AliasGroup(
        names={"PUTACT_Q0_ACTOR", "BT_STR_LO"},
        kind="temporal",
        rationale="PUTACT queue in sprite area used during VM; bmptext "
                  "string pointer used during text draw.",
        guard="VM tick drains PUTACT before bmptext rendering.",
    ),
    AliasGroup(
        names={"PUTACT_Q0_X_LO", "BT_STR_HI"},
        kind="temporal",
        rationale="Same PUTACT/bmptext temporal sharing pattern.",
        guard="VM tick drains PUTACT before bmptext rendering.",
    ),
    AliasGroup(
        names={"PUTACT_Q0_X_HI", "BT_BMP_LO_ADDR"},
        kind="temporal",
        rationale="Same PUTACT/bmptext temporal sharing pattern.",
        guard="VM tick drains PUTACT before bmptext rendering.",
    ),
    AliasGroup(
        names={"PUTACT_Q0_Y", "BT_BMP_HI_ADDR"},
        kind="temporal",
        rationale="Same PUTACT/bmptext temporal sharing pattern.",
        guard="VM tick drains PUTACT before bmptext rendering.",
    ),
    AliasGroup(
        names={"PUTACT_Q2_X_HI", "FONT_PTR_LO"},
        kind="temporal",
        rationale="Same PUTACT/bmptext temporal sharing pattern.",
        guard="VM tick drains PUTACT before bmptext rendering.",
    ),
    AliasGroup(
        names={"PUTACT_Q2_Y", "FONT_PTR_HI"},
        kind="temporal",
        rationale="Same PUTACT/bmptext temporal sharing pattern.",
        guard="VM tick drains PUTACT before bmptext rendering.",
    ),
    AliasGroup(
        names={"snap_box_index", "STUB_ADDR"},
        kind="temporal",
        rationale="Walkbox snap temp vs scroll coarse stub address.",
        guard="Walkbox runs during walk; scroll stub during render.",
    ),

    # -----------------------------------------------------------------------
    # Newly whitelisted — previously in the 41 suspicious entries
    # -----------------------------------------------------------------------

    # $026E: GSCRIPT buffer origin hi vs invalidation flag
    AliasGroup(
        names={"GSCRIPT_BUF_ORIGIN_HI", "GSCRIPT_FETCH_INVAL"},
        kind="temporal",
        rationale="GSCRIPT_FETCH_INVAL sets 0xFF to invalidate buffer origin "
                  "during room transitions; VM compares it during ticks.",
        guard="game_change_room writes 0xFF; VM auto-refills on mismatch.",
    ),

    # $02DA: DLG_STATE_BASE is the block base; DLG_MODE is its first byte
    AliasGroup(
        names={"DLG_STATE_BASE", "DLG_MODE"},
        kind="sub-alloc",
        rationale="DLG_MODE is the first byte of the DLG_STATE_BASE block.",
    ),

    # $0304-$0308: VM deferred-start mailbox vs room-transition params
    AliasGroup(
        names={"VM_START_GSCRIPT_CMD", "PARAM_ROOM"},
        kind="temporal",
        rationale="PARAM_ROOM used during room transitions; "
                  "VM_START_GSCRIPT_CMD used in main loop vm_tick_phase1.",
        guard="game_change_room.s clears $0304 before rts to prevent "
              "vm_tick_phase1 from misreading it as a script-start command.",
    ),
    AliasGroup(
        names={"VM_START_GSCRIPT_ARG0", "PARAM_SX_LO"},
        kind="temporal",
        rationale="Same $0304-$0308 temporal pattern (room transition vs main loop).",
        guard="Main loop not running during room transitions.",
    ),
    AliasGroup(
        names={"VM_START_GSCRIPT_ARG1", "PARAM_SX_HI"},
        kind="temporal",
        rationale="Same $0304-$0308 temporal pattern.",
        guard="Main loop not running during room transitions.",
    ),
    AliasGroup(
        names={"VM_DLG_EGO_MSG_ID", "PARAM_SY_LO"},
        kind="temporal",
        rationale="Same $0304-$0308 temporal pattern.",
        guard="Main loop not running during room transitions.",
    ),
    AliasGroup(
        names={"VM_SENTENCE_START_CMD", "SENTENCE_START_CMD", "PARAM_SY_HI"},
        kind="temporal",
        rationale="SENTENCE_START_CMD (.h/.s mirror) vs PARAM_SY_HI "
                  "(room transition scratch).",
        guard="Main loop not running during room transitions.",
    ),

    # $0334: GSCRIPT_BUF vs BMPTEXT_STR_BUF — same 32-byte buffer
    AliasGroup(
        names={"GSCRIPT_BUF", "BMPTEXT_STR_BUF"},
        kind="temporal",
        rationale="HISTORICAL: both named $0334.  GSCRIPT_BUF moved to $1C00 "
                  "on 2026-09-20, so they no "
                  "longer share RAM.  Kept as a tombstone: the pair was "
                  "exempted as 'non-concurrent phases' for a long time, and "
                  "bmptext_font.s's copy of the BMPTEXT_STR_BUF equate still "
                  "disagrees with romcall_asm.s's $037C - see the $0334 note "
                  "in the allocation table.",
        guard="No longer overlapping (different addresses).",
    ),

    # $03C0: OBJ_NAME_BUFFER vs FMT_BUF — same 64-byte buffer
    AliasGroup(
        names={"OBJ_NAME_BUFFER", "FMT_BUF"},
        kind="mirror",
        rationale="Same name formatting buffer at $03C0, used by both "
                  "object name lookup and verb dispatch formatting.",
    ),

    # $09E7-$09E9: bmptext internal scratch (same file, different functions)
    AliasGroup(
        names={"VAR_DIG_IDX", "SUB_POS"},
        kind="temporal",
        rationale="render_var_escape() loop index vs _bmptext_subst_impl() "
                  "scan position; different functions, never concurrent.",
        guard="Sequential stages of the text rendering pipeline.",
    ),
    AliasGroup(
        names={"VAR_STARTED", "SUB_TAIL_SRC"},
        kind="temporal",
        rationale="render_var_escape() flag vs _bmptext_subst_impl() shift src.",
        guard="Sequential stages of the text rendering pipeline.",
    ),
    AliasGroup(
        names={"VAR_TMP_DIG", "SUB_TAIL_DST"},
        kind="temporal",
        rationale="render_var_escape() digit tmp vs _bmptext_subst_impl() shift dst.",
        guard="Sequential stages of the text rendering pipeline.",
    ),

    # $0C12-$0C15 was previously claimed as a mirror between VM_GETDIST
    # and NPC_SLOT{0,1}_OBJ. That was wrong — GETDIST really did clobber
    # the NPC obj_id cache on every distance query. NPC_SLOT{0,1}_OBJ
    # have been relocated to $1DF0-$1DF3.

    # $0C20: BUNDLE_RAM_BUF vs BUNDLE_RAM — same buffer base
    AliasGroup(
        names={"BUNDLE_RAM_BUF", "BUNDLE_RAM"},
        kind="mirror",
        rationale="Same bundle RAM buffer base at $0C20, different names.",
    ),

    # $1D00: BUNDLE_ROM_OFFSET vs VM_BANK18_CALL_ADDR
    AliasGroup(
        names={"BUNDLE_ROM_OFFSET", "VM_BANK18_CALL_ADDR"},
        kind="mirror",
        rationale="BUNDLE_ROM_OFFSET is a value 0x1D00 (offset of bundles "
                  "inside view banks), not a RAM address; VM_BANK18_CALL_ADDR "
                  "is the RAM home of the Bank-17->18 call stub (relocated "
                  "2026-07-10). Numeric coincidence only.",
    ),

    # $CC4C-$CC4F: VM verb object/target — .h vs .s names
    AliasGroup(
        names={"VM_VERB_OBJECT_LO", "VM_VERB_OBJ_LO"},
        kind="mirror",
        rationale="Same verb object low byte (romcall.h vs obj_class.s).",
    ),
    AliasGroup(
        names={"VM_VERB_OBJECT_HI", "VM_VERB_OBJ_HI"},
        kind="mirror",
        rationale="Same verb object high byte.",
    ),
    AliasGroup(
        names={"VM_VERB_TARGET_LO", "VM_VERB_TGT_LO"},
        kind="mirror",
        rationale="Same verb target low byte.",
    ),
    AliasGroup(
        names={"VM_VERB_TARGET_HI", "VM_VERB_TGT_HI"},
        kind="mirror",
        rationale="Same verb target high byte.",
    ),

    # $CDA2-$CDA3: VM_VAR193 vs VM_GLOBAL_193 — same global variable
    AliasGroup(
        names={"VM_VAR193_LO", "VM_GLOBAL_193_LO"},
        kind="mirror",
        rationale="Same VM global 193 low byte (romcall.h vs game_change_room.s).",
    ),
    AliasGroup(
        names={"VM_VAR193_HI", "VM_GLOBAL_193_HI"},
        kind="mirror",
        rationale="Same VM global 193 high byte.",
    ),

    # $CF09-$CF0A: ROM call result area, module-local names
    AliasGroup(
        names={"RESULT2", "SCROLL_RESULT2"},
        kind="mirror",
        rationale="Same scroll result byte at $CF09 (coarse direction), "
                  "different names per module.",
    ),
    AliasGroup(
        names={"PARAM_E", "RESULT3"},
        kind="sub-alloc",
        rationale="$CF0A used as PARAM_E for ROM calls and RESULT3 for "
                  "scroll column number; same shared parameter area.",
    ),

    # $CF56-$CF57: VM scratch temporaries, different non-concurrent phases
    AliasGroup(
        names={"PUTACT_ACTOR", "STA_VAL_LO", "FREEZE_BANK_TEMP"},
        kind="temporal",
        rationale="$CF56 used as PUTACT_ACTOR during putActor dispatch, "
                  "STA_VAL_LO during statement opcodes, FREEZE_BANK_TEMP "
                  "during room change.",
        guard="Each used in a distinct non-concurrent phase: VM opcode "
              "handlers (PUTACT/STA), room transition (FREEZE).",
    ),
    AliasGroup(
        names={"STA_VAL_HI", "FREEZE_TEMP"},
        kind="temporal",
        rationale="$CF57 statement scratch vs room-change freeze temp.",
        guard="Same lifecycle as $CF56 group.",
    ),

    # $CF71: room scripts base high byte — three module-local names
    AliasGroup(
        names={"ROOM_SCRIPTS_BASE_HI", "VM_ROOM_SCRIPTS_HI", "ROOM_SB_HI"},
        kind="mirror",
        rationale="Same room-scripts base high byte at $CF71.",
    ),

    # $CF74: walk-active flag — two names for the same flag
    AliasGroup(
        names={"WS_ACTIVE", "WALK_ACTIVE"},
        kind="mirror",
        rationale="Same walk-active flag (walkbox_asm.s vs game_change_room.s).",
    ),

    # $CFA6: VM_OVERRIDE_ACTIVE vs VM_CUTSCENE_CNT
    AliasGroup(
        names={"VM_OVERRIDE_ACTIVE", "VM_CUTSCENE_CNT"},
        kind="mirror",
        rationale="Override active byte doubles as cutscene counter; "
                  "SCUMM cutscenes work via the override mechanism, so "
                  "cutscene_cnt > 0 implies override is active.",
    ),

    # classOfIs comm area: now at $3F73-$3F7B (relocated 2026-06-02). The
    # OBJ_LO/OBJ_HI bytes used to alias HELPER_SCR_COL / FONT_TMP at
    # $CFB2/$CFB3 under a "temporal" guard — but that guard was FALSE: the
    # comm area must persist from the VM staging the request until
    # eval_classofis reads it, a window that spans a frame render. bmptext
    # (FONT_TMP) running in that window corrupted OBJ_HI/COUNT/CLASSES/RESULT
    # and silently broke GIVE-to-person for every >255 recipient. The two
    # bogus temporal suppressions have been removed along with the move so a
    # future re-collision is reported, not hidden. Mirror groups below stay
    # (same byte, two names across romcall.h / romcall_asm.s / vm_tick_phase1.s).
    AliasGroup(
        names={"VM_CLASSOFIS_OBJ_LO", "COI_OBJ_LO"},
        kind="mirror",
        rationale="Same classOfIs obj_lo byte (romcall.h vs romcall_asm.s).",
    ),
    AliasGroup(
        names={"VM_CLASSOFIS_OBJ_HI", "COI_OBJ_HI"},
        kind="mirror",
        rationale="Same classOfIs obj_hi byte (romcall.h vs romcall_asm.s).",
    ),
    AliasGroup(
        names={"VM_CLASSOFIS_COUNT", "COI_COUNT"},
        kind="mirror",
        rationale="Same classOfIs count byte (romcall.h vs romcall_asm.s).",
    ),
    AliasGroup(
        names={"VM_CLASSOFIS_CLASSES", "COI_CLASSES"},
        kind="mirror",
        rationale="Same classOfIs classes buffer base.",
    ),
    AliasGroup(
        names={"VM_CLASSOFIS_RESULT", "COI_RESULT"},
        kind="mirror",
        rationale="Same classOfIs result byte (romcall.h / vm_tick_phase1.s "
                  "vs romcall_asm.s).",
    ),

    # $CFE1: VM_OPCODE_COUNT vs MASK_OFFSET_HI
    AliasGroup(
        names={"VM_OPCODE_COUNT", "MASK_OFFSET_HI"},
        kind="temporal",
        rationale="$CFE1 used as opcode counter during VM tick, "
                  "MASK_OFFSET_HI during ROM mask scroll.",
        guard="VM runs in 8K game-loop mode; mask scroll runs in 16K ROM mode.",
    ),

    # $CFE4-$CFE5: room script ROM offset — .h vs .s names
    AliasGroup(
        names={"ROOM_SCRIPT_ROM_OFF_LO", "ROOM_SCRIPT_HI"},
        kind="mirror",
        rationale="Same room-script ROM offset bytes at $CFE4-$CFE5 "
                  "(romcall.h vs game_change_room.s naming).",
    ),
    AliasGroup(
        names={"ROOM_SCRIPT_ROM_OFF_HI", "ROOM_SCRIPT_LO"},
        kind="mirror",
        rationale="Same room-script ROM offset bytes.",
    ),

    # $CFE9: VM_CACHED_OP vs MASK_BASE_HI
    AliasGroup(
        names={"VM_CACHED_OP", "MASK_BASE_HI"},
        kind="temporal",
        rationale="$CFE9 used as cached opcode during VM tick, "
                  "MASK_BASE_HI during ROM mask scroll.",
        guard="VM runs in 8K game-loop mode; mask scroll runs in 16K ROM mode.",
    ),

    # -----------------------------------------------------------------------
    # .c-local defines — surfaced by extending scan_defines to .c files
    # -----------------------------------------------------------------------

    # $0340: BFS_QUEUE / NAME_DATA_BUF / TEMP_UPPER / EGO_TEMP_UP — shared scratch
    AliasGroup(
        names={"NAME_DATA_BUF", "TEMP_UPPER", "BFS_QUEUE", "EGO_TEMP_UP",
               "pb_corners", "CANVAS"},
        kind="temporal",
        rationale="$0340 scratch area reused: BFS_QUEUE/pb_corners during "
                  "pathfinding, NAME_DATA_BUF during name lookup, "
                  "TEMP_UPPER/EGO_TEMP_UP for the actor upper sprite cell — "
                  "load_ego_frame loads a costume frame here, then "
                  "apply_actor_mask z-masks it into the sprite; CANVAS "
                  "(lc/lc_bank.s) holds the limb compositor's cell canvas "
                  "and decimation buffer inside a compositor ROM call.",
        guard="Each runs in a distinct non-concurrent phase of the game loop.",
    ),

    # $0380: TEMP_LOWER / REFILL_FROM_RAM / EGO_TEMP_LO
    AliasGroup(
        names={"TEMP_LOWER", "REFILL_FROM_RAM", "EGO_TEMP_LO"},
        kind="temporal",
        rationale="$0380 scratch area: TEMP_LOWER/EGO_TEMP_LO for the actor "
                  "lower sprite cell (load_ego_frame -> apply_actor_mask), "
                  "REFILL_FROM_RAM during VM buffer refill.",
        guard="Room change, sprite masking and VM refill are non-concurrent.",
    ),

    # $03C0: NAME_OBJ_BUF / OBJ_NAME_BUFFER / FMT_BUF — same buffer
    AliasGroup(
        names={"NAME_OBJ_BUF", "OBJ_NAME_BUFFER", "FMT_BUF"},
        kind="mirror",
        rationale="Same 64-byte name buffer at $03C0, named differently "
                  "in romcall.c, romcall.h, and verb_dispatch.s.",
    ),

    # $0C20: BUNDLE_RAM_ADDR / BUNDLE_RAM_BUFFER / BUNDLE_RAM_BUF / BUNDLE_RAM
    AliasGroup(
        names={"BUNDLE_RAM_ADDR", "BUNDLE_RAM_BUFFER", "BUNDLE_RAM_BUF",
               "BUNDLE_RAM"},
        kind="mirror",
        rationale="Same bundle RAM buffer base at $0C20, named differently "
                  "per module (objects.c, game.c, game_change_room.s, obj_class.s).",
    ),

    # $3F90: ROOM_INFO_RESULT / DPQ_FULL_MODE
    AliasGroup(
        names={"ROOM_INFO_RESULT", "DPQ_FULL_MODE"},
        kind="temporal",
        rationale="$3F90 used as ROOM_INFO_RESULT during room info lookup, "
                  "DPQ_FULL_MODE during drain_putact fullscreen check.",
        guard="Room info lookup runs during room load; drain_putact runs "
              "during game loop rendering.",
    ),

    # $8000: ROM_JUMP_TABLE / ROM_ENTRY_POINT / EFLASH_ROM
    AliasGroup(
        names={"ROM_JUMP_TABLE", "ROM_ENTRY_POINT", "EFLASH_ROM"},
        kind="mirror",
        rationale="Same EasyFlash ROML base address $8000.",
    ),

    # $C000: mask buffer / save buffer / fullscreen screen addr
    AliasGroup(
        names={"MASK_BUFFER_ADDR", "SAVE_BUFFER_ADDR", "FULLSCREEN_SCREEN_ADDR",
               "MASK_BUFFER", "MASK_Y_START"},
        kind="temporal",
        rationale="$C000 reused: mask buffer during gameplay, bmptext save "
                  "buffer during text draw, fullscreen screen data during "
                  "fullscreen rooms.",
        guard="Mutually exclusive room modes; mask buffer cleared on room change.",
    ),

    # $C900: SAVE_BUFFER_BASE / SAVE_BUFFER_0 / SAVE_BUFFER
    AliasGroup(
        names={"SAVE_BUFFER_BASE", "SAVE_BUFFER_0", "SAVE_BUFFER"},
        kind="sub-alloc",
        rationale="SAVE_BUFFER_0 is the first entry of SAVE_BUFFER_BASE; "
                  "SAVE_BUFFER in fastcopy.s is the same buffer.",
    ),

    # $CF00: ROMCALL_PARAMS base + bmpactor_rom.c local name
    AliasGroup(
        names={"ROMCALL_PARAMS", "ROM_PARAM_X_ADDR", "ROM_PARAM_X_LO",
               "PARAM_X_LO"},
        kind="sub-alloc",
        rationale="ROM call parameter area base / param_x low byte, "
                  "including bmpactor_rom.c local alias ROM_PARAM_X_ADDR.",
    ),

    # $CF02: ROM_PARAM_Y_ADDR (bmpactor_rom.c local) + existing group
    AliasGroup(
        names={"ROM_PARAM_Y_ADDR", "ROM_PARAM_Y_LO", "PARAM_Y_LO", "BMP_LO"},
        kind="sub-alloc",
        rationale="ROM call param_y area including bmpactor_rom.c local alias.",
    ),

    # $CF08: ROM_PARAM_RESULT (bmpactor_rom.c local) + existing group
    AliasGroup(
        names={"ROM_PARAM_RESULT", "RESULT", "PARAM_RESULT"},
        kind="sub-alloc",
        rationale="ROM call result byte including bmpactor_rom.c local alias.",
    ),

    # $CF1A: CURRENT_WALKDATA_ADDR / WALKDATA_PTR_LO
    AliasGroup(
        names={"CURRENT_WALKDATA_ADDR", "WALKDATA_PTR_LO"},
        kind="mirror",
        rationale="Same walkdata pointer low byte (bmpactor_rom.c vs "
                  "walkbox_asm.s).",
    ),

    # $CF70: ROOM_SCRIPTS_BASE_ADDR (bmpactor_rom.c) added to existing group
    AliasGroup(
        names={"ROOM_SCRIPTS_BASE_LO", "ROOM_SCRIPTS_BASE_ADDR",
               "VM_ROOM_SCRIPTS_LO", "ROOM_SB_LO", "ROOM_SCRIPTS"},
        kind="mirror",
        rationale="Same room-scripts base low byte, including bmpactor_rom.c "
                  "local alias.",
    ),

    # $CFD8: SAVED_BUNDLE_PTR_ADDR / scaled_y
    AliasGroup(
        names={"SAVED_BUNDLE_PTR_ADDR", "scaled_y"},
        kind="temporal",
        rationale="$CFD8 used as saved bundle pointer during actor draw, "
                  "scaled_y during walkbox scaling.",
        guard="Actor draw and walkbox scaling are non-concurrent phases.",
    ),

    # $CFE2: TEMP_N_ADDR / PHASE1_RESULT_BITS
    AliasGroup(
        names={"TEMP_N_ADDR", "PHASE1_RESULT_BITS"},
        kind="temporal",
        rationale="$CFE2 used as actor draw temp (TEMP_N_ADDR) and VM "
                  "phase1 result bits. Both are per-frame scratch.",
        guard="Actor draw happens after VM tick in the frame loop.",
    ),
]

# ============================================================================
# Alias-forbidden regions — any cross-module collision here is always an error
# ============================================================================

ALIAS_FORBIDDEN = [
    # Slot rom_off table: each byte is a distinct slot's ROM offset, no aliasing
    (0x0265, 0x026C, "VM msg_off per slot 0-3"),
    # Script ID table: each byte is a distinct slot's script ID.
    # Relocated to $1688 in F2′ (2026-05-14); 16 entries.
    (0x1688, 0x1698, "VM script_id_table"),
    # VM slot structures: tightly packed per-slot data
    (0xCF31, 0xCF4E, "VM slots 0-3 structures"),
    # VM globals: each 2-byte pair is a distinct SCUMM global
    (0xCC20, 0xCE20, "VM globals"),
    # Eval stack: sequential push/pop, no aliasing
    (0x1D6C, 0x1D7C, "VM eval stack"),
]


# ============================================================================
# Runtime bulk-overwrite (wipe) zones
# ============================================================================
# Ranges that engine blobs bulk-overwrite at runtime.  Any ALLOCATIONS entry
# overlapping a zone must be listed in the zone's residents dict (exact
# allocation name → rationale): either the data is transient/re-populated
# after the wipe, or it is saved+restored around it.  An unlisted resident is
# an ERROR — this is exactly how XROOM_SRC at $0C1F silently read back as a
# view-data byte after every LDROOM and killed the intro dialogue
# (fixed 2026-07-06).
WIPE_ZONES = [
    (0x0B40, 0x1C40,
     "rom_copier view sweep (every non-fullscreen LDROOM)",
     "vm/vm_slot_helpers.s + game/roomload_rom.c",
     {
         "Sprite data area (cursor + actors)":
             "re-rendered per frame after room load",
         "NPC state (npc1/npc2 x,y,target,walking)":
             "per-room state, reinitialized on room entry",
         "BFS_VISITED (64 B, aliased with cmf_*/bfs_temp_path)":
             "transient within a single walk query; nothing paths or walks "
             "during a room load",
         "BFS_PARENT (64 B)":
             "transient within a single walk query (as BFS_VISITED)",
         "BFS_QUEUE (64 B; relocated from $0340 2026-09-16 — 64 B there would hit BMPTEXT_STR_BUF $037C)":
             "transient within a single walk query (as BFS_VISITED)",
         "BOX_FLAGS (64 B, bit7=locked; relocated from $1BE0 2026-09-19)":
             "re-populated from the bundle walkdata on every room change by "
             "game_change_room.s @walkbox_flags_seed, which was deliberately "
             "moved AFTER _load_view (and before the entry script) when "
             "BOX_FLAGS first landed in-sweep, so this holds even if the "
             "sweep were live",
         "GSCRIPT_BUF / VM micro-buffer (32 B: streaming script window, gscript index entries, bundle headers; relocated from $0334 2026-09-20)":
             "pure cache of ROM bytecode — refilled on demand, and "
             "game_change_room.s:544 already stamps GSCRIPT_FETCH_INVAL ($026E) "
             "= $FF at every room change, which is the §4.4 invalidation.  The "
             "index/header readers copy and read within one call, with no room "
             "load in between.  (The sweep is dead anyway.)",
         "VM_SCRIPT_WINDOW reserved remainder (208 B; for the chunked residency window). An iMUSE cart keeps its player state here: snd/fmtc_state.inc":
             "unused",
         "EXT2 val[40] + count + ovf (42 B; relocated from $1C90 2026-09-19)":
             "per-room find/append table, cleared on every room change by "
             "game_change_room.s (after game/objbits.s copies its states into "
             "the object-state bitset) before the entry script runs",
         "WS_PATH walk path (32 bytes; relocated from $1CE0 2026-09-19)":
             "transient within a single walk; nothing walks during a room load",
         "VM_GETDIST params":
             "transient per-call comm, staged immediately before use",
         "DLG_ROW_BASE (row-to-option map)":
             "repopulated every time a dialogue opens",
         "Bundle RAM buffer (8 pages max; was 17 pre-streaming)":
             "the sweep's own destination — overwritten by design",
         "name_helper code (64 B, relocated 2026-05-11)":
             "reinstalled by rom_ensure_name_helper before every use",
         "verb_table[] (layout v2: 4 per-game arrays, <= 215 B, + hi/dim color)":
             "engine_state_save Window 1 ($1460-$172C)",
         "VM slot 8-15 metadata + SCRIPT_ID_TABLE (F2′ relocation)":
             "engine_state_save Window 1 ($1460-$172C)",
         "VM_SLOT_FREEZE_PROOF_MASK_HI (F2′: slots 8-15 global bits)":
             "engine_state_save Window 1 ($1460-$172C)",
         "STACKPTR_SAVE (16 B, 1 per slot — F2′ relocation from $C8E4)":
             "engine_state_save Window 1 ($1460-$172C)",
         "STRING_LOAD_LEN (u8: current loadString length)":
             "engine_state_save Window 1 ($1460-$172C)",
         "STRING_LOAD_BUF (96 B: current loadString text + NUL)":
             "engine_state_save Window 1 ($1460-$172C)",
         "INDEXED_ARRAY_309 (insult pool, 16 entries x 2 B)":
             "engine_state_save Window 1 ($1460-$172C)",

         "Mask loader stub (67 B, relocated from $0180)":
             "code stub, copied fresh by _mask_load_data_impl before each jump",
         "str29_buf (112 B, STR29 segment, insult-fight reply lookup; shrunk from 194 — fixed 105-B insult table, max script offset 104)":
             "engine_state_save Window 2 ($1900-$19C7)",
         "PERSIST_VAL: persistent ext-state overlay values (48 B, id>=58 allowlist; inside engine_state_save Window 2; saveload region 4)":
             "engine_state_save Window 2 ($1900-$19C7)",
         "str29-carve reserved slack (34 B, swept by Window 2)":
             "engine_state_save Window 2 ($1900-$19C7)",
         "VM_PENDING_MSG_OWNER (own-slot gate for raw pending msg; reclaimed from str29 slack)":
             "engine_state_save Window 2 ($1900-$19C7) — saved/restored harmlessly; "
             "a transient per-tick byte (re-set at each PRINT), never read across a tick",
         "doSentence args mailbox SENT_MBX_* (verb+objA+objB, 5 B; reclaimed from str29 slack)":
             "engine_state_save Window 2 ($1900-$19C7) — saved/restored harmlessly; "
             "pending sentence is cleared on room change anyway (verb_dispatch_clear)",
         "cc65 software stack (floor $19C8, sp=$1B00 grows down; 312 B; bottom 56 B double as the per-frame fence)":
             "tight cc65-stack save/restore around the blob (roomload_rom.c)",
         "Bank-17->18 cart-on trampoline (14 B, mid-stack, healed before each use) — VM_BANK18_CALL_ADDR":
             "healed (re-copied) before each use",
         "old stack canary (2x $5A, mid-stack, re-seeded by the heal; no longer forensic)":
             "re-seeded by the trampoline heal",
         "cc65 software stack, upper span (sp=$1B00, grows down; 312 B total post-2026-06-12 growth)":
             "tight cc65-stack save/restore around the blob (roomload_rom.c)",
         "CUTSCENE_PTR_LO[16] (Phase 1 ESC abort)":
             "engine_state_save Window 3 ($1B00-$1B1F)",
         "CUTSCENE_PTR_HI[16] (Phase 1 ESC abort)":
             "engine_state_save Window 3 ($1B00-$1B1F)",
         "VM local vars high-half (48 bytes, idx 4-6 all 8 slots, stride 6; moved from $3F43 2026-11-08: VSP UI base. Freed by the 160->128 column-table shrink; outside the bundle copier sweep $0C20-$141F)":
             "persistent, and safe only because this sweep is dead since streaming (the bundle copier writes $0C20-$141F, 8 pages): verified live 2026-11-08 — VSP_NMI_VEC at $1869 survived every room change of the intro and the bar/archway/lookout warps, while a $0100 home did not (limb compositor staging).  If the sweep ever comes back, move these.",
         "classOfIs comm (obj/count/classes/result, 9 bytes; moved from $3F73 2026-11-08)":
             "transient per-call comm (staged and consumed within one OP_CLASSOFIS); "
             "no room load in between",
         "classOfIs preposition-overlay delta (COI_PREP_DELTA; moved from $3F7C)":
             "call-local to eval_classofis",
         "cross-room getVerb scan-only flag (vm_queries.s/vm_rom.c; moved from $3F40)":
             "set and cleared around one ROM call",
         "COL_BANK_TABLE (128 B, wide-scroll column->bank; 160->128 2026-11-08, 512-px rooms max)":
             "rebuilt on wide-room entry after the load",
         "COL_SLOT_TABLE (128 B, wide-scroll column->slot; 160->128 2026-11-08)":
             "rebuilt on wide-room entry after the load",
         "FREE (18 B of RAM below VM_SCRIPT_WINDOW; earmarked for the window's origin/valid state)":
             "free",
         "cursor_x/cursor_y + click x/y latch + cursor_tick frame gate & joy scratch (IRQ-stepped cursor, Phase 2)":
             "cursor position is re-derived from the stick every frame; the "
             "sweep is dead, and a cursor nudged during a room load is not a "
             "correctness problem",
         "INPUT_CLICK_PENDING + INPUT_FIRE_PREV (raster-IRQ fire latch)":
             "one sticky bit plus the IRQ's own edge state; a click dropped "
             "during a room load is invisible, and the sweep is dead anyway",
         "SLOTPROF_OPS (u16 whole-VM opcode counter; `make SLOTPROF=1` only — treat as permanently allocated)":
             "debug-only free-running counter; the harness zeroes it at the "
             "start of every accumulation window, so a sweep costs one sample",
         "BFS_VISITED (48 B, aliased with cmf_*/bfs_temp_path; relocated from $1C60, step 3)":
             "transient within one pathfind/walk-step; nothing paths during a load",
         "BFS_PARENT (48 B; relocated from $1C90, step 3)":
             "transient within one pathfind; nothing paths during a load",
     }),
]


def check_wipe_zones(allocations):
    """Flag allocations inside a wipe zone that aren't whitelisted residents.
    Returns a list of (zone_name, alloc_start, alloc_end, alloc_name, source)."""
    problems = []
    for zs, ze, zname, zsource, residents in WIPE_ZONES:
        for s, e, name, source in allocations:
            s, e = normalize_addr(s), normalize_addr(e)
            if s < ze and e > zs and name not in residents:
                problems.append((zname, s, e, name, source))
    return problems


def is_known_alias(names_at_addr):
    """Check if ALL names at an address are covered by known alias groups.
    Returns the first matching AliasGroup if fully covered, else None.
    A name is "covered" if it appears in at least one AliasGroup that also
    matches another name at this address."""
    name_set = {n for n, _, _ in names_at_addr}
    covered = set()
    first_group = None
    for group in ALIAS_GROUPS:
        matched = name_set & group.names
        if len(matched) >= 2:
            covered |= matched
            if first_group is None:
                first_group = group
    # Every unique name must be accounted for
    if covered >= name_set:
        return first_group
    return None


def is_in_forbidden_region(addr):
    """Check if an address falls in an alias-forbidden region.
    Returns the region name if so, else None."""
    for start, end, name in ALIAS_FORBIDDEN:
        if start <= addr < end:
            return name
    return None


# ============================================================================
# Output functions
# ============================================================================

def print_memory_map(allocations):
    """Print sorted memory map."""
    print("=" * 80)
    print("SCUMM64 MEMORY MAP (sorted by address)")
    print("=" * 80)
    sorted_allocs = sorted(allocations, key=lambda a: normalize_addr(a[0]))
    prev_end = 0
    for s, e, name, source in sorted_allocs:
        s = normalize_addr(s)
        e = normalize_addr(e)
        size = e - s
        if s > prev_end + 0x100 and prev_end > 0:
            print(f"  --- gap ${prev_end:04X}-${s:04X} ({s - prev_end} bytes) ---")
        print(f"  ${s:04X}-${e-1:04X}  ({size:4d} bytes)  {name:<45s}  [{source}]")
        prev_end = e


def is_intentional(n1, f1, n2, f2, overlap_s, overlap_e):
    """Check if an overlap is intentional (sub-allocation, temporal exclusion, etc.)."""
    # ZP sub-allocations within regbank
    if "ZP cc65 regbank" in n1 or "ZP cc65 regbank" in n2:
        return "ZP sub-alloc"

    # Hardware stack vs cassette area stub (stack never reaches $0180+)
    if "hardware stack" in n1 or "hardware stack" in n2:
        if overlap_s >= 0x0180:
            return "stack headroom (unreachable)"

    # Trampoline ($0200-$021E) vs walkbox temps ($0218-$022D): temporal
    if "trampoline" in n1 or "trampoline" in n2:
        return "temporal (trampoline)"

    # Scroll coarse stub installed at $0220 — overlaps walkbox temps, VM locals,
    # camera state etc. TEMPORAL: stub only runs during ROM bank scroll column
    # loads. Walkbox/VM/camera use same area during game loop after scroll completes.
    if "Scroll coarse stub" in n1 or "Scroll coarse stub" in n2:
        return "temporal (scroll stub vs game-loop vars)"

    # saveload scratch time-shares the head of the mask-copier scratch:
    # only live inside a blocking disk op, which never overlaps a scroll
    # or mask load (see game/saveload.s).
    if "saveload scratch" in n1 or "saveload scratch" in n2:
        other = n2 if "saveload scratch" in n1 else n1
        if "Mask copier scratch" in other:
            return "temporal (disk op vs scroll/mask scratch)"

    # Sub-allocations within sprite data ($0800-$0C00)
    if 0x0800 <= overlap_s < 0x0C00 and ("Sprite data" in n1 or "Sprite data" in n2):
        return "sprite sub-alloc"

    # $0340-$03BF is per-call scratch: walkbox queries, ROM-call string
    # staging (BMPTEXT_STR_BUF), the refill trampoline and its params
    # (re-stamped before every use), the bundle copier (room load).  The
    # limb compositor's draw is one more such call, and calls none of them.
    if "LC CANVAS" in n1 or "LC CANVAS" in n2:
        return ("GUARDED: per-call scratch; holds while lc/lc_bank.s's draw "
                "calls nothing outside lc_bank.s")

    # Sub-allocations within Bmptext ROM params range
    if "Bmptext ROM params" in n1 or "Bmptext ROM params" in n2:
        return "bmptext sub-alloc"

    # The VM micro-buffer USED to live at $0334 and this branch exempted its
    # overlaps.  It moved to $1C00 on 2026-09-20, which is why the GUARDED
    # 20-byte overlap with walkbox scratch
    # - the one that cost us room 2's entry gate for months - is simply gone
    # rather than exempted.  NOTHING replaced the branch on purpose: the two
    # collisions now reported at $0334 are REAL and were previously masked by
    # it.  Both are the same defect, found the same day:
    #
    #   rom/romcall_asm.s says BMPTEXT_STR_BUF = $037C and fills that buffer;
    #   gfx/bmptext_font.s says $0334, and _bmptext_subst_impl scans it for
    #   0x01 var escapes and PATCHES IT IN PLACE (5x LDA $0334,X + 1x STA
    #   $0334,X in the built bmptext_rom.bin).  So variable substitution has
    #   been operating on the wrong buffer, and until the window moved it was
    #   writing into the VM's live script bytes.
    #
    # Leave them reported until the equate is fixed.  Do not add an exemption.

    # Script-start staging vs IRQ handler: temporal
    if "staging" in n1 or "staging" in n2:
        if "IRQ" in n1 or "IRQ" in n2:
            return "temporal (staging vs IRQ)"

    # PUTACT_BASE vs IRQ handler: PUTACT fills during VM tick, IRQ installs at room load
    if "PUTACT" in n1 or "PUTACT" in n2:
        if "IRQ" in n1 or "IRQ" in n2:
            return "temporal (PUTACT vs IRQ install)"
        if "FONT_PTR" in n1 or "FONT_PTR" in n2:
            return "sprite sub-alloc (PUTACT queue in sprite area)"

    # FONT_PTR sub-allocation of MSG display state
    if "FONT_PTR" in n1 or "FONT_PTR" in n2:
        if "PUTACT" in n1 or "PUTACT" in n2 or "MSG display" in n1 or "MSG display" in n2:
            return "sub-alloc"

    # Refill routine vs IRQ handler / micro-buffer
    if "Refill routine" in n1 or "Refill routine" in n2:
        other = n2 if "Refill routine" in n1 else n1
        if "IRQ" in other or "micro-buffer" in other or "staging" in other:
            return "temporal (refill vs IRQ/buffer)"

    # GSCRIPT_INDEX vs refill/IRQ/micro-buffer — sequential phases
    if "GSCRIPT_INDEX" in n1 or "GSCRIPT_INDEX" in n2:
        return "temporal (gscript index)"

    # Mask buffer vs actor data at $C900+: only overlaps if mask > 102 rows
    if "Mask buffer" in n1 or "Mask buffer" in n2:
        return "conditional (only if mask > 102 rows)"

    # Actor save buffer 3 vs actor state/tracking (deferred — only 2 actors used)
    if "Actor save buffer 3" in n1 or "Actor save buffer 3" in n2:
        return "deferred (actor 3 unused)"

    # Overlaps within game code segment
    if 0x4000 <= overlap_s < 0xC000 and ("Game CODE" in n1 or "Game CODE" in n2):
        return "code segment"

    # VM_OVERRIDE address overlap with VM_WALKOBJ (temporal — override is cutscene only)
    if "OVERRIDE" in n1 or "OVERRIDE" in n2:
        if "WALKOBJ" in n1 or "WALKOBJ" in n2:
            return "temporal (override vs walkobj)"

    # Scroll helper vs VM_TALKCOLOR/STOP_WALK (temporal — scroll runs in ROM, talkcolor in game loop)
    if "Scroll helper" in n1 or "Scroll helper" in n2:
        other = n2 if "Scroll helper" in n1 else n1
        if "TALKCOLOR" in other or "STOP_WALK" in other or "FONT_TMP" in other:
            return "temporal (scroll ROM vs game loop)"

    # MSG_BUFFER temp vs walkbox BFS temps — both use scratch area, non-concurrent
    if "MSG_BUFFER" in n1 or "MSG_BUFFER" in n2:
        return "temporal (message vs walkbox)"

    # VM_PENDING_CHAIN vs FINDOBJ result — sequential phases
    if "PENDING_CHAIN" in n1 or "PENDING_CHAIN" in n2:
        return "temporal (chain vs findobj)"

    # VM_GETVERB pending vs CUTSCENE_ACTIVE — sequential
    if "GETVERB pending" in n1 or "GETVERB pending" in n2:
        return "temporal"

    # Walkbox crossing vs BFS — sequential phases of path computation
    if "crossing" in n1 or "crossing" in n2:
        if "BFS" in n1 or "BFS" in n2:
            return "sequential (walkbox phases)"

    # Bundle RAM tail vs walkbox state (BFS_VISITED, BFS_PARENT, WS_PATH).
    # Walkbox scratch lives in the bundle-RAM tail past the ~630 B
    # streaming cap; bundle data never reaches $1C60+.
    if "Bundle RAM" in n1 or "Bundle RAM" in n2:
        other = n2 if "Bundle RAM" in n1 else n1
        if "BFS_" in other or "WS_PATH" in other:
            return "temporal (bundle tail, walkbox scratch)"

    return None


def classify_aliases(all_defined):
    """Classify all multi-name addresses into known, suspicious, or forbidden.
    Returns (known_aliases, suspicious_aliases, forbidden_hits)."""
    known = []        # (addr, names, AliasGroup)
    suspicious = []   # (addr, names)
    forbidden = []    # (addr, names, region_name)

    for addr in sorted(all_defined.keys()):
        names = all_defined[addr]
        if len(names) <= 1:
            continue
        unique_names = set(n for n, _, _ in names)
        if len(unique_names) <= 1:
            continue
        unique_bases = set()
        for name, _, _ in names:
            base = name.lower().replace('vm_', '').replace('_lo', '').replace('_hi', '')
            base = base.replace('_addr', '').replace('_base', '')
            unique_bases.add(base)
        if len(unique_bases) <= 1:
            continue

        group = is_known_alias(names)
        if group:
            known.append((addr, names, group))
        else:
            region = is_in_forbidden_region(addr)
            if region:
                forbidden.append((addr, names, region))
            else:
                suspicious.append((addr, names))

    return known, suspicious, forbidden


def _scan_all_defined(src_dir):
    """Merge #define and = $XXXX scans into one address map."""
    define_addrs, define_names = scan_defines(src_dir)
    asm_addrs = scan_asm_addresses(src_dir)
    all_defined = defaultdict(list)
    for addr, entries in define_addrs.items():
        for name, fpath, lineno in entries:
            all_defined[addr].append((name, fpath, lineno))
    for addr, entries in asm_addrs.items():
        for name, fpath, lineno in entries:
            all_defined[addr].append((name, fpath, lineno))
    return all_defined, define_names


_BASELINE_PATH = os.path.join(str(TOOLS),
                              'checks/mem_alias_baseline.txt')


def _alias_key(addr, names):
    """Stable identity for one alias finding: addr + sorted symbol names."""
    return f"{addr:04X}:" + ','.join(sorted(set(n for n, _, _ in names)))


def _load_baseline():
    """Grandfathered suspicious aliases (pre-2026-06-12 debt; each entry is
    a triage candidate). New aliases must NOT be added here casually —
    relocate the symbol instead. The $CFFA VM_PRINT_AT_ROW /
    VM_LDROOM_PRESERVE_ACTORS collision (two #defines in romcall.h, comment
    claiming the byte was "clean") shipped exactly because findings drowned
    in an always-red 42-entry list — that is why the gate now fails only on
    findings NOT in the baseline, and the baseline is a reviewed file."""
    if not os.path.exists(_BASELINE_PATH):
        return set()
    out = set()
    with open(_BASELINE_PATH) as f:
        for line in f:
            line = line.split('#')[0].strip()
            if line:
                out.add(line)
    return out


def _check_aliases_only(src_dir, verbose):
    """Fast alias-only check for the build / make check-mem.
    Fails (returns 1) on any suspicious or forbidden alias that is not in
    tools/checks/mem_alias_baseline.txt. After deliberate triage, regenerate with
    --write-baseline."""
    all_defined, _ = _scan_all_defined(src_dir)
    known, suspicious, forbidden_hits = classify_aliases(all_defined)
    baseline = _load_baseline()

    if '--write-baseline' in sys.argv:
        with open(_BASELINE_PATH, 'w') as f:
            f.write("# Grandfathered same-address aliases. Each line is\n"
                    "# ADDR:name1,name2 — see _load_baseline() in\n"
                    "# check_mem_collisions.py. Regenerate ONLY after triage:\n"
                    "#   python3 tools/checks/check_mem_collisions.py --aliases-only --write-baseline\n")
            for addr, names in suspicious:
                f.write(_alias_key(addr, names) + '\n')
            for addr, names, region in forbidden_hits:
                f.write(_alias_key(addr, names) + '\n')
        print(f"baseline written: {_BASELINE_PATH} "
              f"({len(suspicious) + len(forbidden_hits)} entries)")
        return 0

    new_findings = []
    for addr, names, region in forbidden_hits:
        if _alias_key(addr, names) not in baseline:
            new_findings.append((addr, names, f"FORBIDDEN {region}"))
    for addr, names in suspicious:
        if _alias_key(addr, names) not in baseline:
            new_findings.append((addr, names, 'suspicious'))

    stale = baseline \
        - {_alias_key(a, n) for a, n in suspicious} \
        - {_alias_key(a, n) for a, n, _ in forbidden_hits}

    if new_findings:
        print(f"FAIL: {len(new_findings)} NEW same-address alias(es) — two "
              f"symbols claim one byte. Relocate one of them (do NOT just "
              f"add to the baseline):")
        for addr, names, kind in new_findings:
            print(f"  ${addr:04X} [{kind}]:")
            for name, fpath, lineno in names:
                print(f"    {name:<40s} [{fpath}:{lineno}]")
        return 1

    msg = (f"OK: {len(known)} known aliases, "
           f"{len(suspicious) + len(forbidden_hits)} grandfathered, 0 new")
    if stale:
        msg += f"  ({len(stale)} baseline entries resolved - prune them)"
    print(msg)
    if verbose and stale:
        for k in sorted(stale):
            print(f"  stale baseline entry: {k}")
    return 0


def main():
    verbose = '--verbose' in sys.argv
    aliases_only = '--aliases-only' in sys.argv

    src_dir = os.path.join(str(ROOT), 'src')
    project_dir = str(ROOT)
    map_path = os.path.join(src_dir, 'game.map')

    exit_code = 0

    if aliases_only:
        # Fast path: only check alias detection (for make check-mem)
        return _check_aliases_only(src_dir, verbose)

    # ========== 1. Memory Map ==========
    print_memory_map(ALLOCATIONS)

    # ========== 2. Collision Check ==========
    print()
    print("=" * 80)
    print("COLLISION CHECK")
    print("=" * 80)

    collisions = check_overlaps(ALLOCATIONS)

    critical = []
    info = []
    for overlap_s, overlap_e, n1, f1, n2, f2 in collisions:
        reason = is_intentional(n1, f1, n2, f2, overlap_s, overlap_e)
        if reason:
            info.append((overlap_s, overlap_e, n1, f1, n2, f2, reason))
        else:
            critical.append((overlap_s, overlap_e, n1, f1, n2, f2))

    if critical:
        print(f"\n  *** {len(critical)} POTENTIAL COLLISION(S) ***\n")
        for overlap_s, overlap_e, n1, f1, n2, f2 in critical:
            size = overlap_e - overlap_s
            print(f"  COLLISION at ${overlap_s:04X}-${overlap_e-1:04X} ({size} bytes):")
            print(f"    1: {n1:<45s} [{f1}]")
            print(f"    2: {n2:<45s} [{f2}]")
            print()
        exit_code = 1
    else:
        print("\n  No critical collisions found.")

    guarded = [e for e in info if str(e[6]).startswith("GUARDED")]
    if guarded:
        print(f"\n  {len(guarded)} GUARDED OVERLAP(S) — real, and safe only "
              f"while the named guard survives:\n")
        for overlap_s, overlap_e, n1, f1, n2, f2, reason in guarded:
            size = overlap_e - overlap_s
            print(f"  ${overlap_s:04X}-${overlap_e-1:04X} ({size} bytes):")
            print(f"    1: {n1:<45s} [{f1}]")
            print(f"    2: {n2:<45s} [{f2}]")
            print(f"    {reason}")
            print()

    if info and verbose:
        print(f"\n  {len(info)} intentional/known overlaps:\n")
        for overlap_s, overlap_e, n1, f1, n2, f2, reason in info:
            size = overlap_e - overlap_s
            print(f"  ${overlap_s:04X}-${overlap_e-1:04X} ({size}B): {n1} vs {n2} [{reason}]")

    # ========== 2b. Wipe-Zone Residents ==========
    print()
    print("=" * 80)
    print("WIPE-ZONE RESIDENT CHECK (runtime bulk-overwrite ranges)")
    print("=" * 80)

    wipe_problems = check_wipe_zones(ALLOCATIONS)
    if wipe_problems:
        print(f"\n  *** {len(wipe_problems)} UNLISTED WIPE-ZONE RESIDENT(S) ***\n")
        for zname, s, e, name, source in wipe_problems:
            print(f"  ${s:04X}-${e-1:04X}  {name}  [{source}]")
            print(f"    inside wipe zone: {zname}")
            print(f"    → either relocate it, or add it to WIPE_ZONES residents")
            print(f"      with a rationale (transient/re-populated, or covered by")
            print(f"      a save/restore window).")
            print()
        exit_code = 1
    else:
        print("\n  All wipe-zone residents whitelisted with rationale.")

    # ========== 3. #define Alias Detection ==========
    print()
    print("=" * 80)
    print("SAME-ADDRESS ALIAS DETECTION")
    print("=" * 80)

    all_defined, define_names = _scan_all_defined(src_dir)
    known_aliases, suspicious_aliases, forbidden_hits = classify_aliases(all_defined)

    if forbidden_hits:
        print(f"\n  *** {len(forbidden_hits)} FORBIDDEN-REGION alias(es): ***\n")
        for addr, names, region in forbidden_hits:
            files = set(f for _, f, _ in names)
            print(f"  ${addr:04X} [FORBIDDEN: {region}]: {len(names)} definitions:")
            for name, fpath, lineno in names:
                print(f"    {name:<40s} [{fpath}:{lineno}]")
        exit_code = 1

    if suspicious_aliases:
        print(f"\n  *** {len(suspicious_aliases)} SUSPICIOUS same-address collision(s): ***\n")
        for addr, names in suspicious_aliases:
            files = set(f for _, f, _ in names)
            cross_module = len(files) > 1
            marker = "CROSS-MODULE" if cross_module else "SAME-FILE"
            print(f"  ${addr:04X} [{marker}]: {len(names)} definitions:")
            for name, fpath, lineno in names:
                print(f"    {name:<40s} [{fpath}:{lineno}]")
        exit_code = 1
    elif not forbidden_hits:
        print("\n  No suspicious same-address collisions found.")

    # Summary line
    print(f"\n  Alias summary: {len(known_aliases)} known, "
          f"{len(suspicious_aliases)} suspicious, "
          f"{len(forbidden_hits)} forbidden")

    if known_aliases and verbose:
        print(f"\n  {len(known_aliases)} known/intentional aliases:")
        for addr, names, group in known_aliases:
            name_strs = ', '.join(n for n, _, _ in names)
            print(f"    ${addr:04X} [{group.kind}]: {name_strs}")
            print(f"           {group.rationale}")
            if group.guard:
                print(f"           Guard: {group.guard}")

    # ========== 4. #defines Not In Allocation Table ==========
    print()
    print("=" * 80)
    print("UNCOVERED ADDRESSES (defined but not in allocation table)")
    print("=" * 80)

    # Build set of all addresses covered by allocation table
    def addr_in_table(addr):
        for s, e, _, _ in ALLOCATIONS:
            s = normalize_addr(s)
            e = normalize_addr(e)
            if s <= addr < e:
                return True
        return False

    def find_containing_entry(addr):
        """Find which allocation table entry covers this address."""
        for s, e, name, _ in ALLOCATIONS:
            s = normalize_addr(s)
            e = normalize_addr(e)
            if s <= addr < e:
                return name
        return None

    uncovered = []
    for addr in sorted(all_defined.keys()):
        if not addr_in_table(addr):
            for name, fpath, lineno in all_defined[addr]:
                uncovered.append((addr, name, fpath, lineno))

    if uncovered:
        print(f"\n  {len(uncovered)} address(es) not covered by allocation table:\n")
        for addr, name, fpath, lineno in uncovered:
            print(f"  ${addr:04X}  {name:<40s} [{fpath}:{lineno}]")
    else:
        print("\n  All defined addresses covered by allocation table.")

    # ========== 5. Inline Address Usage (volatile casts + PEEK/POKE) ==========
    print()
    print("=" * 80)
    print("INLINE ADDRESS USAGE (*(volatile u8*), PEEK, POKE in .c)")
    print("=" * 80)

    inline_addrs = scan_inline_volatile(src_dir)

    # Categorize inline addresses
    undeclared_not_in_table = []  # No #define AND not in allocation table — highest risk
    undeclared_in_table = []     # No #define but within an allocation table range
    total_inline = len(inline_addrs)
    total_with_define = 0

    for addr in sorted(inline_addrs.keys()):
        refs = inline_addrs[addr]
        if addr in all_defined:
            total_with_define += 1
            continue
        in_table = addr_in_table(addr)
        if in_table:
            undeclared_in_table.append((addr, refs, find_containing_entry(addr)))
        else:
            undeclared_not_in_table.append((addr, refs))

    print(f"\n  {total_inline} unique addresses found, {total_with_define} have #defines")

    if undeclared_not_in_table:
        print(f"\n  *** {len(undeclared_not_in_table)} address(es) with NO #define AND NOT in allocation table: ***\n")
        for addr, refs in undeclared_not_in_table:
            print(f"  ${addr:04X} [UNCOVERED]:")
            for relpath, lineno, context in refs[:3]:
                print(f"    {relpath}:{lineno}: {context}")
            if len(refs) > 3:
                print(f"    ... and {len(refs) - 3} more references")
        exit_code = 1

    if verbose and undeclared_in_table:
        print(f"\n  {len(undeclared_in_table)} address(es) without #define but covered by table range:")
        for addr, refs, entry_name in undeclared_in_table:
            ref_files = set(r[0] for r in refs)
            print(f"    ${addr:04X} (in: {entry_name}) — used in {', '.join(ref_files)}")

    # ========== 6. Inline Address Overlap Detection ==========
    print()
    print("=" * 80)
    print("INLINE ADDRESS CROSS-FILE COLLISION CHECK")
    print("=" * 80)

    # Find cases where the same address is used in DIFFERENT .c files
    # but has no #define or allocation table entry to document the sharing
    cross_file_critical = []
    cross_file_info = []
    for addr in sorted(inline_addrs.keys()):
        refs = inline_addrs[addr]
        files_using = set(r[0] for r in refs)
        if len(files_using) > 1 and addr not in all_defined:
            in_table = addr_in_table(addr)
            entry = (addr, files_using, refs)
            if in_table:
                cross_file_info.append(entry)
            else:
                cross_file_critical.append(entry)

    if cross_file_critical:
        print(f"\n  *** {len(cross_file_critical)} UNCOVERED cross-file address(es): ***\n")
        for addr, files, refs in cross_file_critical:
            print(f"  ${addr:04X} [NOT IN TABLE]: used in {', '.join(sorted(files))}")
        exit_code = 1
    else:
        print("\n  No uncovered cross-file inline address collisions.")

    if cross_file_info:
        count = len(cross_file_info)
        if verbose:
            print(f"\n  {count} cross-file address(es) covered by table (no #define):")
            for addr, files, refs in cross_file_info:
                entry_name = find_containing_entry(addr)
                print(f"    ${addr:04X} (in: {entry_name}) — {', '.join(sorted(files))}")
        else:
            print(f"\n  {count} cross-file address(es) covered by table (use --verbose to list)")

    # ========== 7. Raw-address vs .s equate cross-reference ==========
    # Catches the specific gap: a .c file uses PEEK/POKE with a raw hex
    # literal (no #define) at an address that a .s file claims via = $XXXX.
    # This is exactly the scenario that caused the vm_rom_asm.s blind spot.
    print()
    print("=" * 80)
    print("RAW-ADDRESS vs ASM-EQUATE CROSS-REFERENCE")
    print("=" * 80)

    asm_addrs = scan_asm_addresses(src_dir)

    # Build set of addresses that have ANY #define (from .h or .c scan).
    # Addresses with defines are already in the alias classification system.
    # The cross-reference only catches true orphans: raw .c usage at addresses
    # that exist ONLY as .s equates (no define anywhere).
    addrs_with_defines = set()
    for addr, entries in all_defined.items():
        for _, fpath, _ in entries:
            if fpath.endswith('.h') or fpath.endswith('.c'):
                addrs_with_defines.add(addr)
                break

    raw_vs_asm = []
    for addr in sorted(inline_addrs.keys()):
        if addr in addrs_with_defines:
            continue  # Has a #define somewhere — alias classification covers it
        if addr not in asm_addrs:
            continue  # No .s equate — not a cross-module collision
        c_refs = inline_addrs[addr]
        c_files = set(r[0] for r in c_refs)
        s_refs = asm_addrs[addr]
        s_files = set(f for _, f, _ in s_refs)
        s_names = [n for n, _, _ in s_refs]
        raw_vs_asm.append((addr, c_files, s_names, s_files))

    if raw_vs_asm:
        print(f"\n  {len(raw_vs_asm)} raw .c address(es) used without #define but "
              f"claimed by .s equate(s).")
        print(f"  (Advisory: consider adding #defines for these. Use --verbose to list.)")
        if verbose:
            print()
            for addr, c_files, s_names, s_files in raw_vs_asm:
                print(f"  ${addr:04X}: .c raw usage in {', '.join(sorted(c_files))}")
                print(f"         .s equate(s): {', '.join(s_names)} "
                      f"[{', '.join(sorted(s_files))}]")
    else:
        print("\n  No raw .c addresses colliding with .s equates.")

    # ========== 8. Code/Data Budgets ==========
    # Replaces the old "BSS/STACK BOUNDARY CHECK".  That section
    # compared BSS against a hardcoded `stack_start = 0xC000`; the cc65 software
    # stack moved to $19C8-$1AFF on 2026-06-12, so it had been printing a
    # permanent `gap = -14663 [CRITICAL]` and setting exit_code=1 on every run
    # since — which trained everyone to ignore the checker's verdict.  It also
    # summed CODE+RODATA+DATA+BSS into one "32KB" total, which stopped being a
    # single budget when RODATA/DATA moved to HITAIL and BSS to HIRAM.
    #
    # There is no honest STATIC stack check: peak depth is a runtime property.
    print()
    print("=" * 80)
    print("CODE/DATA BUDGETS (region bounds read from the ld65 configs)")
    print("=" * 80)

    # Section 9 (save-vector guard) consumes game.map's segments too.
    segments = parse_game_map(map_path)

    # The last build's driver: an iMUSE cart links into a larger window.
    limits_inc = os.path.join(src_dir, "game", "game_limits.inc")
    imuse = (os.path.exists(limits_inc)
             and "GAME_AUDIO_IMUSE = 1" in open(limits_inc, encoding="utf-8").read())
    # (label, cfg, map) — every engine link unit that emits a map file.
    link_units = [
        ("MAIN image + high RAM",      "c64_4000.cfg",        "game.map"),
        ("Bank 17 — VM",               "vm/vmcode.cfg",       "vm_rom_map.txt"),
        ("Bank 18 — bmptext/roomload/conv", "gfx/bmptextcode.cfg", "bmptext_map.txt"),
        ("Bank 8 — scroll/walkbox",    "gfx/scrollcode.cfg",  "scroll_map.txt"),
        ("Bank 4 — bmpactor",          "rom/romcode.cfg",     "bmpactor_map.txt"),
        ("Sound driver",               "snd/sndrom_fmtc.cfg" if imuse else "snd/sndrom.cfg",
         "snd_map.txt"),
    ]

    def _status(row):
        space = row['avail']
        if space < 0:
            return "OVER BUDGET", "***"
        if not row['image'] and space == 0 and not row['holes']:
            # file="" region sized to an exact fit: a pinned reservation.
            # Growth is a link error, which is the design.
            return "PINNED", "   "
        size = max(row['size'], 1)
        if space < 64 or space * 128 < size:
            return "CRITICAL", "***"
        if space < 256 or space * 32 < size:
            return "TIGHT", " ! "
        return "OK", "   "

    any_unit = False
    for label, cfg_rel, map_rel in link_units:
        cfg_p = os.path.join(src_dir, cfg_rel)
        map_p = os.path.join(src_dir, map_rel)
        if not os.path.exists(cfg_p):
            continue
        if not os.path.exists(map_p):
            print(f"\n  {label}: NO MAP FILE ({map_rel}) — add `-m {map_rel}` to "
                  f"its Makefile rule so this region can be budgeted")
            continue
        # Staleness guard.  A map that predates its own config or sources is
        # how this section went wrong the first time: numbers that look
        # authoritative and describe a build nobody has made for months.
        newer = [os.path.basename(f) for f in (cfg_p,)
                 if os.path.getmtime(f) > os.path.getmtime(map_p)]
        rows = region_budgets(cfg_p, map_p)
        if not rows:
            continue
        any_unit = True
        print(f"\n  {label}  [{cfg_rel}]")
        if newer:
            print(f"  *** STALE MAP: {map_rel} is older than {', '.join(newer)} "
                  f"— rebuild before trusting these numbers")
            exit_code = 1
        for r in rows:
            st, mark = _status(r)
            print(f"  {mark} {r['name']:<9s} ${r['start']:04X}-${r['start']+r['size']-1:04X}"
                  f"  {r['size']:6d} B   used {r['used']:6d} (to ${r['end']:04X})"
                  f"   free {r['free']:6d}  [{st}]")
            print(f"        {'  '.join(f'{n}={sz}' for n, sz in r['members'])}")
            for h0, hn, prev in r['holes']:
                if prev and prev[1] <= 2:
                    note = (f"behind the {prev[0]} placeholder — post-link patch "
                            f"target (build_crt.py), NOT linker-allocatable")
                else:
                    note = "linker-allocatable, bounded by the next pinned segment"
                print(f"        hole ${h0:04X}-${h0+hn-1:04X} ({hn} B) — {note}")
            if r['avail'] < 0:
                exit_code = 1

    if not any_unit:
        print("\n  No map files found — run `make` first.")
    else:
        print("\n  Reminder: a TIGHT/CRITICAL region is not a defect, but it is the")
        print("  reason to check docs/archive/plan_highram_reclaim.md before adding code.")

    # ========== 9. Save-Vector Guard ==========
    print()
    print("=" * 80)
    print("SAVE-VECTOR GUARD (persistent state ⊆ save vector)")
    print("=" * 80)

    # Merge #define scan (all_defined: addr -> [(name, file, line)]) and
    # .s equate scan into one name -> addr view for anchor checking.
    symbol_addrs = {}
    for addr, entries in all_defined.items():
        for name, _, _ in entries:
            symbol_addrs[name] = addr
    for addr, entries in asm_addrs.items():
        for name, _, _ in entries:
            symbol_addrs[name] = addr

    save_errors = check_save_vector(segments, symbol_addrs)
    if save_errors:
        print(f"\n  *** {len(save_errors)} SAVE-VECTOR VIOLATION(S): ***\n")
        for err in save_errors:
            print(f"  {err}")
            print()
        exit_code = 1
    else:
        total = sum(e - s for s, e, _ in SAVE_VECTOR)
        print(f"\n  OK: all PERSISTENT regions inside the save vector "
              f"({len(SAVE_VECTOR)} regions, {total} bytes), anchors stable.")
        for s, e, name in SAVE_VECTOR:
            print(f"    ${s:04X}-${e-1:04X} ({e-s:3d}B)  {name}")

    # ========== 10. Unclaimed Bytes In Critical Regions ==========
    # A byte counts as claimed when the allocation table covers it OR any
    # symbol in src/ names it: a #define, an .s/.inc equate (including ones
    # computed from other symbols), or a raw address in C.  The table alone
    # was not enough: a byte one .s file equates and no table row lists read
    # as free ($CFFC, FIRST_ROOM_INIT_DONE in main_loop.s, did).  What this
    # still cannot see is the interior of a multi-byte object the table does
    # not list (a symbol claims one byte), so treat "unclaimed" as a lead to
    # grep, not as permission.
    print()
    print("=" * 80)
    print("UNCLAIMED BYTES IN CRITICAL REGIONS (no table row, no symbol)")
    print("=" * 80)

    symbol_claims = []
    wide_defines, _ = scan_defines(src_dir, hi=0x10000)
    wide_inline = scan_inline_volatile(src_dir, hi=0x10000)
    for scan in (wide_defines, scan_asm_symbols(src_dir)):
        for addr, entries in scan.items():
            for name, fpath, _ in entries:
                symbol_claims.append((addr, addr + 1, name, fpath))
    for addr, refs in wide_inline.items():
        symbol_claims.append((addr, addr + 1, "inline address", refs[0][0]))
    claims = list(ALLOCATIONS) + symbol_claims

    for region_name, rs, re_ in [
        ("$0200-$0400 (low RAM)", 0x0200, 0x0400),
        ("$0C00-$0C20 (NPC/dialogue)", 0x0C00, 0x0C20),
        ("$1D20-$1D84 (VM slots 4-7)", 0x1D20, 0x1D84),
        ("$CF00-$D000 (ROM params + VM)", 0xCF00, 0xD000),
        # EasyFlash cart RAM, shared by three separately linked images (the
        # bank-3 driver, the MAIN IRQ stub, bank-17 VM handlers).
        ("$DF00-$E000 (EF cart RAM)", 0xDF00, 0xE000),
    ]:
        gaps = find_gaps(claims, rs, re_)
        if gaps:
            total = sum(ge - gs for gs, ge in gaps)
            print(f"\n  {region_name}: {total} bytes unclaimed")
            for gs, ge in gaps:
                zones = [z[2] for z in WIPE_ZONES if gs < z[1] and z[0] < ge]
                note = f"  — inside wipe zone: {'; '.join(zones)}" if zones else ""
                print(f"    UNCLAIMED: ${gs:04X}-${ge-1:04X} ({ge-gs} bytes){note}")
        else:
            print(f"\n  {region_name}: every byte claimed")

    # ========== Summary ==========
    print()
    print("=" * 80)
    if exit_code == 0:
        print("RESULT: ALL CHECKS PASSED")
    else:
        print("RESULT: ISSUES FOUND (see above)")
    print("=" * 80)

    return exit_code


if __name__ == '__main__':
    sys.exit(main())
