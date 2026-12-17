// SCUMM64 ROM Call Interface
// Defines the interface between RAM code and banked ROM modules

#ifndef ROMCALL_H
#define ROMCALL_H

#include "mi64_types.h"

// EasyFlash registers
#define EASYFLASH_BANK    0xDE00
#define EASYFLASH_CONTROL 0xDE02
#define EF_KILL           0x04   // Cartridge off
#define EF_8K_MODE        0x06   // ROML only
#define EF_16K_MODE       0x07   // ROML + ROMH

// ROM bank assignments
#define BANK_ACTOR        4      // bmpactor module
#define BANK_SCROLL       8      // scroll ROM module (coarse scroll + walkbox)
#define BANK_VM           17     // SCUMM VM interpreter
#define BANK_BMPTEXT      18     // Bitmap text rendering
#define BANK_ROOM41       29     // Room 41 (Kitchen) view+bundle
#define BANK_GSCRIPT      34     // Global script index + data (first bank)

// ============================================================================
// Bmptext module function IDs (Bank 18)
// ============================================================================

#define BMPTEXT_FUNC_CHAR     0   // retired (no caller; impl removed)
#define BMPTEXT_FUNC_STRING   1   // Draw string
#define BMPTEXT_FUNC_CENTERED 2   // RETIRED: no Bank 18 handler (centring lives in the MAIN wrapper)
#define BMPTEXT_FUNC_SEGMENT  3   // Draw text segment up to 0xFF wait marker
#define BMPTEXT_FUNC_SUBST   4   // Substitute 0x01 var escapes in BMPTEXT_STR_BUF

// ============================================================================
// Room-load module function IDs (Bank 18 ROML, shared with bmptext)
// Function IDs >= ROOMLOAD_FIRST take the
// no-SP-redirect path through the shared dispatcher (the bmptext path
// redirects sp to $C100, which the verb_table backup buffer lives at).
// ============================================================================
#define ROOMLOAD_FIRST          0x40
#define ROOMLOAD_FUNC_PING      0x40   // retired (test stub removed)
#define ROOMLOAD_FUNC_LOAD_VIEW 0x41   // load_view() body (Phase B)
#define ROOMLOAD_FUNC_LOAD_BUNDLE 0x42 // load_room_bundle() body (Phase C)
#define ROOMLOAD_FUNC_MASK_WIDE 0x44   // wide-room z-mask window (gfx/mask_wide_rom.s): param_a=new offset,
                                       // param_b=enable, param_c=bank, param_x_lo=offset the buffer holds ($FF=none)

// Streaming room message table address, set by the Bank-18 load_room_bundle
// body (roomload_rom.c) and read by get_room_message (game/room_msg.s).
// Relative to $8000 (fetch_dialogue_message adds $80 to hi byte).
#define ROOM_MSG_TBL_LO 0xCFDD
#define ROOM_MSG_TBL_HI 0xCFDE

// ============================================================================
// Conversation/dialogue module function IDs (Bank 18 ROML, shared with
// bmptext + roomload). IDs >= CONV_FIRST take
// the same no-SP-redirect path through the shared dispatcher as roomload.
// ============================================================================
#define CONV_FIRST              0x50
#define CONV_FUNC_PING          0x50   // retired (test stub removed)
#define CONV_FUNC_DRAW_ARROW    0x51   // ui_draw_arrow body
#define CONV_FUNC_FETCH_GLOBAL  0x52   // fetch_dialogue_message global path
#define CONV_FUNC_DRAW_OBJECT   0x53   // OP_DRAW_OBJECT hit-box reposition (gfx/conv_drawobj.s)
#define CONV_FUNC_SET_UNTOUCH   0x54   // class-24 set/clear (gfx/conv_untouch.s)
#define CONV_FUNC_VM_FOLLOWCAM  0x55   // OP_FOLLOWCAM body (vm/conv_vmops.c)
#define CONV_FUNC_VM_LDROOM     0x56   // OP_LDROOM sentinel/blank body (vm/conv_vmops.c)
#define CONV_FUNC_VM_VERBOPS    0x57   // OP_VERB_OPS sub-op dispatch (vm/conv_vmops.c)
#define CONV_FUNC_RECOLOR_OPTION 0x58  // ui_recolor_option body (dialogue hover recolor)
#define CONV_FUNC_VM_SOUND_CMD   0x5A  // $1C sound cmd → SID driver mailbox (vm/conv_vmops.c)
#define CONV_FUNC_VM_SOUND_QUERY 0x5B  // $3F isSoundRunning → VM_GLOBAL_VAL (vm/conv_vmops.c)
#define CONV_FUNC_PERSIST_GET    0x5C  // persistent ext-state GETSTATE probe (gfx/conv_persist.s)
#define CONV_FUNC_PERSIST_INJECT 0x5D  // room-entry persistent-state re-seed (gfx/conv_persist.s)
#define CONV_FUNC_PICKUP_STATE   0x5E  // PICKUP's sync putState(obj,1) (gfx/conv_set_state.s)
#define CONV_FUNC_ACTOR_CLASS    0x60  // OP_ACTOR_CLASS body (vm/conv_actor_class.s)
#define CONV_FUNC_ACTOR_SCALE    0x61  // actorOps Scale -> per-actor size tier (vm/conv_actor_scale.s)
#define CONV_FUNC_VM_SOUND_KLUDGE 0x62 // $BB soundKludge stub (vm/conv_sound.s; only with GS_SOUND_RESULT_ADDR)
// (0x59 = CONV_FUNC_SET_STATE, defined at its asm call site — gfx/conv_set_state.s)

// Persistent ext-state overlay values: one state byte per allowlist slot,
// indexed by the sorted position in the Bank-18 persist table (see
// gfx/conv_persist.s).  48 B carved
// from the str29_buf tail (c64_4000.cfg BSS2 shrink 194 → 112); inside
// engine_state_save Window 2 ($1900-$19C7) → room-load sweep-protected.
// NOT cleared on room change; obj_init() zeroes it at boot; saveload.s
// region 4 serializes it (SAV_VERSION 3).
#define PERSIST_VAL_BASE        0x1970

// ============================================================================
// Wait marker state addresses ($09CD-$09FF)
// Used for multi-segment dialogue with 0xFF wait markers
// ============================================================================
#define MSG_PTR_LO      (*(volatile u8*)0x09CD)  // Message string pointer lo
#define MSG_PTR_HI      (*(volatile u8*)0x09CE)  // Message string pointer hi
#define MSG_OFFSET      (*(volatile u8*)0x09CF)  // Current read offset in message
#define MSG_LINE_CY     (*(volatile u8*)0x09D0)  // Current Y row for drawing
#define MSG_WAIT_STATE  (*(volatile u8*)0x09D1)  // 0=not waiting, 1=waiting for skip
#define MSG_WAIT_TIMER  (*(volatile u8*)0x09D2)  // Auto-skip countdown (frames)
#define MSG_SEG_RESULT  (*(volatile u8*)0x09D3)  // 0=end of msg, 1=hit wait marker
#define MSG_WAIT_COLOR  (*(volatile u8*)0x09D4)  // Text color for this message

// Segment drawing working vars
// MSG_PAGE_START: the row the current message started on. rom_bmptext_segment
// budgets each PAGE as MAX_MSG_ROWS(5) rows from here (the exact window
// bmptext_save snapshots), synthesizing a wait-marker page break when a
// message needs more — the old code compared the ABSOLUTE row against 3 and
// silently dropped the remainder (part-2 narrator truncation).
// Written by bmptext_message_color alongside MSG_LINE_CY; constant per message.
// ($09D5-$09D8 were the never-used SEG_LINE_* scratch reservations.)
#define MSG_PAGE_START  (*(volatile u8*)0x09D5)  // First row of each page

// MSG_WRAP_COL: the runtime word-wrap column for the CURRENT message, read by
// rom_bmptext_segment.  bmptext_message_color sets GAME_TEXT_WRAP_COL, or
// MSG_WRAP_OFF when the message starts with WIDE_TEXT_MARKER: the converter
// (scumm2mi64.util.widen_overflowing_page) pre-broke a message that would
// need more than one 5-row page at 25 columns into wide explicit lines, and
// the runtime must leave them alone (MI1's SC_118 "Meanwhile" paragraph
// lost its last word to a second page).  Keep = opcodes.py WIDE_TEXT_MARKER.
#define MSG_WRAP_COL    (*(volatile u8*)0x09D8)
#define WIDE_TEXT_MARKER 0x02
#define MSG_WRAP_OFF    0xFF

// ---- Text-over-animation guard ----
//
// There are no layers: object-image blits write straight into the bitmap and
// eat any message sitting on the same cells.  The rule these four bytes enforce
// is the one bmptext_save/bmptext_restore already imply — FROM SAVE TO RESTORE,
// THE MESSAGE RECTANGLE BELONGS TO THE TEXT.  Nothing else may draw there; the
// restore hands the cells back with the pre-message background.
//
// MSG_GUARD_LO/HI are the character-row window [LO, HI), MSG_GUARD_CL/CR the
// screen-column window [CL, CR) — the tight bounding box of the glyphs actually
// drawn on the current PAGE, accumulated per line by rom_bmptext_segment from
// the renderer's own BT_CX/BT_LEN.  gfx/objimg_draw.s's per-cell blit drops any
// cell inside the box and draws everything else normally, so animation beside
// and around the text keeps running at full rate.
//
// MSG_GUARD_OFF ($FF) in LO is the disarmed state, and it is also the reason
// the steady-state cost is one compare and a taken branch: every real row is
// below $FF, so a disarmed guard exits on the first test.  CL/CR are only
// reached by cells that already passed the row test.
//
// These MUST live in low RAM: the blit runs with a cart bank mapped over
// $8000-$BFFF, so it can reach neither cc65 DATA (relocated to $E000, and
// KERNAL-shadowed there) nor anything in the cart window.  ($09EA-$09FF is the
// unused tail of the SEG_LINE_BUF reservation below; $09D8 is MSG_WRAP_COL.)
#define MSG_GUARD_LO    (*(volatile u8*)0x09D6)  // first text row, or GUARD_OFF
#define MSG_GUARD_HI    (*(volatile u8*)0x09D7)  // last text row + 1
#define MSG_GUARD_CL    (*(volatile u8*)0x09EA)  // first text column
#define MSG_GUARD_CR    (*(volatile u8*)0x09EB)  // last text column + 1
#define MSG_GUARD_OFF   0xFF                     // disarmed (no message on screen)


// ---- Lights mask (docs/archive/plan_lights.md, game/lights.s) ----
// Per column: $FF if the column being loaded crosses the lit rectangle
// below, else $00 (set by Bank 8's column loader).  The wide-column RAM
// helper (gfx/scroll_rom.s, $0A00-$0AC0) ANDs every screen/colour byte
// with it.  The byte between the scroll helper and
// MASK_HELPER ($0AC2); used only by games with game.json "lights".
#define LIGHTS_MASK     (*(volatile u8*)0x0AC1)
// The lit rectangle: WORLD columns [FL_WC0, FL_WC1) x rows [FL_R0, FL_R1).
// Lit room 0/$FF/0/25, dark room empty, flashlight (mode 12) the window.
// Bank 8's column loader derives LIGHTS_MASK per column from it and copies
// a partly lit column's lit rows only (after writing it black), so no cell
// outside it is ever written lit; objimg_draw tests every cell.  Just past the wide-
// mask loader's state (MW_END $0B33), below the rom_copier sweep ($0B40).
#define FL_COLONLY      (*(volatile u8*)0x0B3A)  // Bank 8: colour-only column load
#define FL_TMP          (*(volatile u8*)0x0B3B)  // objimg_draw scratch
// $0B00-$0B1F: the lights colour-only RAM stub (gfx/scroll_rom.s FL_STUB)
#define FL_WC0          (*(volatile u8*)0x0B3C)
#define FL_WC1          (*(volatile u8*)0x0B3D)
#define FL_R0           (*(volatile u8*)0x0B3E)
#define FL_R1           (*(volatile u8*)0x0B3F)

// ---- Message line anchor ----
// MSG_ANCHOR = col << 1 | left.  gfx/seg_place.s (Bank 18) places every line
// of the current message from it: centred lines on col, left-aligned lines
// starting at col.  The default, 40 (centred on column 20), is the classic
// screen-centred layout.  bmptext_message_color copies MSG_NEXT_ANCHOR into it
// and resets MSG_NEXT_ANCHOR to the default, so only the caller that set
// MSG_NEXT_ANCHOR right before the call (the speech dispatch in
// game/vm_msg_tick.s, the fullscreen hover label in game/fs_hover.s) gets a
// position; sentence-line hover text, the dialogue menu etc. always get the
// default.  Low RAM because Bank 18 reads it with the cart mapped.
#define MSG_ANCHOR      (*(volatile u8*)0x09DA)
#define MSG_NEXT_ANCHOR (*(volatile u8*)0x09DB)
#define MSG_ANCHOR_DEFAULT 40

// Slot-0 text position DEFAULT record (vm/vm_slot_helpers.s): x lo/hi, y lo/hi (SCUMM px), flags (bit0 center,
// bit1 overhead, bit7 = a current record is pending in the name buffer).
// Persistent: saveload.s region 6 (SAV_VERSION 7).  Below VM_SCRIPT_WINDOW,
// outside every sweep; Bank 17 reads it with the cart mapped.
#define TEXT_SLOT_DEF         0x1BF9

// Line buffer for word wrapping (39 chars + null = 40 bytes).  STALE: never
// used as a buffer.  Its bytes are claimed piecemeal: $09D9 MSG_SAVED_I,
// $09DA/B the anchors above, $09DE-$09E9 the var-digit/SUBST scratch
// (gfx/bmptext_font.s), $09EA/B MSG_GUARD_CL/CR, $09EC-$09EE below.
#define SEG_LINE_BUF    ((volatile u8*)0x09D9)   // $09D9-$09FF

// Narrator dismiss timer (gfx/bmptext_timer.s, game.json
// "text".narrator_charinc).  The print dispatch (game/vm_msg_tick.s) writes the speaking
// actor byte to MSG_NARRATOR just before bmptext_message_color (>= 16 =
// narrator); msg_wrap_setup latches it into $09ED and clears it.  $09EE is
// the high byte of bmptext.c's msg_timer.  Low RAM, not BSS: HIRAM BSS is
// full in a DEBUG_STEP build.
#define MSG_NARRATOR    (*(volatile u8*)0x09EC)

// ============================================================================
// VM module function IDs (Bank 17)
// ============================================================================

#define VM_FUNC_INIT      0   // Clear VM state
#define VM_FUNC_STEP      1   // Execute single instruction
#define VM_FUNC_TICK      2   // Scheduler tick (run all active slots)
#define VM_FUNC_START     3   // Start script in slot (room script via streaming bank)
#define VM_FUNC_STOP      4   // Stop script
#define VM_FUNC_START_GLOBAL 5 // Start global script: PARAM_A = script_num.
                               // Looks up script in BANK_GSCRIPT_IDX index, allocates
                               // a slot, marks it as global. Returns slot index in
                               // LAST_INIT_SLOT ($CFDC), or 0xFF on failure.
                               // Caller is responsible for writing locals after.
#define VM_FUNC_START_GLOBAL_NESTED 6 // Start global script + synchronously run
                               // the new slot to its first yield/stop, then return.
                               // Used by ui_send_scumm_input so SC_004 (UI input
                               // handler) finishes before the next render.
                               // PARAM_A in: script_num. PARAM_A out: 0xFF on
                               // start failure (slot allocation), unchanged otherwise.
#define VM_FUNC_CROSS_ROOM_VERB 7 // Cross-room verb dispatch (see vm_rom.c).
#define VM_FUNC_START_LOCAL_NESTED 8 // Start a room-local LS script by SCUMM
                               // script_num (200+) + synchronously run to first
                               // yield/stop. Resolves the script via the
                               // bundle's LS table at $0C20. Used by
                               // ui_send_scumm_input to honor SCUMM Var[32]
                               // (VAR_VERB_SCRIPT) redirects to room scripts
                               // (e.g. r51's helmet-give detector LS_200,
                               // r28's cook-proximity dispatcher LS_202).
                               // PARAM_A in: script_num. PARAM_A out: 0xFF if
                               // LS not in current bundle, or all slots busy;
                               // unchanged on success.
#define VM_FUNC_RUN_EXIT_SLOT 9   // Run slot 0 only — no phase 1 wait checks,
                               // no delay decrement, no all-slot dispatch.
                               // Used by game_change_room.s SECTION B.5 to
                               // run the EX script in isolation; calling
                               // _rom_vm_tick there would also re-dispatch
                               // surviving global scripts (e.g. SC_111 post-
                               // LDROOM-yield) inside a stale ROOM_SCRIPT_BANK
                               // / $1CD0 window, lighting the SC_111 → SC_70
                               // → LS_200 chain against the outgoing room's
                               // bundle stub.

// ============================================================================
// VM state memory addresses
// ============================================================================

// Globals: 256 x 16-bit = 512 bytes at $CC20-$CE1F
#define VM_GLOBALS_ADDR   0xCC20

// Where the engine mirrors SCUMM VAR_VIRT_MOUSE_X/Y (v3/v4 gids 20/21) every
// frame (game/handle_input.s).  Per-game: game.json global_space.mouse_mirror
// -> generated game_limits.h; the converter remaps the game's 20/21 there
// (patches.json global_remap, cross-checked by global_registry).  MI1: 72/112
// (not 198/199: those are MI1's trial-progress array Var[197+i]).
#include "game_limits.h"
#define VAR_VIRT_MOUSE_X_SLOT   GS_VIRT_MOUSE_X_SLOT
#define VAR_VIRT_MOUSE_Y_SLOT   GS_VIRT_MOUSE_Y_SLOT

// OP_LDROOM variable-room form (SCUMM 0xF2, `loadRoom(Local[0])`).  The
// opcode's room operand is an inline immediate, so the converter stages the
// runtime value into Global[LDROOM_VAR_SCRATCH] immediately before the opcode
// and writes LDROOM_ROOM_VAR in the room byte; vm/conv_vmops.c
// conv_vm_ldroom_impl() resolves it on the Bank-18 side, so Bank 17 pays
// nothing.  $FF is not a reachable room id — real ids run
// 1..98 and the pseudo-room aliases stop at 220.
// KEEP IN LOCKSTEP with scumm2mi64/opcodes.py LDROOM_ROOM_VAR.  The scratch
// slot (= CONV_SCRATCH_1) is per-game: global_space.conv_scratch[0] (MI1 248).
#define LDROOM_ROOM_VAR     0xFF
#define LDROOM_VAR_SCRATCH  GS_LDROOM_VAR_SCRATCH

// verb_table[] at $1460-$1538: four per-slot arrays plus 2 global UI colour
// bytes (layout below).
//
// MUG_DYN_CLASS ($1DF7-$1E00, 10 B): per-mug dynamic class 12/18 state for the
// corroding-tankards puzzle (the grog state machine setClass'es these on a
// *variable* mug, which neither the static ROM class table nor class_bit_map
// can express).  Indexed by (mi64_mug_id - 24); read/written by the converter
// with OP_LDA_INDEXED/OP_STA_INDEXED — no engine opcode.  Those opcodes are
// WORD-indexed (addr = base + index*2), so the 5 mugs span 10 bytes (base +
// 0,2,4,6,8); only each low byte's bits 0/1 are used.  Zeroed once by obj_init()
// (the inverted "differs-from-default" encoding makes 0 = a fresh mug); persists
// across rooms.
//
// Location: overlays obj_state[1..4] (SCUMM64 object ids 1-4), which are UNUSED —
// the lowest real object id is 20, so obj_state[0..19] are never referenced.
// This is pinned BSS in the OBJ_CORE segment ($1DF4), so it persists across
// rooms (it's the table that holds inventory) and is NOT a render/sprite/save
// buffer.
#define MUG_DYN_CLASS_BASE  0x1DF7
#define MUG_DYN_CLASS_SIZE  10
//
// EXT_VAL ($1E01-$1E2F, 47 B): the linear-ext state table's val[47],
// overlaying the rest of the dead obj_state[0..19] span ($1E01 = the two
// tail bytes of entry 4 + entries 5..19) on the same "no real object id
// below 20" invariant as MUG_DYN_CLASS above.  Defined as EXT_VAL_BASE in
// objects.h; id[]/count/dirty stay in the pinned EXT_STATE struct at $1E6C.
// Room-scoped like the rest of the table; saveload.s's obj_state region
// snapshots these bytes harmlessly.
//
// $1460-$18FF (below the BSS2 region at $1900 and the cc65 stack) hosts
// verb_table here plus the slot 8-15 metadata, STRING_LOAD_BUF, etc.
//
// Slot index derived from verb_id by vm_verb_slot_index (vm_slot_helpers.s)
// through the per-game map in game.json "verb_slots" (generated into
// game_limits.inc; gen_game_limits.py refuses more than the layout holds).
// MI1: slots 0..28 ← 1..29, 29 ← 62, 30..38 ← 100..108, 39..42 ← 129..132.
// Out-of-range verb_ids return slot $FF; sub-op handlers no-op.
// Hi-color and dim-color are global UI state, not per-slot.
//
// Layout v2 (plan_loom_ega_v3.md M5.1): FOUR per-slot arrays of
// GAME_VERB_SLOT_COUNT bytes each, packed from $1460 — VERB_TABLE_FLAGS
// (bit0 on, bit1 center, bit2 image, bits 4-7 = base colour), _X (game px),
// _Y (pixel y), _TEXT (msg id, or verb-image catalog index for an image
// verb).  The addresses are generated per game into game_limits.h/.inc
// (gen_game_limits.py, which refuses 4*N > 215).  The colour lives in FLAGS
// so Loom's 53 slots fit in 217 bytes.
#define VERB_TABLE_BASE     0x1460
#define VERB_UI_HI_COLOR    0x1537  // u8: global highlight color (default 14)
#define VERB_UI_DIM_COLOR   0x1538  // u8: global dim color (default 8)
// Per-slot script id (16 B, one per VM slot) + the slot index
// vm_find_and_init_slot last allocated.  Values: 0 = object verb script or
// empty slot, 1..199 = global script, >= 200 = room-local script.
// vm_kill_room_slots (game/verb_dispatch.s) preserves globals across a room
// change and kills the rest.
#define SCRIPT_ID_TABLE     0x1688  // 16 B: script_id per slot
#define LAST_INIT_SLOT      0xCFDC  // slot vm_find_and_init_slot just took
// Sentinel stamped into VM_SCRIPT_ID_TABLE[slot] AFTER allocation for an
// object verb script whose object is in the ego's inventory.  This is
// ScummVM's WIO_INVENTORY (script.cpp killScriptsAndResources): such a script
// SURVIVES a room change, which is what lets MI1's closeup idiom
// (`cutscene(); loadRoom(N); beginOverride; poll; endCutscene`) return the
// player — the armed override lives in that slot.  Stamped after allocation,
// never staged as INIT_SCRIPT_ID, so vm_find_and_init_slot's duplicate-kill
// skip and its `>= 200 allocates high` direction rule are both untouched.
#define VM_SID_INV_OBJECT   0xFF

// $1539-$18FF after verb_table holds slot 8-15 state, SCRIPT_ID_TABLE,
// STRING_LOAD_LEN/BUF, INDEXED_ARRAY_309, the wide-scroll column tables
// (gfx/scroll_rom.s), BOX_FLAGS and the mask loader stub;
// tools/checks/check_mem_collisions.py has the map.  Bytes between them are
// still written at run time (the bmpactor_rom `STA,X $158D` loop, cc65 stack
// growth).
//
// $1420-$145F is the name_helper (NAME_HELPER_ADDR/SIZE in romcall_asm.s).
// Above this region: BSS2 at $1900 (str29_buf), then the cc65 stack.

// OP_LOADSTR_LIT (0x7B): variable-length SCUMM string_ops sub-op 1.
// Encoding: opcode (1) + slot (1) + len (1) + text_bytes[len].
// Engine writes text into STRING_LOAD_BUF + STRING_LOAD_LEN.  Used by
// the insult/response loaders SC_82 / SC_87.
#define OP_LOADSTR_LIT      0x7B

// String-table state (Stage 1 of dynamic dialog strings).  Single-slot
// "current load" model — mirrors SCUMM's resource-load semantics where
// each verbOps name=String[N] copies the current contents into the
// verb's own storage.  Located above the rom_copier engine-state-save
// region ($1460-$16A8) so it doesn't need to be saved/restored.  The
// INDEXED_ARRAY_309 region at $170A-$1729 (insult-fight active pool)
// sits right after.
#define STRING_LOAD_LEN     0x16A9  // u8: current load length
#define STRING_LOAD_BUF     0x16AA  // 96 B: current loaded text + NUL ($16AA-$1709)

// OP_LDBITVAR_V (0x7C): runtime-indexed bit-variable read.
// Encoding: opcode + bit_base_lo + bit_base_hi (3 B).  Pops index from
// stack; pushes Bit[bit_base + index] (0 or 1).  Used for SCUMM v4/v5
// `Var[(0x8000+B) + index]` reads — e.g. SC_157's insult-learned bit
// table (Bit[140+i]) and response-learned bit table (Bit[181+i]).
#define OP_LDBITVAR_V       0x7C

// OP_STBITVAR_V (0x7D): runtime-indexed bit-variable WRITE.
// Encoding: opcode + bit_base_lo + bit_base_hi (3 B).  Stack order
// [..., VALUE, INDEX] — pops INDEX, pops VALUE, writes Bit[bit_base+index]
// = (value != 0).  Used by SC_80 (sword teacher teach-insult) and
// SC_77 / SC_87 in-fight bookkeeping.
#define OP_STBITVAR_V       0x7D

// OP_STR_GETCHAR (0x7E) / OP_STR_SETCHAR (0x7F): SCUMM string_ops sub=4
// and sub=3 on slot 29 — the insult-fight reply lookup table.  Backed by
// _str29_buf (256 B, BSS) in vm_fetch.s.  1-byte opcodes, operands from
// the eval stack.  Stack order for SETCHAR: [..., VALUE, OFFSET].
//   SC_001 boot populates the default mapping (105 setStringChar calls).
//   SC_087 overlays per-pirate variations each duel round.
//   SC_084 reads it to decide whether the duel should continue.
// MI1 EGA's only byte-array string slot is 29; the slot id from the IR
// is ignored at emit time, so all string_ops sub=3/4 route to this buffer.
#define OP_STR_GETCHAR      0x7E
#define OP_STR_SETCHAR      0x7F

// OP_PRINT_DYN_VAR (0xB7): print actor speech using STRING_LOAD_BUF as
// the text source.  1-byte opcode: pops 16-bit actor_id from eval stack.
// Used by SC_79 (`print(Var[269], [Text(getString(VAR_TALK_ACTOR))])`) —
// the pirate's response line, whose text was just loaded into String[25]
// via OP_LOADSTR_LIT.  Sets VM_PENDING_MSG/$1DAB to the MSG_ID_DYNAMIC
// sentinel; renderer reads STRING_LOAD_BUF.
#define OP_PRINT_DYN_VAR    0xB7

// OP_DIALOGUE_ADD_DYN (0xB4): dynamic-text dialog choice.
// Encoding: opcode (1 B).  Pops choice_id (16-bit; low byte used) from
// eval stack; the choice's display text comes from STRING_LOAD_BUF (set
// by a prior OP_LOADSTR_LIT).  Engine routes through VM_DIALOGUE_CMD=5;
// game-loop handler copies STRING_LOAD_BUF into DLG_DYN_TEXT[dlg_count],
// marks dlg_msg_ids[dlg_count] = MSG_ID_DYNAMIC so ui_draw_dialogue_options
// reads text from DLG_DYN_TEXT instead of the message table.
// Used by SC_72 (insult populator) and SC_87 (pirate response populator).
#define OP_DIALOGUE_ADD_DYN 0xB4

// Per-choice dynamic-text storage: 6 slots x 64 B at $FE00-$FF7F, above
// HIRAM (cc65 BSS).  HIRAM's size cap (c64_4000.cfg) keeps BSS below $FE00,
// so BSS growth is a link error rather than an overwrite; do not raise it.
// All readers/writers are MAIN-context (game/dlg_cmd.s, game/vm_msg_tick.s,
// ui_core.c ui_draw_dialogue_options; the Bank-18 recolor touches Color RAM
// only).  A ROM-side reader must stage the text low first
// (docs/archive/plan_highram_reclaim.md access contract).
#define DLG_DYN_TEXT_BASE   0xFE00
#define DLG_DYN_SLOT_WIDTH  64       // bytes per choice (incl. NUL)
#define MSG_ID_DYNAMIC      0xFE     // dlg_msg_ids[i] / SAVED_MSG_ID sentinel:
                                     //   text from DLG_DYN_TEXT[dlg_selected]
                                     //   (player utterance after a click)
#define MSG_ID_DYN_STRBUF   0xFD     // SAVED_MSG_ID sentinel: text from
                                     //   STRING_LOAD_BUF (OP_PRINT_DYN_VAR,
                                     //   used for the pirate response)

// OP_VERB_OPS sub-op codes (must match tools/convert/scumm2mi64/opcodes.py).
#define OP_VERB_OPS         0x7A
#define VERB_OP_NEW         0x09
#define VERB_OP_TEXT        0x02
#define VERB_OP_COLOR       0x03
#define VERB_OP_HICOLOR     0x04
#define VERB_OP_SETXY       0x05
#define VERB_OP_SETXY_VAR   0x25
#define VERB_OP_ON          0x06
#define VERB_OP_OFF         0x07
#define VERB_OP_DIMCOLOR    0x10
#define VERB_OP_DIM         0x11   // ScummVM SO_VERB_DIM: on, dimmed, not clickable (text verbs: VERB_FLAG_DIM)
#define VERB_OP_KEY         0x12
#define VERB_OP_CENTER      0x13
#define VERB_OP_IMAGE       0x01   // obj lo, hi (image verbs, plan M5.1)
#define VERB_OP_IMAGE_VAR   0x21   // gid, 0: object = Var[gid]
#define VERB_OP_TEXT_NAMEVAR 0x22  // var: Name = getName(Var[var])
// Verb-table flag bits.
#define VERB_FLAG_ON        0x01
#define VERB_FLAG_CENTER    0x02
#define VERB_FLAG_IMAGE     0x04   // _TEXT holds a verb-image catalog index
#define VERB_FLAG_DIM       0x04   // TEXT verb (no image verbs in the game): dimmed — drawn in the dim colour, not clickable (ScummVM curmode 2).  Shares the bit with IMAGE: a game has one kind of verb or the other.
#define VERB_FLAG_NAMEVAR   0x08   // text verb: _TEXT holds a Var index, label = getName(Var[_TEXT]).
                                   // Same bit as ui_verbimg.s VERB_FLAG_DRAWN, which only image verbs use.
#define VERB_FLAG_COLOR_SHIFT 4    // base colour lives in FLAGS bits 4-7

// $1D20-$1D9F (128 B, after max bundle copy at $1D1F): in the save vector
// (saveload.s region 1) and zeroed at boot, which makes it the home of the
// global class-24 store (gfx/conv_class24.s):
// CL24_VALID (19 B) at $1D20 and CL24_VAL (19 B) at $1D33 — zero = "never
// changed at runtime", so saves made before the store load unchanged.
// IMPORTANT: $1DF0-$1DF3 are the NPC_SLOT fixed bytes and $1DF4-$1FCC the
// OBJ_CORE segment (c64_4000.cfg).  Do NOT allocate fixed-address bytes
// anywhere in $1DF0-$1FCC.
#define CL24_VALID_BASE   0x1D20
#define CL24_VAL_BASE     0x1D33

// setOwner-on-an-unstorable-id diagnostic.  vm_rom.c vm_set_owner16 bumps this
// (saturating at $FF) whenever SETOWN_VAR/PICKUP_VAR is handed an object id
// with no obj_state slot — hi != 0, or lo >= MAX_OBJECTS.  The drop is a
// counted no-op (truncating to 8 bits would hit a real but WRONG slot); read
// this byte from a live machine to see it happen.
// Lives at $CB56, above the wide-mask write cap ($CB41) and below the actor
// save reserve ($CB58) — always RAM in every cart mode, never swept, so the
// count PERSISTS across room changes.
#define VM_OWN_OVF_ADDR   0xCB56    // u8  owner drops (saturating)

// Indexed variable arrays + nested-script execution scratch
// Region is after bundle copy max ($1D1F) and before BSS ($1DF0).
//
// $1DB0-$1DBF (16 bytes): INDEXED_ARRAY_249 — Var[249+N], sword-fight
//                          scoreboard.
// $1DC0-$1DCF (16 bytes): INDEXED_ARRAY_33152 — Var[33152+N], dialogue
//                          choice tracking. Read by SC_014 / SC_090.
// $1DD0-$1DDF (16 bytes): INDEXED_ARRAY_32773 — Var[32773+N], per-actor
//                          walk state. Read by SC_002 (sentence
//                          dispatcher) and 14 others — corrupting this
//                          area makes verb dispatch fail because
//                          SC_002's `if (walk_state[ego])` branch skips
//                          walkActorToObject, then the distance check
//                          dumps the player at "I can't reach it".
// $1DE0-$1DEF (16 bytes): VM nest-stack scratch — see "Nested-script
//                          execution" block below. Was INDEXED_ARRAY_32820;
//                          no converted script references that base
//                          (grepped all bytecode for LDA_INDEXED $1DE0
//                          and STA_INDEXED $1DE0 — zero hits).
#define INDEXED_ARRAY_249     0x1DB0  // Verb slot mapping (Var[249+N])
#define INDEXED_ARRAY_33152   0x1DC0  // Dialogue choice tracking (Var[33152+N])
#define INDEXED_ARRAY_32773   0x1DD0  // Actor walk state (Var[32773+N])

// ============================================================================
// Nested-script execution.
//
// vm_run_slot_until_idle() pushes a frame here when a script-side spawn
// site (OP_START_GLOBAL, OP_CALL, OP_START_SCRIPT_V, etc.) recurses
// into the newly allocated slot. On callee yield/stop the frame is
// popped and the caller's PC, script_base, bank and active-slot index
// are restored.
//
// Frames are 4 bytes each (PC lo/hi, ACTIVE_SLOT, script id), 4 deep.
// SCRIPT_BASE is derived on pop; the script id lets the pop tell that the
// caller was stopped or replaced while suspended, and then end its turn
// (vm_slot_helpers.s vm_nest_pop, YIELD_DEAD).  NEST_DEPTH is the number of
// frames in use.  A nest that hits the cap falls back to queue-and-continue:
// the child runs on its own turn, a tick late, which is how SC_018 lost its
// G20 argument at depth 3 once startObject became nested.  vm_init zeros
// NEST_DEPTH at boot; frames
// are written before they are read, so they need no init.
#define NEST_DEPTH              0x1DAF  // u8: current depth (0..4)
#define NEST_FRAME_BASE         0x1DE0  // 4 frames x 4 bytes ($1DE0-$1DEF);
                                        // layout and cap: vm_slot_helpers.s

// VM globals for verb context (passed before starting bundle scripts)
// Global 22 = primary object ID, Global 23 = target object ID (USE with)
#define VM_VERB_OBJECT_LO 0xCC4C  // VM_GLOBALS_ADDR + 22*2
#define VM_VERB_OBJECT_HI 0xCC4D
#define VM_VERB_TARGET_LO 0xCC4E  // VM_GLOBALS_ADDR + 23*2
#define VM_VERB_TARGET_HI 0xCC4F

// ============================================================================
// RESERVED RAM RANGES — DO NOT ALLOCATE IN THESE REGIONS
//
// Bundle RAM: $0C20-$201F (5120 bytes max, ROMH copier copies 20 pages)
//   Room bundles load here. The largest (room 28) is ~5028 bytes.
//   NOTHING else may live in $0C20-$201F or it WILL be overwritten.
//   build_room.py enforces the 5120-byte limit at build time.
//
// VM runtime block (MAIN VMSTATE, $4060-$413C, 221 B — src/vm/vm_main_state.s):
//   slots 4-7 structures, their Local[0..3], ROM/msg offsets, the shared eval
//   stack, the slot 0-7 eval saves and GATE_BITS.  In MAIN's lower half so
//   Bank 17 (at $8000) always sees it.
// ============================================================================

// VM state area: 64 bytes at $CF20-$CF5F
#define VM_STATE_ADDR     0xCF20

// Eval stack: 8 x 16-bit = 16 bytes at $40AC-$40BB (one page)
#define VM_EVAL_STACK     0x40AC
#define VM_STACK_PTR      0xCF30

// Script slots: 4 x 7 bytes = 28 bytes at $CF31-$CF4C (slots 0-3)
// Slots 4-7: 4 x 7 bytes = 28 bytes at $4060-$407B
#define VM_SLOTS_ADDR     0xCF31
#define VM_SLOTS_HI_ADDR  0x4060   // Slots 4-7 base address
#define VM_ACTIVE_SLOT    0xCF4D
#define VM_NUM_SLOTS      16

// Slot states
#define SLOT_INACTIVE  0
#define SLOT_RUNNING   1
#define SLOT_WAITING   2
#define SLOT_DELAYED   3

// VM<->Game communication area: $CF60-$CF6F
#define VM_PENDING_ROOM   0xCF60
#define VM_SPAWN_X_LO     0xCF61
#define VM_SPAWN_X_HI     0xCF62
#define VM_SPAWN_Y_LO     0xCF63
#define VM_SPAWN_Y_HI     0xCF64
#define VM_PENDING_WALK   0xCF65
#define VM_WALK_X_LO      0xCF66
#define VM_WALKOBJ_ACTOR  0xCEF7  // see the WALKOBJ block below
#define vm_walkobj_actor  (*(volatile u8*)VM_WALKOBJ_ACTOR)
#define VM_WALK_X_HI      0xCF67
#define VM_WALK_Y_LO      0xCF68
#define VM_WALK_Y_HI      0xCF69
#define VM_PENDING_MSG    0xCF6A
#define VM_MSG_TYPE       0xCF6B
// In-bitmap label print (OP_PRINT_AT, used by SCUMM `print(254, [Pos, Color, Text])`).
// VM ROM stages col/row/color at these addresses + sets VM_PENDING_MSG and
// VM_MSG_TYPE=3; main loop reads them and renders persistently via
// bmptext_string at the cell position with no auto-clear/restore.
// Staged in the hardcoded VM-comm page ($CF00-$CFFF), never in cc65 BSS:
// BSS moves when it grows, and a PRINT_AT once wrote over a BSS function
// pointer that way.
#define VM_PRINT_AT_COL   0xCFF9
#define VM_PRINT_AT_ROW   0xCFFA
#define VM_PRINT_AT_COLOR 0xCFFB
#define MSG_TYPE_PRINT_AT 3

// Room script info
#define ROOM_ENTRY_SCRIPT_LO  0xCF6C
#define ROOM_ENTRY_SCRIPT_HI  0xCF6D
#define ROOM_EXIT_SCRIPT_LO   0xCF6E
#define ROOM_EXIT_SCRIPT_HI   0xCF6F
#define ROOM_SCRIPTS_BASE_LO  0xCF70
#define ROOM_SCRIPTS_BASE_HI  0xCF71

// VM script base pointer
#define VM_SCRIPT_BASE_LO     0xCF72
#define VM_SCRIPT_BASE_HI     0xCF73

// Pacing clock (game/frame_clock.s).  MESSAGE
// timers count measured elapsed PAL frames (wall clock, MAIN-side state);
// SCRIPT delays advance by this NOMINAL engine tick, mirroring ScummVM's
// `decreaseScriptDelay(clamp(VAR(VAR_TIMER_NEXT), 1, 15))`.  Stepping script
// delays by measured time instead collapses the loop rate in script-heavy
// rooms — see the long note in frame_clock.s.  Page $CF is plain low RAM,
// so this reads identically from the MAIN image, from bank-17 VM
// code and from any other ROM bank, which vm_tick_phase1.s's countdown needs.
#define SCRIPT_DELAY_STEP_ADDR 0xCF90  /* u8, [1..15] */
#define SCRIPT_DELAY_STEP     (*(volatile u8*)SCRIPT_DELAY_STEP_ADDR)

// Global variable access (assembly helper parameters)
#define VM_GLOBAL_IDX         0xCF5A
#define VM_GLOBAL_VAL_LO      0xCF5B
#define VM_GLOBAL_VAL_HI      0xCF5C

// SCUMM v5 variable parameter fetching
#define VM_FETCH_OFFSET       0xCF5D   // Current fetch offset (1-based, after opcode)
#define VM_OPCODE             0xCF5E   // Current opcode byte (for checking var bits)
#define VM_PARAM_MASK         0xCF5F   // Bit mask for current param

// Message display state
#define VM_MSG_ACTIVE         0xCF92

// Pending-action accessors for MAIN-side C
#define vm_pending_room   (*(volatile u8*)VM_PENDING_ROOM)
#define vm_spawn_x        (*(volatile int*)VM_SPAWN_X_LO)
#define vm_spawn_y        (*(volatile int*)VM_SPAWN_Y_LO)
#define vm_pending_walk   (*(volatile u8*)VM_PENDING_WALK)

// Room script macros
#define room_entry_script (*(volatile u16*)ROOM_ENTRY_SCRIPT_LO)
#define room_scripts_base (*(volatile u16*)ROOM_SCRIPTS_BASE_LO)

// ============================================================================
// Phase 8: Object & Inventory VM communication ($CF95-$CFA6, with VM_WALKOBJ
// at $CEEA-$CEEC).
// NOTE: Moved from $CF74 to avoid conflict with WalkState at $CF74-$CF8E.
// Slight overlap with bfs_queue at $CFA0 but they're not used simultaneously.
// WALKOBJ history: $CF9E (collided with FINDOBJ_RESULT) → $CFA7-$CFA9
// (collided 3-way with VM_OVERRIDE_ADDR_LO/HI / VM_SKIP_REQUESTED) → $CEEA-$CEEC
// (current).  The second collision made the SC_117 r70→r72 cutscene run away.
// ============================================================================

// PICKUP opcode - pick up object into inventory
#define VM_PENDING_PICKUP     0xCF95

// Inventory-list dirty flag.  pickupObject / setOwnerOf write obj_state's
// owner byte SYNCHRONOUSLY in the VM (vm_rom.c vm_set_owner) and raise this;
// the main loop rebuilds inventory[] once per frame off it.  A flag, not a
// mailbox, so several ownership changes in one tick all land (room 14's
// cereal, SC_119's ten-item seam strip).
#define VM_INV_DIRTY          0xCF96
#define vm_inv_dirty          (*(volatile u8*)VM_INV_DIRTY)
// VM_INV_DIRTY bits: an owner changed (setOwnerOf/pickup), and a pickup was
// among them.  MAIN rebuilds inventory[] and runs the game's inventory script
// (VAR_INVENTORY_SCRIPT) with arg 1 after a pickup, else 0 — ScummVM's
// runInventoryScript(1) / (0).
#define VM_INV_DIRTY_OWNER    0x01
#define VM_INV_DIRTY_PICKUP   0x02

// GETOWN opcode - get object owner.
// The old shared async channel ($CF99 obj / $CF9A result, serviced in MAIN +
// delivered first-match in phase 1) was RETIRED: it raced SC_023's
// per-frame getOwner and dropped other slots' results. getOwn is now per-slot —
// each slot stashes its obj in slot offset 4 and vm_tick_phase1's
// getown_resolve_obj resolves+delivers per-slot.
// $CF99 is reused as GETOWN_RESOLVE_TMP (defined in vm/vm_tick_phase1.s).
// $CF9A is VM_DELAY_COUNT_HI (OP_DELAY), and also lies inside the walkbox temp
// range ($CF90-$CFBF), this comm area ($CF95-$CFA6) and the bmptext range
// ($CF92-$CF9F).

// FINDOBJ opcode - find object at x,y (VM waits for result)
#define VM_FINDOBJ_X_LO       0xCF9B
#define VM_FINDOBJ_X_HI       0xCF9C
#define VM_FINDOBJ_Y          0xCF9D
#define VM_FINDOBJ_RESULT     0xCF9E  // lo byte (also pending-flag: 0xFF = pending)
#define VM_FINDOBJ_RESULT_HI  0xCF9F  // hi byte — full SCUMM 16-bit obj_id

// WALKOBJ opcode - walk actor to object's walk position (16-bit object ID).
#define VM_PENDING_WALKOBJ_LO 0xCEF8
#define VM_PENDING_WALKOBJ_HI 0xCEF9
#define vm_pending_walkobj    (*(volatile u16*)VM_PENDING_WALKOBJ_LO)

// PUTACT opcode - put actor at position
// PUTACT queue — the VM (bank 17) can't run the RAM-side placement work
// (walkbox snap, slot assignment, mask force), so putActor /
// putActorInRoom park their operands here and game/drain_putact.s drains them.
// Each entry: actor_id(1), x_lo(1), x_hi(1), y(1) = 4 bytes; entry 0 at
// PUTACT_Q_BASE, entry N at PUTACT_Q_BASE + N*4.  actor_id bit 7 = "this is
// a putActorInRoom record" (x_lo then carries the room id).
//
// DEPTH MATTERS FOR CORRECTNESS, not just throughput.  SCUMM has no yield
// inside a script until `breakHere`, so a setup script that places several
// actors is ATOMIC in the original.  A shallow queue makes both opcodes yield
// after every enqueue to give the drain a chance, which stretches such a
// script across as many ticks as it had putActors, long enough for a
// `cutscene` in another slot to freeze it half-done (room 51's LS_204 lost a
// Fettucini brother).  Depth 12 covers the longest single-script burst (10,
// room 53's LS_201) plus a concurrent 2-op script.  On overflow the enqueue
// REFUSES (returns 1) and the opcode retries next tick — see
// vm_slot_helpers.s _vm_putact_enqueue.
//
// In EasyFlash cart RAM: visible whenever I/O is mapped, unaffected by bank
// selects and $DE02 modes, untouched by the view sweep and the bundle and
// mask copiers, and addressable the same way from every bank.  Transient:
// not in the save vector; zeroed at boot (vm_fetch.s boot_seed) and on a room
// change (game_change_room.s).
#define PUTACT_QUEUE_DEPTH    12
#define PUTACT_QUEUE_COUNT    0xDF7A
#define PUTACT_Q_BASE         0xDF7B   /* .. $DFAA (12 x 4 B) */

// Cross-room message-source latch — set by try_cross_room_verb (obj_class.s)
// when a verb dispatches to an object whose home room differs from
// current_room; consumed-and-cleared by get_room_message (room_msg.s);
// honored by the print-routing epilogue in vm_rom.c.  Nonzero = source room.
// Must stay outside every room-load sweep: a leftover nonzero value makes the
// routing epilogue treat ordinary PRINTs as a cross-room dispatch.
// $1D1D-$1D1F is the gap between the PUTACT queue ($1D1C last byte) and bit
// variables ($1D20): outside the view sweep ($0B40-$1C3F), outside the
// bundle copier ($0C20-$141F), always-visible low RAM.
// Keep in sync: obj_class.s + room_msg.s XROOM_SRC equates.
#define XROOM_SRC             0x1D1D

// Canonical IRQ-vector holder (SID audio).
// $0314/$0315 get overwritten by every $0300 loader blob and restored by
// roomload_rom.c's call_blob_and_restore_vectors() — which copies from
// HERE instead of hardcoding $EA31, so the music IRQ survives room loads.
// main() seeds $EA31; snd_init writes the SID IRQ entry address (and
// installs it live).  Occupies the last 2 bytes of the $1D1D-$1D1F gap
// between XROOM_SRC and the bit variables.
#define SND_IRQ_VEC_LO        0x1D1E
#define SND_IRQ_VEC_HI        0x1D1F

// WAITWALK opcode - wait for actor to stop walking
// Game loop updates this from walk_state.active
// NOTE: Moved from $CFA4 to $CFA1 to avoid conflict with WALKDATA_BOXES_PTR high byte
// VM_WALK_ACTIVE can overlap with bfs_queue[1] since they're never used simultaneously
#define VM_WALK_ACTIVE        0xCFA1
#define vm_walk_active        (*(volatile u8*)VM_WALK_ACTIVE)

// CUTSCENE/ENDCUTSCENE - disables input and hides cursor during cutscenes
#define VM_CUTSCENE_ACTIVE    0xCFA5
#define vm_cutscene_active    (*(volatile u8*)VM_CUTSCENE_ACTIVE)

// beginOverride/endOverride - cutscene skip mechanism
// When fire is pressed during cutscene with override active, skip to override_addr
#define VM_OVERRIDE_ACTIVE    0xCFA6
#define VM_OVERRIDE_ADDR_LO   0xCFA7
#define VM_OVERRIDE_ADDR_HI   0xCFA8
#define VM_SKIP_REQUESTED     0xCFA9
#define vm_override_active    (*(volatile u8*)VM_OVERRIDE_ACTIVE)
#define vm_skip_requested     (*(volatile u8*)VM_SKIP_REQUESTED)

// startObject - start object's verb script.  OP_STARTOBJ[_V] stage obj/verb
// here and MAINCALL svc_startobj, which sets DONE = 1 if it started a slot
// (it was the main loop's "pending" flag before startObject became nested).
#define VM_STARTOBJ_DONE      0xCFAA
#define VM_STARTOBJ_OBJ_LO    0xCFAB
#define VM_STARTOBJ_OBJ_HI    0xCFAC
#define VM_STARTOBJ_VERB      0xCFAD

// startObject arg passing — SCUMM startObject(obj, verb, [args]) writes
// args to the started script's local variables.  The VM pops args from the
// eval stack and writes them here; the game-side handler copies them to the
// new slot's locals after asm_verb_dispatch_core allocates the slot.
// $CFC0-$CFC5: 6 bytes (was BFS_VISITED, now at $1C60).
#define VM_STARTOBJ_ARG_COUNT 0xCFC0
#define VM_STARTOBJ_ARG_BASE  0xCFC1  // arg[0] lo, arg[0] hi, arg[1] lo, ...

// Actor talk colors - for print(actor, text) opcode
// NOTE: Was at $C7E0-$C7F1 but that's inside mask buffer!
// Room 38 mask (2522 bytes) extends to $C9D9, corrupting these values.
// NOTE: Was at $02C0, but name_helper code at $0280 is 68 bytes (ends at $02C3)!
// Moved to $02C4-$02D3 to avoid overlap with helper code.
#define ACTOR_TALK_COLOR_BASE 0x02C4  // 16 bytes for 16 actors ($02C4-$02D3)
// $02D4 was VM_MSG_COLOR (retired).  Now VM_CUTSCENE_OUTER_ARG:
// the OUTERMOST cutscene()'s arg (ScummVM cutSceneData[1]).  OP_CUTSCENE saves
// it at depth 0->1; OP_ENDCUTSCENE re-stages it into Global[20] at 1->0, so
// VAR_CUTSCENE_END_SCRIPT gets the arg its START script saw, whichever
// script ends last (MI1 room 77: SC_075 cutscene(1) + SC_138 cutscene(2)).
#define VM_CUTSCENE_OUTER_ARG 0x02D4
#define VM_MSG_ACTOR          0x02D5  // Actor ID for print - game loop looks up color
#define VM_NPC0_WALK_ACTIVE   0x02D6  // NPC slot 0 walk in progress (1=walking, 0=done)
#define VM_NPC1_WALK_ACTIVE   0x02D7  // NPC slot 1 walk in progress
#define NPC_SLOT0_ACTOR       0x02D8  // SCUMM actor ID assigned to NPC slot 0
#define NPC_SLOT1_ACTOR       0x02D9  // SCUMM actor ID assigned to NPC slot 1
#define npc_slot0_actor       (*(volatile u8*)NPC_SLOT0_ACTOR)
#define actor_talk_color      ((volatile u8*)ACTOR_TALK_COLOR_BASE)

// ActorOps target actor (every sub-op; the name is historical).  TalkColor
// writes actor_talk_color[] directly.  $CFAE / $CFB0 were the TalkColor
// pending flag + value of a one-entry mailbox, retired (it kept
// only the last TalkColor of a frame, on the frame's last actorOps target).
#define VM_TALKCOLOR_ACTOR    0xCFAF

// AnimateCostume - stop walk notification
// When ANIMCOSTUME(actor, 255) fires, VM writes actor ID here.
// Game loop checks and clears npc walk state for that actor.
#define VM_STOP_WALK_ACTOR    0xCFB1

// Per-actor chore state (ScummVM Actor::_frame + _talkStartFrame/_talkStopFrame),
// actors 0..15.
// Replaces the single VM_ANIM_PENDING (actor, chore) latch at $1FCD/$1FCE, which
// lost one of two same-tick posts (LS_207 animates actors 3 and 4 back to back)
// and could not tell a re-post of the same chore (a restart) from no post.
//
//   ACTOR_CHORE[a]      last startAnimActor chore posted for actor a (anim < 244
//                       of OP_ANIMCOSTUME; M3 adds talk posts).  ACTOR_CHORE_NONE
//                       = nothing posted since the room change: game_change_room
//                       clears the table before the entry script runs, so a
//                       consumer never replays a chore from an earlier visit —
//                       except a post NEWER than the change request
//                       (ACTOR_CHORE_SER vs VM_ROOMCHG_SERIAL): SCUMM's
//                       loadRoom is synchronous, so SC_044's `followCamera(10)
//                       ... animate(10,3)` posts into the NEW room, and the
//                       deferred change must not eat it (the dam's river ride).
//                       A setCostume clears the actor's entry too (OP_ACTOROPS:
//                       ScummVM restarts the costume at its init frame).
//   ACTOR_CHORE_SER[a]  CHORE_SERIAL value of that post.  A consumer keeps its
//                       own copy and acts when they differ — so a re-post of
//                       the SAME chore is still news (SCUMM restarts the anim).
//   CHORE_SERIAL        global post counter.  In LOW RAM because bank-17 code
//                       must increment it, and a read of $E000-$FFFF from a ROM
//                       bank returns KERNAL ROM (feedback: store-only up there).
//   ACTOR_TALK_START/STOP[a]  actorOps TalkAnimNr; Init/AnimDefault reset them to
//                       GAME_TALK_START/STOP_DEFAULT (game_limits.h).
//
// The five tables sit in a fixed block under the KERNAL below cc65 BSS (HIRAM
// starts at $FA50, c64_4000.cfg): bank 17 STORES them (never reads), MAIN
// reads/writes them at $01=$35.  Seeded at boot by vm_fetch.s boot_seed; a
// load resets the talk pairs to the defaults (saveload.s — the save vector
// does not carry them).
#define ACTOR_CHORE_BASE      0xFA20
#define ACTOR_CHORE_SER_BASE  0xFA30
#define ACTOR_CHORE_NONE      0xFF
#define actor_chore(a)        (((volatile u8*)ACTOR_CHORE_BASE)[a])
// ACTOR_FACING[a]: a direction command (animate 244..251) not yet applied, as
// a SCUMM64 facing (0=E,1=W,2=S,3=N), $FF = none.  One byte per actor, so two
// actors turned in one tick both land (room 51's LS_204).  Bank 17 STORES;
// MAIN applies it to the ego / the actor's sprite slot and clears it
// (game/main_loop.s), so a turn posted before the actor has a slot waits for
// one.  The room change clears it.
#define ACTOR_FACING_BASE     0xFA40
#define ACTOR_FACING_NONE     0xFF
#define actor_facing(a)       (((volatile u8*)ACTOR_FACING_BASE)[a])
#define actor_chore_ser(a)    (((volatile u8*)ACTOR_CHORE_SER_BASE)[a])
#define CHORE_SERIAL          0x1FCD
// CHORE_SERIAL at the moment the VM queued the pending room change
// (OP_LDROOM, followCamera): game_change_room keeps the chore posts made
// after it.  VMSTATE (vm/vm_main_state.s); Bank 17/18 store, MAIN reads.
#define VM_ROOMCHG_SERIAL     0x416D
// Follow-camera state, ScummVM camera.cpp semantics (VMSTATE, vm_main_state.s):
//   MOVING = camera._movingToActor: set when the followed actor leaves strips
//            10..30 of the screen, cleared when the camera strip equals the
//            actor strip (game/cam_gate.s).  Bank 18 clears it on
//            OP_FOLLOWCAM (actorFollowCamera); game_change_room resets it.
//   ENGAGE = OP_FOLLOWCAM -> game/cam_gate.s handshake: run setCameraFollows' "actor
//            beyond the triggers -> setCameraAt(actor x)" check once.  Also
//            forces the cam_gate open for that pass.
//   BUSY   = camera._cur.x/8 != camera._dest.x/8: panning, or latched and not
//            yet at the (clamped) destination.  WAIT_CAMERA waits on it.
#define VM_CAMERA_MOVING      0x416E
#define VM_CAMERA_ENGAGE      0x416F
#define VM_CAMERA_BUSY        0x4170
// LC_RING_ACT/CHORE[8]: every chore post (actor, chore) at CHORE_SERIAL & 7, so
// the limb compositor (game/lc_draw.s) sees two posts of one tick in order —
// ACTOR_CHORE keeps only the last, and SC_098 posts a pair.  Under the KERNAL:
// bank 17 STORES (index from CHORE_SERIAL, which is in low RAM), MAIN reads.
// GAME_LIMB_COMP games only.  Mirrored in lc/lc_ram.inc.
#define LC_RING_ACT           0xFFE3
#define LC_RING_CHORE         0xFFEB
#define LC_RING_MASK          7
// 0x1FCF = ego-costume mailbox: setCostume on the ego (actor 1) posts the
// costume here; game/main_loop.s drains it into ego_costume.
// 0 = empty.
#define VM_EGO_COSTUME_PENDING 0x1FCF

// Per-actor costume (ScummVM Actor::_costume), actors 0..15: the VM's
// actorOps Costume STORES the id here for every non-ego actor, the NPC
// renderer (npc_masks.s) and getActorCostume (vm_queries.s) read it for the
// actor a sprite slot holds.  0 = never set: render the room's default (AC)
// costume.  ACTOR_COSTUME_NONE ($FF) = the script set costume 0, which in
// SCUMM means "draw nothing" (ScummVM drawActorCostume returns for _costume
// 0): the pool loader hands back a blank frame and getActorCostume answers 0.  It persists across rooms, as Actor::_costume does (initActor(0),
// actorOps Init, keeps it).
//
// It replaced a single-entry mailbox at $1BFE/$1BFF drained into
// a two-slot override keyed by actor.  A second NPC setCostume in the same
// tick overwrote the first (room 38 posts the lookout's 33 and the fire's 48
// together; room 70's LS_206 posts three in one slice), and a post for an
// actor not yet in a slot was dropped at the drain, while the override kept
// whatever costume the actor had worn in an earlier room: after room 36's
// dogs (actor 3, costume 19) the lookout's fire (actor 3) drew as a dog
// outline; after the ghost-ship cutscene (actor 6, costume 54) the Scumm
// Bar's cook (actor 6) drew as Bob.
// Under the KERNAL: Bank 17 only stores here; MAIN reads with $01 = $35.
// RAM under the KERNAL is not cleared by a reset: main() zeroes it at boot.
#define ACTOR_COSTUME_BASE    0xFFC3
#define ACTOR_COSTUME_COUNT   16
#define ACTOR_COSTUME_NONE    0xFF

// Actor palette (game.json "actor_palette", GAME_ACTOR_PALETTE): ScummVM's
// per-actor _palette[], cut to what a C64 multicolour sprite can show — ONE
// per-sprite colour.  actorOps Costume(c) records c's main spr-code EGA
// colour (build_crt fills vm_fetch.s costume_sprsrc table) as colour|$10
// in VM_ACTOR_SPRSRC[actor] (0 = unknown: never dressed, the ego, costume 0)
// and clears ACTOR_SPRCOL[actor] — setActorCostume resets the palette.
// Palette(slot, c) with slot == that main colour stores the C64 colour of c
// | $80 in ACTOR_SPRCOL[actor]; the NPC pool loader (sprite_rom.s) returns
// it instead of the costume's own spr colour.  A remap of any other EGA
// colour cannot show (it shares the spr ink or a shared register) — see
// docs/known_limitations.md "Actor palette".
// VM_ACTOR_SPRSRC is in VMSTATE (MAIN $413D, vm/vm_main_state.s) because
// Bank 17 must READ it; ACTOR_SPRCOL is under the KERNAL (Bank 17 only
// stores, MAIN reads with $01 = $35) and is boot-seeded with ACTOR_COSTUME.
#define VM_ACTOR_SPRSRC       0x413D
// Ego silhouette (game.json "ego_silhouette"; VMSTATE $4171, only in games
// with it): [0..1] mask of listed ego colours mapped to [2] (EGA); [3] = $80 |
// C64 colour while ALL are, else 0.  Bank 17 ao_ego_palette writes, MAIN
// game/sprite_rom.s _ego_silhouette reads.  vm/vm_main_state.s asserts it.
#define VM_EGO_SIL            0x4171

// Per-actor class state: what ScummVM keeps in
// _classData[actor] for the three actor classes plus the two Actor flags a
// v3/v4 setClass drives through Actor::classChanged.  One byte per actor:
//   bit 0  class 20 NeverClip   (_classData; the draw reads it)
//   bit 1  _forceClip != 0      (class 21 AlwaysClip; actorOps AlwaysZClip)
//   bit 2  _ignoreBoxes         (class 22 IgnoreBoxes; actorOps IgnoreBoxes)
//   bit 3  class 21 in _classData (classOfIs only)
//   bit 4  class 22 in _classData (classOfIs only)
//   bits 5-6  the script's size tier (ScummVM _scalex/_scaley from actorOps
//          Scale, quantized onto build_crt's SCALE_TIERS ladder: 0 = full
//          size, 1..3 smaller).  Non-zero overrides the room's perspective
//          tier for an NPC sprite whose costume ships tier blobs
//          (sprite_rom.s npc_pick_size); Init resets it with the flags
//          (initActor sets the scale to 255).  Written by
//          CONV_FUNC_ACTOR_SCALE (vm/conv_actor_scale.s).
// _classData and the flags are separate because initActor resets the flags
// but not the class bits.  Written by OP_ACTOR_CLASS (vm_fetch.s) and the
// actorOps Init arm (vm_rom.c), cleared at vm_init, saved (SAV_VERSION 9).
// In VMSTATE (MAIN $414D) so Bank 17, Bank 8 and MAIN all read and
// read-modify-write it with plain absolute addressing.
#define VM_ACTOR_CLASS        0x414D
#define ACLASS_NEVERCLIP      0x01
#define ACLASS_FORCECLIP      0x02
#define ACLASS_IGNOREBOXES    0x04
#define ACLASS_CD21           0x08
#define ACLASS_CD22           0x10
#define ACLASS_TIER_MASK      0x60   // bits 5-6: script size tier, 0 = none

// The NPC slots' stored walkbox — ScummVM Actor::_walkbox for the two NPC
// sprite slots.  NPC_BOX[slot] = box, $FF =
// none (empty slot, parked, IgnoreBoxes, no walkdata).  The rest is the key
// it was computed for.  Written only by Bank 8 _walk_npc_box_impl (via
// game/npc_box.s: once per frame from update_npcs, and on demand by
// getActorWalkBox); derived state, never saved.  In VMSTATE (MAIN $415D) so
// Bank 8 and MAIN read it with absolute addressing.
#define NPC_BOX               0x415D   // [2]
#define NPC_BOX_KEY           0x415F   // actor[2], room[2], walked[2], xy[8]

// faceActor mailbox (OP_FACEACTOR): actor + the object/actor id it must turn
// toward.  Only the RAM side can resolve an id to a position, so the VM posts
// the pair and game/face_actor.s does the compare (ScummVM
// Actor::faceToObject).  ACTOR 0 = empty.  Low RAM, so Bank 18 can write it.
#define VM_FACEOBJ_ACTOR      0x0BC4
#define VM_FACEOBJ_OBJ_LO     0x0BC5
#define VM_FACEOBJ_OBJ_HI     0x0BC6

// VM local variable storage - per-slot locals, 7 locals per slot, split layout.
// Low-half  (idx 0-3):
//   Slots 0-3: 32 bytes at $023A-$0259
//   Slots 4-7: 32 bytes at $407C-$409B
// High-half (idx 4-6), all slots contiguous:
//   48 bytes at VM_LOCAL_HH_BASE $182E-$185D (slot S base = $182E + S*6)
// Slots 8-15 have their own Local[0..6] block ($1578-$15E7, vm_fetch.s).
// Dispatch lives in vm_read_local / vm_write_local (vm_fetch.s); tables in
// vm_slot_helpers.s + vm_fetch.s + verb_dispatch.s.
#define VM_LOCAL_SLOT_SIZE    8       // Low-half bytes per slot (4 locals x 2 bytes)
#define VM_LOCAL_COUNT        7       // Max 7 locals per slot (Local[0]-Local[6])

// SETSTATE opcode - set object state (fire-and-forget)
#define VM_PENDING_SETSTATE   0x02F0
#define VM_SETSTATE_OBJ_LO    0x02F1
#define VM_SETSTATE_OBJ_HI    0x02F2
#define VM_SETSTATE_VALUE     0x02F3
// GETSTATE opcode - get object state (VM waits for result)
#define VM_GETSTATE_OBJ_LO    0x02F4
#define VM_GETSTATE_OBJ_HI    0x02F5
#define VM_GETSTATE_RESULT    0x02F6

// GETACTORX/Y opcodes - get actor position (VM waits for result)
#define VM_GETACTOR_QUERY     0x02F7  // 0=done/none, 1=getX, 2=getY
#define VM_GETACTOR_ID        0x02F8  // SCUMM actor ID to query
#define VM_GETACTOR_RESULT_LO 0x02F9  // Position result low byte
#define VM_GETACTOR_RESULT_HI 0x02FA  // Position result high byte (0xFF=pending)

// getInventoryCount opcode - count items owned by actor (VM waits for result)
#define VM_GETINVCOUNT_ACTOR  0x02FB  // Query: actor ID (1=player)
#define VM_GETINVCOUNT_RESULT 0x02FC  // Result: count (0xFF=pending)

// findInventory opcode - get Nth inventory item of actor (VM waits for result)
#define VM_FINDINV_ACTOR      0x02FD  // Query: actor ID
#define VM_FINDINV_INDEX      0x02FE  // Query: 0-based index
#define VM_FINDINV_RESULT     0x02FF  // Result: obj_id (0xFF=pending, 0=none)

// SETOBJNAME opcode - set object name override (fire-and-forget)
// The pending flag is in the str29 carve: at $0300, the first byte of every
// install_rom_blob copy, each loader install armed a phantom setObjectName.
#define VM_PENDING_SETOBJNAME 0x19BF
#define VM_SETOBJNAME_OBJ_LO  0x0301
#define VM_SETOBJNAME_OBJ_HI  0x0302
#define VM_SETOBJNAME_MSG      0x0303
#define vm_pending_setobjname (*(volatile u8*)VM_PENDING_SETOBJNAME)
// Verbs changed: OP_VERB_OPS (Bank 17/18) raises VERB_DIRTY_SHOWN on a
// real New / On / Off change or a getName label, VERB_DIRTY_COLOUR on a
// colour change and the two LABEL bits on a label — the sub-ops that change
// what a text-verb UI shows; MAIN ORs the flags, clears them and passes the
// bits to the personality (ui_verbs_changed), which repaints only what they
// touch.  ScummVM redraws a verb at the end of every verbOps; SCUMM64 batches
// that per frame.
//
// One BYTE per flag, $FFBF-$FFC2, and the VM side only ever STORES the bit
// value (VERB_DIRTY_RAISE).  High RAM: Bank-17/18 writes to $E000-$FFFF land
// in RAM whatever $01 says, but a READ there returns the KERNAL ROM — a
// read-modify-write `|=` picked up the KERNAL's $FD at $FFBF and raised
// every bit (GRIDLABEL among them) on every verb change: a whole-strip
// repaint on each hover in MI1.  MAIN reads the flags with the KERNAL banked
// out.  Zeroed at boot (vm_fetch.s boot_seed): RAM under the KERNAL is never
// cleared.
#define VERB_DIRTY            0xFFBF  // .. VERB_DIRTY + VERB_DIRTY_BYTES - 1
#define VERB_DIRTY_BYTES      4
#define VERB_DIRTY_COLOUR     0x01  // a verb's colour changed (Color sub-op)
#define VERB_DIRTY_SHOWN      0x02  // New / On / Off / a getName label
#define VERB_DIRTY_GRIDLABEL  0x04  // a label in the clickable grid range changed
#define VERB_DIRTY_LABEL      0x08  // another label changed (sentence verb, prepositions)
#define VERB_DIRTY_COLOUR_AT     (VERB_DIRTY + 0)
#define VERB_DIRTY_SHOWN_AT      (VERB_DIRTY + 1)
#define VERB_DIRTY_GRIDLABEL_AT  (VERB_DIRTY + 2)
#define VERB_DIRTY_LABEL_AT      (VERB_DIRTY + 3)
// A plain constant-address store (cc65 does not fold a computed address).
#define VERB_DIRTY_RAISE(f)   (*(volatile u8*)(f##_AT) = (f))
#define VERB_OP_TEXT_INLINE   0x24  // label len bytes[len]: label text inline (step 5)

// SETOBJNAME message source, captured at OP_SETOBJNAME time (vm_rom.c) so the
// deferred MAIN apply resolves the name against the ISSUING script's own
// message table — a GLOBAL script's setObjectName carries an inline message
// table, but the apply ran get_room_message() (the *current room's* table),
// printing the wrong name (e.g. the room-37 Meathook parrot showed "something
// horrible" instead of SC_049's "murderous winged devil"). The VM mirrors the
// PRINT-path DLG_SOURCE setup: SRC_BANK=0 ⇒ room/streaming script ⇒ MAIN keeps
// using get_room_message (unchanged, the common case); SRC_BANK!=0 ⇒ global
// script ⇒ MAIN loads DLG_SOURCE from SRC_* and calls fetch_dialogue_message.
// Lifetime is opcode→next MAIN servicing pass (SETOBJNAME yields; the apply in
// game/setobjname.s runs before the issuing script can advance to any
// loadRoom), so these need no rom_copier survival.  game_change_room.s uses
// $028B-$028C between them.
#define VM_SETOBJNAME_SRC_BANK   0x0287  // 0 = room-message path (get_room_message)
#define VM_SETOBJNAME_SRC_TBL_LO 0x028D  // global-script DLG_SOURCE_MSG_TBL lo
#define VM_SETOBJNAME_SRC_TBL_HI 0x028E  // global-script DLG_SOURCE_MSG_TBL hi

// Stored ego msg_id for OP_DLG_PRINT_EGO.  In the str29 carve, out of the
// $0300-$033B range every install_rom_blob overwrites.
#define VM_DLG_EGO_MSG_ID     0x19BE
// VM_SENTENCE_START_CMD: deferred sentence-script start (vm_tick_phase1's
// consumer).  In the str29 carve ($19A0-$19C1) beside the SENT_MBX pins: in
// the $0300-$033B blob zone, a loader install's code byte was read as a
// script id and phantom-started that global script.
#define VM_SENTENCE_START_CMD 0x19C1  // 0=none, global script#=deferred sentence start

// Ego elevation — ScummVM Actor::_elevation (actor.cpp:194/2557/4584), a pure
// DRAW-TIME y offset: the actor is drawn at (_pos.y - _elevation) while _pos,
// _walkbox and the entry snap are untouched.  SCUMM's close-up idiom parks the
// ego IN the close-up room and hides it this way:
//     putActorInRoom(ego, 86); putActor(ego, 0, 0);
//     actorOps(ego, Elevation(200)); loadRoom(86)
// and restores with Elevation(0) on the way out.
//
// Signed 16-bit: the converted corpus holds -108..300, which neither a u8 nor
// an s8 covers.  Written ONLY for actor 1 (ego) — NPC slots still discard the
// sub-op here; per-actor elevation is the table below.
//
// In the str29 carve ($19AC-$19AD), which engine_state_save Window 2 sweeps,
// so the value survives the room-load view sweep (scripts set the elevation
// BEFORE their loadRoom).  Not in the disk save vector: a new region there
// moves SAVE_MAP_HASH and voids every existing save.  Zeroed at boot by
// game.c boot_init (a linker gap, not crt0-zeroed BSS).
#define EGO_ELEVATION_LO      0x19AC
#define EGO_ELEVATION_HI      0x19AD

// Per-actor elevation — the same ScummVM Actor::_elevation, for every actor.
// Two split 16-entry tables indexed by
// SCUMM actor number: ACTOR_ELEV_LO[a] / ACTOR_ELEV_HI[a], signed 16-bit.
// Written by the VM's ActorOps Elevation arm (Bank 17 — writes to $E000+
// punch through to RAM whatever $01 says) and reset by ActorOps Init.  Read
// ONLY by MAIN code with $01=$35: game/npc_dy.s (the NPC draw y) and
// svc_getactor query 8 (getActorElevation).  ROM-side code must never READ
// these (it would get KERNAL bytes).  The ego's entry is kept in step but the
// ego renderer still reads EGO_ELEVATION_LO above (it must survive the
// room-load sweep and that path is verified in play).  Zeroed at boot by
// obj_init.  Outside the rom_copier sweep, so a value set before loadRoom
// survives it.  Not in the disk save vector (see EGO_ELEVATION_LO).
#define ACTOR_ELEV_LO         0xFF80   // [16]
#define ACTOR_ELEV_HI         0xFF90   // [16]

// Per-actor NPC position memory — ScummVM Actor::_pos for actors 2..15
// (game/actor_pos.s, which owns every read and write), so a putActor for an
// actor without a sprite slot (in another room) is kept for its later slot
// binding.
// Written by the PUTACT drain (every NPC putActor, any room) and by slot
// release (write-back of the walked position); read on a new slot binding and
// by getActorX/Y for a slot-less actor.  30 B:
//   XLO[14]  x low byte          (index = actor - 2)
//   Y[14]    y; 0xFF = never placed
//   XHI[2]   x bit 8, one bit per actor (bit actor&7 of byte actor>>3)
// MAIN-only, $01=$35 (under the KERNAL).  Set to "never placed" at boot by
// obj_init and after a savegame load (not in the disk save vector).
#define ACTOR_POS_XLO         0xFFA0   // [14]
#define ACTOR_POS_Y           0xFFAE   // [14]
#define ACTOR_POS_XHI         0xFFBC   // [2]

// walkActorToActor dist mailbox (1 B).  OP_WALKDIST (Bank 17) writes the
// SCUMM64-unit dist just before the WALKOBJ it qualifies — a write to $E000+
// lands in RAM whatever $01 says.  MAIN's walk-to-object drain
// (game/face_actor.s walkobj_apply_dist, $01=$35) offsets the resolved
// target by +/-dist on the walker's side and empties it.  Empty = $FF (bit 7
// set; dist is 1..127): under-KERNAL RAM is never cleared at boot, so
// apos_init fills this byte with $FF together with ACTOR_POS above.  Plain WALKOBJ does NOT clear it (Bank 17
// budget): a dist can only leak onto another walk if two WALKOBJs land in
// one VM tick, which already loses the first walk (single pending entry).
#define VM_WALKOBJ_DIST       0xFFBE

// Wait types for VM slots (GETOWN/FINDOBJ/GETSTATE need result from game loop)
// RETIRED entries below resolve synchronously inside their opcode now
// — nothing parks on them.  The
// numbers stay reserved rather than renumbered; see the wait_gate_tbl comment
// in vm/vm_tick_phase1.s.  Still LIVE and asynchronous ON PURPOSE:
// WAIT_GETDIST, WAIT_GETVERBENTRY — a script polls each of those
// waiting on a producer that only runs between ticks, so resolving them
// inline spins the machine.
#define WAIT_GETOWN           1   // RETIRED — resolves synchronously (vm_getown_sync)
#define WAIT_FINDOBJ          2   // RETIRED — resolves synchronously
#define WAIT_WALK             3   // Wait for ego to finish walking
#define WAIT_NPC0_WALK        4   // Wait for NPC slot 0 to finish walking
#define WAIT_NPC1_WALK        5   // Wait for NPC slot 1 to finish walking
#define WAIT_DIALOGUE         6   // Wait for player dialogue selection
#define WAIT_GETSTATE         7   // RETIRED — resolves synchronously
#define WAIT_GETACTOR         8   // RETIRED — resolves synchronously
#define WAIT_CAMERA           9   // Wait for camera pan to finish
#define WAIT_GETINVCOUNT     10   // RETIRED — resolves synchronously
#define WAIT_FINDINV         11   // RETIRED — resolves synchronously
#define WAIT_SETOBJNAME      12   // Wait for setObjectName to be processed
#define WAIT_GETACTROOM      13   // RETIRED — resolves synchronously
#define WAIT_GETDIST         14   // Wait for getDist result
#define WAIT_GETVERBENTRY    15   // Wait for getVerbEntrypoint result
#define WAIT_GETACTWALKBOX   16   // RETIRED — resolves synchronously
#define WAIT_CLASSOFIS       17   // RETIRED — resolves synchronously

// getVerbEntrypoint comm addresses ($CFBB-$CFBE)
#define VM_GETVERB_OBJ_LO    0xCFBB
#define VM_GETVERB_OBJ_HI    0xCFBC
#define VM_GETVERB_VERB       0xCFBD
#define VM_GETVERB_RESULT     0xCFBE

// classOfIs comm addresses ($185E-$1866)
// VM writes obj_id + class byte count + class bytes, game loop evaluates.
// Class bytes use SCUMM semantics: bit 7 set = "is set" check, clear = "not set".
// Multiple class bytes are ANDed: result=1 only if every condition matches
// (ScummVM o5_ifClassOfIs).
// Must not share bytes with anything the frame render writes (bmptext's
// FONT_TMP once corrupted a staged request between VM and evaluation).
// Outside the bundle copier's sweep ($0C20-$141F) and the $3FA0 room-load
// write; always visible.
#define VM_CLASSOFIS_OBJ_LO  0x185E
#define VM_CLASSOFIS_OBJ_HI  0x185F
#define VM_CLASSOFIS_COUNT    0x1860
#define VM_CLASSOFIS_CLASSES  0x1861  // up to 5 class bytes ($1861-$1865)
#define VM_CLASSOFIS_RESULT   0x1866  // 0xFF=pending, 0=false, 1=true
// $1867: COI_PREP_DELTA — the sentence-preposition overlay nibble for the
// in-flight request, latched by eval_classofis at entry (before the pool-id
// remap rewrites OBJ_LO/HI) and XORed over the ROM class bits after the read.
// Engine-private: the VM never writes it, so it is NOT part of the comm
// protocol above.
#define MAX_CLASSOFIS_CLASSES 5

// ============================================================================
// Verb dispatch system (room verb script pre-hooks)
// ============================================================================
#define VM_VERB_SCRIPT_OFFSET_LO  0xCC50  // Global 24: room verb script bytecode offset (0=none)
// The game's OWN live sentence globals (game.json "sentence_vars" ->
// game_limits.h GS_SENT_*; MI1 Var[107..109], Indy3 Var[59..61], Loom none =
// 0).  SCUMM keeps no such engine vars after v2: every use below is guarded
// so a game that declares none compiles the write out.
#define VM_SENTENCE_VERB_LO       GS_SENT_VERB_ADDR   // active verb
#define VM_SENTENCE_OBJ1_LO       GS_SENT_OBJ1_ADDR   // active object1
#define VM_SENTENCE_OBJ2_LO       GS_SENT_OBJ2_ADDR   // active object2
// doSentence args mailbox — SCUMM64's equivalent of ScummVM's _sentence[] queue
// (engines/scumm/script_v5.cpp o5_doSentence).  OP_DO_SENTENCE / _ARGS snapshot
// (verb, objA, objB) here AT CALL TIME; the deferred dispatch
// (check_pending_sentence in verb_dispatch.s + the global-sentence start in
// vm_tick_phase1.s) reads args from this mailbox instead of Var[107..109].
// Var[108] is legitimately rewritten every tick by SC_023 (cursor script:
// `Var[108] = <hovered obj>`, 0 over the inventory UI), so re-reading the live
// global at dispatch time — up to ~8 frames later — loses the clicked object
// and SC_002 examines obj 0 ("I can't reach it.").  The snapshot is immune.
// Pinned at $19C3-$19C7, in BSS2 above str29_buf (c64_4000.cfg).
#define SENT_MBX_VERB             0x19C3  // verb (u8)
#define SENT_MBX_OBJ1_LO          0x19C4  // objectA lo
#define SENT_MBX_OBJ1_HI          0x19C5  // objectA hi
#define SENT_MBX_OBJ2_LO          0x19C6  // objectB lo
#define SENT_MBX_OBJ2_HI          0x19C7  // objectB hi
// VM_PENDING_MSG_OWNER: the VM slot (VM_ACTIVE_SLOT value, 0..7) that most
// recently set VM_PENDING_MSG to a raw msg_id via a PRINT/PRINTEGO handler.
// The message-routing block at the tail of the opcode dispatcher runs after
// EVERY opcode of EVERY slot, but must only set up DLG_SOURCE / stamp 0xFE for
// the slot that actually printed.  A cross-room examine (SC_002 -> meat's
// LookAt) leaves its pending RAW across slot boundaries (streaming +
// XROOM_SRC!=0), and a later slot (SC_023, the cursor script) would otherwise
// hijack it as its own global message -> bogus DLG_SOURCE -> blank line.
// Gating the routing block on ACTIVE_SLOT == owner mirrors ScummVM's
// per-sentence ownership.  Pinned at $19C2, beside the mailbox above.
#define VM_PENDING_MSG_OWNER      0x19C2  // slot that set VM_PENDING_MSG
#define VM_PENDING_SENTENCE       0xCFE7  // Flag: game loop should run default verb dispatch
#define VM_PENDING_VERB_SCRIPT    0xCFDF  // Flag: game loop should start room verb script
// SCUMM-faithful loadRoom semantics: o5_loadRoom (script `LDROOM`) does NOT
// move actors — actors keep their tracked _room across the scene change so
// that a later setCameraFollows(actor) can detect "actor is elsewhere" and
// switch back. OP_LDROOM sets this flag = 1 before triggering the room
// change; game_change_room.s reads it (and clears it) and, when set, leaves
// the ego's _room (ACTOR_ROOM_TABLE+1) exactly as the scripts last set it.
// VM_LDROOM_SAVED_EGO_ROOM is still written (OP_LDROOM, OP_FOLLOWCAM) but
// never read: restoring the ego's room from it undid a putActorInRoom(ego)
// made by the old room's exit script (MI2 room 59).
// Other callers (boot, etc.) leave the flag 0: the ego goes to the new room.
//
// Address note: must NOT be in $CFD0-$CFE8 — bmpactor_rom.c reuses that
// range as transient bundle-parse temps (TEMP_CALC_ADDR, SAVED_BUNDLE_PTR,
// TEMP_HDR_SIZE etc.) and stomps anything we put there during the very
// game_change_room call we're trying to influence.

#define VM_LDROOM_PRESERVE_ACTORS  0xCEFA
#define VM_LDROOM_SAVED_EGO_ROOM   0xCEFB
// ScummVM's _egoPositioned: non-zero once a putActor / putActorInRoom of the
// ego has drained since game_change_room began.  SECTION C.5 leaves an ego the
// entry script placed where it is, instead of spawning him at the
// loadRoomWithEgo object (game/game_change_room.s, game/drain_putact.s).
#define EGO_POSITIONED             0xCEF6

// Room script streaming state (set by the room load, roomload_rom.c; read by the VM)
// When ROOM_SCRIPT_BANK != 0, room scripts stream from ROM instead of RAM
#define ROOM_SCRIPT_BANK          0xCFE3  // 0=RAM, N=EF bank for streaming
#define ROOM_SCRIPT_ROM_OFF_LO    0xCFE4  // ROM offset lo (ROMH base + scripts_offset)
#define ROOM_SCRIPT_ROM_OFF_HI    0xCFE5  // ROM offset hi
#define room_script_bank          (*(volatile u8*)ROOM_SCRIPT_BANK)
// Inline message table address for streaming rooms (relative to $8000).
// Set by the Bank-18 load_room_bundle body, read by the VM for PRINT dispatch.
#define ROOM_MSG_TBL_LO           0xCFDD  // Message table offset lo
#define ROOM_MSG_TBL_HI           0xCFDE  // Message table offset hi

// ============================================================================
// Global script execution infrastructure
// ============================================================================

// Micro-buffer for global script fetch-ahead (32 bytes), in VM_SCRIPT_WINDOW
// and shared with nothing.  The destination is BAKED into the refill stub
// template (refill_data, rom/romcall_asm.s) - change both.
#define GSCRIPT_BUF       0x1C00
#define GSCRIPT_BUF_SIZE  32

// Freeze-proof slot bitmask: bit N = slot N is freeze-resistant.
//
// Dual semantic (matches SCUMM v4/v5 `freezeResistant` flag):
//   - All true global scripts (OP_START_GLOBAL) are freeze-resistant by
//     convention — globals keep running during cutscenes.
//   - Local scripts started via OP_CALL_BG (= SCUMM startScriptQuick/F)
//     are explicitly freeze-resistant per the script author's intent.
//
// Consumers:
//   - Freeze loop in game_change_room.s SECTION D — slots in this mask
//     are exempt from the cutscene freeze.  Correct for both globals
//     and F-flagged locals.
// NOT used by vm_kill_room_slots — that uses the slot's BANK byte (bank
// in [34..40] = preserve as global, else kill).  So F-flagged locals
// still die on room change, as expected.
//
// Located at $1DAD (safe low RAM, outside rom_copier range $0300-$033B).
// Was at $0331 which got corrupted by rom_copier residue during single-
// screen room loads.
//
// F2′ split: the 8-bit LO mask covers slots 0-7.  Slots 8-15
// have their own HI byte at $1698.  Code that reads/writes the mask must
// dispatch on slot index (cpx #8 / bcc/bcs) to pick the right byte.
// Before the split, freeze-proof slots were pinned to 0-7 because the
// 8-bit mask couldn't represent slot 8-15 ownership.
//
// Historical note: this mask was called `VM_SLOT_GLOBAL_MASK` before a
// rename.  LS_xxx entering the mask is correct SCUMM behavior — F-flag
// local scripts genuinely belong in the freeze-proof mask.  The real
// leaks were three callers that inherited a stale `1` from prior calls.
#define VM_SLOT_FREEZE_PROOF_MASK     0x1DAD
#define VM_SLOT_FREEZE_PROOF_MASK_HI  0x1698

// Blank screen mode: loadRoom(0) sets this. Game loop suppresses all rendering.
// Cleared when a real room loads (game_change_room with room_id != 0).
// WARNING: In rom_copier range ($0300-$033B) — gets corrupted during single-screen
// room loads. game_change_room clears it AFTER all copiers finish (line ~1911).
#define VM_BLANK_SCREEN      0x0332

// Flag set by callers of vm_find_and_init_slot() to mark the about-to-be-
// allocated slot as freeze-proof in VM_SLOT_FREEZE_PROOF_MASK.
// Set by: OP_START_GLOBAL, OP_CHAIN_GLOBAL, OP_CALL_BG (= SCUMM
// startScriptQuick/F), sentence-script bootstrap, dialogue-script start,
// VM_FUNC_START trampoline.
// Cleared by: OP_CALL, OP_CHAIN_LOCAL, room-object verb dispatch.
// NOTE: In rom_copier range ($0300-$033B) but safe — only used transiently
// during VM ticks, never during room loads when the copier runs.
//
// Renamed from INIT_IS_GLOBAL (cosmetic, see VM_SLOT_FREEZE_PROOF_MASK above
// for the dual-semantic rationale).
#define INIT_FREEZE_PROOF    0x0333

// Refill routine installed at $031C (overwrites unused KERNAL I/O vectors).
// Called from VM ROM via JSR $031C to copy 32 bytes from a global script ROM
// bank into the micro-buffer. 21 bytes ($031C-$0330). Reinstalled every frame
// (rom_copier clobbers $0300+). NOTE: its source template (refill_data) — and
// every other copied-and-executed template — lives in LOWCODE, NOT RODATA:
// RODATA links to $A000-$BFFF where the install routines' $01=$35 banks BASIC
// ROM in, so a RODATA template is read as BASIC garbage. That was the foyer
// "Open door" crash.
#define REFILL_ROUTINE    0x031C

// Global script ROM index bank (index table at start of bank)
#define BANK_GSCRIPT_IDX  34     // First global script bank (holds index + data)
// Index format: 256 entries × 5 bytes (bank, off_lo, off_hi, msg_off_lo, msg_off_hi) = 1280 bytes
// Script data starts at offset 1280 ($8500)
#define GSCRIPT_INDEX_ENTRY_SIZE 5
#define GSCRIPT_INDEX_SIZE 1280

// MSG_READY sentinel: when VM_PENDING_MSG == 0xFE, the message text is
// already in MSG_BUFFER (fetched from global script inline messages).
// Game loop should use MSG_BUFFER directly instead of calling get_room_message().
#define MSG_READY  0xFE

// Dialogue source context — saved at DLG_BEGIN time, read when the options'
// text is fetched (game/room_msg.s, dialogue.c).  Out of the $0300 blob zone.
#define DLG_SOURCE_BANK       0x1DA8
#define DLG_SOURCE_MSG_TBL_LO 0x1DA9
#define DLG_SOURCE_MSG_TBL_HI 0x1DAA

// Oversized-global-script message-id high bytes (SC_056 / Stan — the only
// script with > 255 messages).
// MSG-id is 1 byte (0-255) for every other script; SC_056 references indices
// up to 295 via the OP_MSGHI prefix opcode which sets a high byte.
//
//  MSGID_HI_FETCH ($CB42): the high byte of the message about to be fetched.
//    Written DIRECTLY by OP_MSGHI (Bank 17) for speech, or by ui pre-fetch
//    (MAIN) for dialogue choices; read by conv_fetch_global_impl (Bank 18);
//    cleared to 0 after each fetch (fetch_dialogue_message) and after each
//    dialogue-add is recorded (game loop), so a normal <256 message — which is
//    never preceded by OP_MSGHI — always reads 0.  Must be a DEDICATED byte
//    (an earlier design reused a walkbox temp and read its garbage as the hi:
//    Stan walks before talking, so crossing_cx was non-zero when his first line
//    printed).  Zero-initialised at room load.
//  DLG_MSGID_HI_BITS ($CB43): per-choice high bit (ids <= 295 so hi is 0/1;
//    6 choices bit-packed).  Set by the game loop when a dialogue choice is
//    stored, read by ui at render + commit.
// $CB42-$CB43 sit above the wide-mask write cap ($CB41) and below
// OBJ_AUX ($CB44).
#define MSGID_HI_FETCH        0xCB42
#define DLG_MSGID_HI_BITS     0xCB43

// Camera/scroll control state ($025A-$0264)
// Used by panCameraTo, setCameraAt, RoomScroll, actorFollowCamera opcodes
#define VM_CAMERA_TARGET_X_LO 0x025A  // Pan target X (camera center, game coords)
#define VM_CAMERA_TARGET_X_HI 0x025B
#define VM_CAMERA_PANNING     0x025C  // 1=animating pan, 0=done
#define VM_CAMERA_MIN_X_LO    0x025D  // RoomScroll left bound (game coords)
#define VM_CAMERA_MIN_X_HI    0x025E
#define VM_CAMERA_MAX_X_LO    0x025F  // RoomScroll right bound (game coords)
#define VM_CAMERA_MAX_X_HI    0x0260
#define VM_CAMERA_FOLLOW      0x0261  // 0=manual, non-zero=actor ID to follow
#define VM_PENDING_SETCAMERA  0x0262  // 1=instant camera reposition pending
#define VM_SETCAMERA_X_LO     0x0263  // Instant camera target X low
#define VM_SETCAMERA_X_HI     0x0264  // Instant camera target X high
// Settled camera-centre VAR_CAMERA_POS_X (Var[2]) target, recomputed by
// game/cam_gate.s every frame from the live ego x / room_width / camera bounds.
// OP_FOLLOWCAM copies it into Var[2] on follow re-engage so an endCutscene
// "did the player walk?" watchdog captures the post-settle value, not the
// stale panned peak (the VM can't read actor_x synchronously).
#define VM_SETTLED_CAM_VAR2   0x0285  // .._0286 (16-bit LE)

// --- IRQ-latched input -------------------------------------------------------
// Written by the raster IRQ (snd/snd_irq.s), read+cleared by handle_input.
// MUST stay below $D000: the IRQ fires with $01 = $37 during any ROM-bank
// call, where $E000+ reads return KERNAL ROM, so MAIN's DATA/BSS cannot hold
// state the IRQ read-modify-writes.  Just below VM_SCRIPT_WINDOW.
#define INPUT_CLICK_PENDING_ADDR 0x1BE2  // sticky fire edge, 1 = click seen

// The cursor is stepped by cursor_tick (game/move_clamp_cursor.s,
// LOWCODE) from the raster IRQ *and* from the SID pump, so it keeps moving
// through the VM tick's SEI stretch.  Both contexts run with the cart mapped
// over $8000-$BFFF, where MAIN DATA reads back as CART — hence fixed low
// RAM.  C reaches it as cursor_x/cursor_y (scene_click.h).
#define CURSOR_X_ADDR            0x1BE4  // int, lo/hi
#define CURSOR_Y_ADDR            0x1BE6  // int, lo/hi
// Beside VERB_UI_DIM_COLOR.  (Not $02BD: rom_blob_call_restore_data,
// $02AB-$02BE in romcall_asm.s, keeps its CLI byte there.)
#define VM_SETSCREEN_REQ      0x1539  // OP_SETSCREEN request: 0xFF=no req,
                                      // 0=game-area, 1=fullscreen;
                                      // game/handle_input.s applies it.
#define vm_camera_follow      (*(volatile u8*)VM_CAMERA_FOLLOW)
#define vm_camera_moving      (*(volatile u8*)VM_CAMERA_MOVING)
#define vm_camera_engage      (*(volatile u8*)VM_CAMERA_ENGAGE)
#define vm_camera_busy        (*(volatile u8*)VM_CAMERA_BUSY)

// Per-actor room table — mirrors ScummVM's Actor::_room (engines/scumm/actor.h).
// 16 B at $CEE6-$CEF5, indexed by actor_id (0 unused). Entry = room_id, or 0 =
// The entries PERSIST across a room change, as ScummVM's Actor::_room does
// (outside every room-load sweep).  Page $CE is RAM under every $01 setting,
// so bank-17 code reads it with the cart mapped.  $CEF6 is EGO_POSITIONED
// (below).
// "no putActorInRoom seen yet for this actor". Updated by OP_PUTACTINROOM /
// OP_PUTACTINROOM_V before the existing NPC-slot-binding logic runs, and by
// game_change_room.s for ego (actor 1) on every room change. Read by
// OP_FOLLOWCAM to detect "followed actor lives in a different room" — the
// ScummVM mechanism that triggers startScene() inside setCameraFollows()
// (camera.cpp:69-74).
#define ACTOR_ROOM_TABLE      0xCEE6
#define actor_room(aid)       (*(volatile u8*)(ACTOR_ROOM_TABLE + (aid)))

// Dialogue VM<->Game communication ($CF8D-$CF8F)
#define VM_DIALOGUE_CMD       0xCF8D  // Command: 0=none, 1=begin, 2=add, 4=end
#define VM_DIALOGUE_CHOICE_ID 0xCF8E  // Choice ID for pending add (1-9)
#define VM_DIALOGUE_MSG_ID    0xCF8F  // Message ID for pending add

// Var[193] (SelectedSentenceVerb) — dialogue result in VM globals
// MAIN writes the selection here; the room script polls it.
// Per-game slot: game.json global_space.verb_mailbox (MI1 Var[193]).
#define VM_VAR193_LO          GS_VERB_MAILBOX_ADDR
#define VM_VAR193_HI          (GS_VERB_MAILBOX_ADDR + 1)

// Var[205] (MI64_DLG_SLOT) — engine-agnostic dialogue click channel.
// C-side writes the clicked dialogue choice's verb_id here; the converted
// LS caller polls this slot, then invokes startScript(14, [1, verb_id]).
// The slot must be one the game's scripts never write, or the poll reads a
// phantom choice (MI1's Var[196] visit counter once wedged a conversation).
// Var[205] is vetted by
// global_registry.check_game_usage() at build time; keep this in sync with
// tools/convert/scumm2mi64/opcodes.py (MI64_DLG_SLOT).  Per-game slot:
// game.json global_space.dialogue_slot (MI1 Var[205]).
#define VM_DLG_SLOT_LO        GS_DLG_SLOT_ADDR
#define VM_DLG_SLOT_HI        (GS_DLG_SLOT_ADDR + 1)

// ============================================================================
// Shared RAM area for ROM<->RAM communication
// The parameter page at $CF00
// ============================================================================

#define ROMCALL_PARAMS    0xCF00  // Parameter passing area (256 bytes)

// Parameter block structure - ROM functions read/write here
typedef struct {
    // General purpose parameters
    int param_x;        // $CF00-$CF01
    int param_y;        // $CF02-$CF03
    u8 param_a;         // $CF04
    u8 param_b;         // $CF05
    u8 param_c;         // $CF06
    u8 param_d;         // $CF07 - NOTE: overwritten by rom_call with func_id!

    // Return values
    u8 result;          // $CF08
    u8 result2;         // $CF09

    // Extra parameters (not clobbered by rom_call)
    u8 param_e;         // $CF0A - safe for extra params
} RomCallParams;

#define rom_params ((volatile RomCallParams*)ROMCALL_PARAMS)

// ============================================================================
// Actor module function IDs (jump table indices)
// ============================================================================

#define ACTOR_FUNC_INIT       0
#define ACTOR_FUNC_CREATE     1
#define ACTOR_FUNC_MOVE       3
#define ACTOR_FUNC_ANIMATE    5
#define ACTOR_FUNC_UPDATE     6
#define ACTOR_FUNC_FRAME      9   // Batched: update + erase + draw in one call

// Mask module function IDs
#define MASK_FUNC_INIT        11  // Initialize mask system
#define MASK_FUNC_SPRITE      13  // Apply mask to sprite: param_x=left_x, param_y=top_y, param_a/b=sprite_addr
#define MASK_FUNC_LOAD_DATA   14  // Load mask data from view bank: param_a=bank, param_b=1 to load/0 to disable

// Room bundle module function IDs
#define BUNDLE_FUNC_LOAD      16  // Load bundle: param_x=bundle_ptr, param_y=info_ptr (can be 0)

// Scroll module function IDs (Bank 4 - basic scroll)
#define SCROLL_FUNC_INIT      17  // Initialize raster IRQ for scroll reset
#define SCROLL_FUNC_SET_FINE  18  // Set fine scroll value (0-7): param_a=value
#define SCROLL_FUNC_APPLY     19  // Apply scroll value to VIC

// Scroll module function IDs (Bank 8 - coarse scroll)
// Note: Bank 8 uses its own function IDs starting from 0
#define SCROLL8_FUNC_LOAD_COL 2   // Load column from buffer: param_a=column(0-39), param_x=source_ptr
#define SCROLL8_FUNC_UPDATE   3   // Update scroll: param_x=actor_x, param_y=room_width, param_a=enabled
#define SCROLL8_FUNC_LOAD_WIDE 12 // Load wide column: param_a=wide_col(0-79), param_b=screen_col(0-39)
#define SCROLL8_FUNC_INSTALL_HELPER 13 // Install RAM helper for wide column loading
// 14 (SCROLL8_FUNC_LOAD_WIDE_MASK) retired: the wide-mask loader is Bank 18's ROOMLOAD_FUNC_MASK_WIDE
#define SCROLL8_FUNC_LIGHT_COL 14 // lights (GAME_LIGHTS only): a wide column's screen+colour RAM, no bitmap
#define SCROLL8_FUNC_LOAD_COL_INDEX 15 // Load column index from ROMH: param_a=scumm_id

// ============================================================================
// ROM call macros (for RAM-side code)
// ============================================================================

// Low-level: bank in, call function at fixed address, bank out
#define ROM_BANK_IN(bank) do { \
    *(volatile u8*)EASYFLASH_BANK = (bank); \
    *(volatile u8*)EASYFLASH_CONTROL = EF_16K_MODE; \
} while(0)

#define ROM_BANK_OUT() do { \
    *(volatile u8*)EASYFLASH_CONTROL = EF_KILL; \
} while(0)

// Jump table is at $8000, each entry is 3 bytes (JMP xxxx)
#define ROM_JUMP_TABLE  0x8000

// Call a ROM function by index
// Pass function ID in param block, call dispatcher at $8000
typedef void (*rom_void_func)(void);
#define ROM_ENTRY_POINT  0x8000

// Set function ID and call ROM dispatcher
#define ROM_CALL(func_id) do { \
    rom_params->param_d = (func_id); \
    ((rom_void_func)ROM_ENTRY_POINT)(); \
} while(0)

// ============================================================================
// RAM-side wrapper functions (defined in romcall.c)
// ============================================================================

// (rom_actor_* wrappers + actor_needs_update dead-stripped — no
// callers; ACTOR_FUNC_* implementations remain in bmpactor_rom.bin.)

// ============================================================================
// Mask module wrappers (defined in romcall.c)
// ============================================================================

// Initialize mask system
void rom_mask_init(void);

// Apply mask to sprite data at given position
// sprite_x: LEFT edge of sprite in game coordinates (0-319)
// sprite_y: TOP edge of sprite in game coordinates (0-143)
// sprite_addr: address of 64-byte sprite data in RAM (modified in place)
void rom_mask_sprite(int sprite_x, int sprite_y, u8* sprite_addr);

// Load mask data from view bank to RAM buffer
// view_bank: ROM bank containing view data (1 or 2)
// enable: 1 to load and enable masking, 0 to disable masking
void rom_mask_load_data(u8 view_bank, u8 enable);

// Mask-compression spike: decode a ZX0 stream already staged in RAM (src) into
// dst, via Bank 18's zx0_decompress_raw (both operands are low RAM).
void __fastcall__ rom_zx0_decode_raw(const u8* src, u8* dst);

// Wide mask loading: game/load_wide_mask.s -> Bank 18 gfx/mask_wide_rom.s
// (ROOMLOAD_FUNC_MASK_WIDE; column-format masks in a rolling 20-column window).

// ============================================================================
// Room bundle module wrappers (defined in romcall.c)
// ============================================================================

// Validate a room bundle header
// Returns 1 if valid, 0 if invalid
u8 rom_bundle_validate(const u8* bundle_data);

// Load a room bundle from memory
// Sets up current_room_objects and current_walkdata
// Returns 1 on success, 0 on failure
// info can be NULL if not needed
u8 rom_bundle_load(const u8* bundle_data, void* info);

// ============================================================================
// Scroll module wrappers (defined in romcall.c)
// ============================================================================

// (rom_scroll_init/set_fine/apply_fine/load_column wrappers and the phantom
// rom_scroll_coarse_left/right decls dead-stripped — no callers.)

// Update scroll state based on actor position (called each frame)
// Handles smooth scrolling, coarse scroll triggers, and VIC register update
// actor_x: current actor X position in game coordinates
// room_width: width of current room in pixels
// enabled: 1 to enable scrolling, 0 to disable
// Returns fine scroll value (0-7) in result
void rom_scroll_update(int actor_x, int room_width, u8 enabled);

// Load a column from wide view ROM directly to screen
// wide_col: column in wide view (0-79)
// screen_col: which screen column to write (0-39)
// Uses wide_view_base_bank to select which ROM banks contain the data
void rom_scroll_load_wide_col(u8 wide_col, u8 screen_col);

// Object-image draw (src/gfx/objimg_draw.s). Draws default-ON object patches
// from the cart's "OG" index onto the live bitmap.
//   objimg_draw_room()   — all visible cells (room entry / full redraw); the
//                          per-cell screen column tracks the current scroll.
//   objimg_draw_column() — only cells whose GLOBAL column == global_col, used
//                          to repaint a single freshly-exposed column after a
//                          coarse scroll (see rom_scroll_load_wide_col).
//   objimg_draw_object() — blit one object by obj_id, ignoring its default-ON
//                          bit; used for runtime setState reveals (door opens,
//                          item appears). Caller gates on drawn = state&0x0F.
void objimg_draw_room(void);
void objimg_draw_column(u8 global_col);
void objimg_draw_object(u16 obj_id);
//   objimg_erase_object() — restore the background under one object's cells
//                          (blit each cell's background half), to erase a
//                          now-hidden object. Caller gates on state&0x0F==0.
void objimg_erase_object(u16 obj_id);

// Install RAM helper for wide column loading (call once at startup)
void rom_scroll_install_helper(void);

// Load wide mask slice to mask buffer
// byte_offset: column position in each row, typically scroll_x >> 3
// enable: 1 to load and enable masking, 0 to disable
// mask_bank: bank containing wide mask data (e.g., 11 for dock, 16 for room 33)
// NOTE: bytes_per_row must be set in rom_params->param_e before calling
void rom_mask_load_wide(u8 byte_offset, u8 enable, u8 mask_bank, u8 old_offset);

// Copy a cursor sprite to SPRITE_BASE ($0800). The bitmaps live in Bank 8
// RODATA. which: 0=crosshair, 1=snail.
void rom_scroll_copy_cursor(u8 which);

// Note: Wide mask helper is installed by rom_scroll_install_helper()

// Scroll state in fixed RAM (read-only from game code)
#define scroll_x      (*(volatile u16*)0xCFEA)

// Direct access to scroll value (at fixed RAM address)
#define scroll_fine (*(volatile u8*)0xCFEF)

// Coarse scroll position (column offset 0-39)
#define scroll_coarse (*(volatile u8*)0xCFEE)

// ============================================================================
// VM module wrappers (defined in romcall.c)
// ============================================================================

// Initialize VM state (clears globals and script slots)
void rom_vm_init(void);

// Scheduler tick - update delays/waits and run active scripts
void rom_vm_tick(void);

// Start a script in the specified slot
// slot: slot number (0-7)
// script_addr: address of script bytecode
void rom_vm_start_script(u8 slot, u16 script_addr);
// Start a global script by script_num (looked up in BANK_GSCRIPT_IDX) and
// synchronously run the new slot to its first yield/stop before returning.
// Caller stages args via Global[20..] — the converter's global-script
// prologue copies G20..G24 into Local[0..4]. On return, LAST_INIT_SLOT
// ($CFDC) = newly allocated slot, or 0xFF if the script is absent or all
// slots are busy (PARAM_A also = 0xFF). See VM_FUNC_START_GLOBAL_NESTED.
void __fastcall__ rom_vm_start_global_script_nested(u8 script_num);

// Start a room-local LS script by SCUMM script_num (must be 200+) and
// synchronously run it to its first yield/stop. Resolves script_num to
// a bundle offset via the LS table at $0C20+40 (header[40]=ls_count,
// header[41..42]=ls_table_offset). PARAM_A on return is 0xFF if the
// script isn't present in the current room bundle (caller should fall
// back to SC_004) or if slot allocation fails. See
// VM_FUNC_START_LOCAL_NESTED above.
void __fastcall__ rom_vm_start_local_script_nested(u8 script_num);

// ============================================================================
// Bmptext module wrappers (defined in romcall.c)
// ============================================================================

// Draw string at cell position, returns count of characters drawn
u8 rom_bmptext_string(u8 cx, u8 cy, const char* str, u8 color);

// Draw text segment up to 0xFF wait marker or 0x00 end
// Uses MSG_* state variables at $09CD-$09D9
// MSG_SEG_RESULT set to: 0=end of message, 1=hit wait marker
void rom_bmptext_segment(void);

// ============================================================================
// Room-load module wrappers (Bank 18, shared with bmptext)
// ============================================================================


// Run load_view() inside Bank 18.
// Caller pre-computes get_room_info() outputs (bank, flags, view_offset_hi)
// and passes them along with view_param + fullscreen; ROM call cannot
// safely call get_room_info itself because get_room_info drops the cart
// at the end and would unmap Bank 18.
// Returns the resulting view_bgcolor.
u8 rom_load_view(u8 view_param, u8 bank, u8 flags, u8 view_offset_hi,
                 u8 fullscreen);

// Run load_room_bundle()'s body inside Bank 18 (Phase C).
// Caller pre-computes get_room_info() outputs (bundle_bank, flags,
// mask_offset_hi) for the same cart-off reason as rom_load_view.
// Installs + runs the bundle copier at $0340 (via the $02AB restore
// trampoline retargeted to $0340), verifies the bundle magic, sets up
// script streaming state ($CFE3-$CFE5, $3F98-$3F9A, $0362) and parses
// the header (entry/exit scripts, room_scripts_base, ROOM_MSG_TBL).
// Returns 1 on success, 0 on bad magic.  Caller still extracts
// room_width from the header and runs rom_bundle_load afterwards —
// both need MAIN (rom_bundle_load is its own ROM call into Bank 4).
u8 rom_load_room_bundle(u8 bank, u8 flags, u8 mask_offset_hi);

// Conversation/dialogue module (Bank 18 ROML).
// ui_draw_arrow body. direction: 0=up, 1=down.
void rom_conv_draw_arrow(u8 row, u8 col, u8 direction, u8 color);

// fetch_dialogue_message's global-script batch reader.
// Reads DLG_SOURCE_* + msg_id, writes the message string to MSG_BUFFER.
// Caller must have set DLG_SOURCE_BANK != 0 (global path).
void rom_conv_fetch_global(u8 msg_id);

// ui_recolor_option body. Recolors dialogue option
// `option_idx` in Color RAM only (hover highlight). Pure RAM leaf.
void rom_conv_recolor_option(u8 option_idx, u8 color);

// ============================================================================
// Object Name Bank wrappers (defined in romcall.c)
// ============================================================================

// Get object name from ROM name bank
// Returns pointer to RAM buffer containing name (32 bytes at $03C0)
// Returns NULL if object not found
// obj_id: SCUMM object ID (16-bit)
// room_id: current room number
const char* rom_get_object_name(u16 obj_id, u8 room_id);

// Copy bytes from name bank ROM to RAM (bank-switch safe)
extern void name_copy(u16 rom_offset, u8* dest, u8 count);

// Evaluate pending classOfIs request ($3F73-$3F7B).
// Reads class table from name bank, evaluates class bytes with OR semantics.
extern void eval_classofis(void);

// MAINCALL vector indices — keep in lockstep with the .addr table in
// rom/romcall_asm.s AND the equates in vm/vm_slot_helpers.s.
#define MAINCALL_IDX_CLASSOFIS  0
#define MAINCALL_IDX_GETSTATE   1
#define MAINCALL_IDX_FINDOBJ    2
#define MAINCALL_IDX_INVCOUNT   3
#define MAINCALL_IDX_FINDINV    4
#define MAINCALL_IDX_GETACTOR   5
#define MAINCALL_IDX_ACTORFROMPOS 6

// RAM buffer for object name (32 bytes)
#define OBJ_NAME_BUFFER   0x03C0
#define OBJ_NAME_MAX_LEN  31

// Get room message from ROM message bank (shares Bank 25 with names)
// Returns pointer to RAM buffer containing message (128 bytes at $C100)
// Returns NULL if message not found
// room_id: current room number
// msg_id: message index (0-based)
const char* rom_get_room_message(u8 room_id, u8 msg_id);

// RAM buffer for message (164 bytes at $CE20-$CEC3)
// Located in gap between VM globals ($CC20-$CE1F) and ROM params ($CF00).
// Previously at $035C which overlapped sprite mask temp buffer ($0340-$03BF).
#define MSG_BUFFER        0xCE20
#define MSG_BUFFER_SIZE   164

// Fetch a dialogue message, handling both room messages and global script messages.
// If DLG_SOURCE_BANK == 0, fetches from Bank 25 room messages (normal path).
// If DLG_SOURCE_BANK > 0, fetches from global script inline messages in ROM.
// Returns pointer to MSG_BUFFER (or rom_get_room_message result).
const char* fetch_dialogue_message(u8 msg_id);

// ============================================================================
// Walkbox module function IDs (Bank 8, IDs 5-11)
// ============================================================================
#define WALK_FUNC_INIT        5
#define WALK_FUNC_FIND_BOX    6
#define WALK_FUNC_IS_WALKABLE 7
#define WALK_FUNC_FIND_PATH   8
#define WALK_FUNC_SNAP        9
#define WALK_FUNC_START       10
#define WALK_FUNC_UPDATE      11
#define WALK_FUNC_FIND_EGO_BOX 16  // ego getActorWalkBox: stored box first
#define WALK_FUNC_ADJUST_POS  21
// The NPC slots' stored walkbox (gfx/walkbox_asm.s _walk_npc_box_impl;
// called through game/npc_box.s).  PARAM_SLOT = slot 0/1 or 2 = both.
#define WALK_FUNC_NPC_BOX     22

// ============================================================================
// Walkbox module wrappers (defined in romcall.c)
// ============================================================================

// Which actor a walk call is routing.  ScummVM's adjustXYToBeInBox and the
// box-flag tests need isPlayer() to honour kBoxPlayerOnly ($20): a box
// flagged kBoxInvisible|kBoxPlayerOnly ($A0) is off-limits to the PLAYER but
// walkable by every other actor — room 30's entry script fences Guybrush out
// of the space behind the shop counter exactly that way, and treating $80 as
// a blanket lock dragged the storekeeper's spawn snap 28 px to its left.
// gfx/walkbox_asm.s box_locked compares this against Var[VAR_EGO]; 0 means
// "not stated" and reads as the player, so any path that forgets to stage an
// id keeps the old, stricter behaviour.  Staged by the two functions
// every walk path already routes through with an actor id in hand —
// actor_ignores_boxes() (placement: _ego_adjust_pos, npc_snap_slotN) and
// apply_actor_speed_to_slot() (every NPC walk start) — plus an explicit
// `= 0` on the ego walk/step/snap paths.
#define WALK_ACTOR_ID         0xDFAD
#define walk_actor_id         (*(volatile u8*)WALK_ACTOR_ID)

// Initialize walk state
void rom_walk_init(void);

// Find which walkbox contains a point, returns NO_BOX (255) if none
u8 rom_walk_find_box(int x, int y);
u8 rom_walk_find_ego_box(int x, int y);  // ego: walker's stored box first

// Snap coordinates to nearest walkable point (slot-agnostic — pure point math)
void rom_walk_snap(int* x, int* y);

// ScummVM Actor::adjustActorPos — move (*x,*y) into a walkbox (no-op when it
// is already inside one) and return that box, or NO_BOX when the room has no
// walkdata.  Placement-time counterpart of rom_walk_snap: quad-faithful
// (containment tested with the real box polygon, not its bounding box), so a
// caller may rely on rom_walk_find_box hitting afterwards.
u8 rom_walk_adjust_pos(int* x, int* y);

// Start walking to target position. slot 0 = ego, 1..2 = NPC slots.
void rom_walk_start(unsigned char slot, int target_x, int target_y,
                    int* actor_x, int* actor_y);

// Update walk state, returns 1 if still walking, 0 if arrived. slot as above.
u8 rom_walk_update(unsigned char slot, int* actor_x, int* actor_y);

// Reinstall refill routine at $031C (destroyed by load_view's ROM copier at $0300)
void rom_reinstall_refill(void);
void rom_ensure_name_helper(void);

// Walk state at fixed RAM address — reflects the *currently loaded* slot
// in the walker's working set (see ACTIVE_WALK_SLOT in walkbox_asm.s).
#define walk_active (*(volatile u8*)0xCF74)

// Box flags (locked/unlocked) - 64 bytes at $186E-$18AD (persistent per-room).
// Set by VM OP_SETBOXFLAGS, checked by walkbox pathfinder.
// Non-swept: between COL_SLOT_TABLE ($17CE-$186D) and the mask loader stub ($18AE).
#define BOX_FLAGS_BASE        0x186E

// ============================================================================
// Mask data buffer location (must match mask_sprite.s)
// ============================================================================
// IMPORTANT: Must use $C000, NOT $A000!
// In 16K cart mode, ROMH shadows $A000-$BFFF even when BASIC banked out.
#define MASK_BUFFER_ADDR    0xC000  // $C000-$CEFF (params at $CF00)

#endif // ROMCALL_H
