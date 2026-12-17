// SCUMM64 SCUMM VM Interpreter - ROM Module (Bank 17)
// Phase 3: Control flow (14 opcodes: Phase 1-2 + JMP, JZ, JNZ)
//
// Memory Layout:
//   $C7D0-$C7FF (48 bytes): globals[0..23] - 24 most-used variables
//   $C8D0-$C8FF (48 bytes): VM state (eval stack, script slots, etc.)
//
// This module runs from ROM - no writable static data allowed!
// KEY CONSTRAINTS (from cc65-gotchas.md):
//   - No local variables (use volatile memory reads)
//   - Constant array indices only (unroll loops)
//   - No cc65 runtime calls

#include "mi64_types.h"
#include "romcall.h"

// ============================================================================
// VM State Memory Map (in RAM, accessed via pointers)
// ============================================================================

// Globals area: 256 x 16-bit values = 512 bytes at $CC20-$CE1F
#define VM_GLOBALS_ADDR   0xCC20

// VM state area: 48 bytes at $CF20-$CF5F
// NOTE: Cannot use $C8D0 - wide mask buffer ($C000-$C8FE) overlaps!
//       Cannot use $CEB0 - bundle RAM ($CC20-$CEFF) overlaps!
#define VM_STATE_ADDR     0xCF20

// Eval stack: 8 x 16-bit = 16 bytes at $40AC-$40BB (MAIN VMSTATE)
#define VM_EVAL_STACK     0x40AC
#define VM_STACK_PTR      0xCF30   // 1 byte

// Script slots: 8 total
// Slots 0-3: 4 x 7 bytes = 28 bytes at $CF31-$CF4C
// Slots 4-7: 4 x 7 bytes = 28 bytes at $4060-$407B (MAIN VMSTATE)
// Each slot: pc(2), state(1), wait_type(1), wait_param(2), locals_idx(1)
#define VM_SLOTS_ADDR     0xCF31
#define VM_SLOTS_HI_ADDR  0x4060
#define VM_SLOT_SIZE      7
#define VM_NUM_SLOTS      16

// Active slot index: 1 byte at $CF4D
#define VM_ACTIVE_SLOT    0xCF4D

// Reserved: $CF4E-$CF5F

// ============================================================================
// Slot state constants
// ============================================================================

#define SLOT_INACTIVE  0
#define SLOT_RUNNING   1
#define SLOT_WAITING   2
#define SLOT_DELAYED   3

// ============================================================================
// Opcode definitions
// ============================================================================

// Phase 1: Core opcodes (internal - not SCUMM-compatible)
#define OP_NOP   0x00   // No operation
#define OP_LDI   0x10   // Push immediate word to stack
#define OP_LDG   0x0A   // Push global[n] to stack (was 0x11, moved to avoid animateCostume conflict)
#define OP_STG   0x15   // Pop stack to global[n]

// Phase 2: Arithmetic and comparison (internal)
#define OP_ADD   0x1B   // Pop a,b; push a+b
#define OP_SUB   0x2C   // Pop a,b; push b-a (moved from 0x1C to avoid startSound collision)
#define OP_MUL   0x1D   // Pop a,b; push a*b
#define OP_EQ    0x20   // Pop a,b; push (a==b)
#define OP_NE    0x21   // Pop a,b; push (a!=b)
#define OP_LT    0x22   // Pop a,b; push (b<a) (note: stack order)
#define OP_GT    0x23   // Pop a,b; push (b>a) (note: stack order)

// Phase 3: Control flow - SCUMM-compatible
#define OP_JMP   0x18   // goto: Unconditional jump to address (SCUMM 0x18)
#define OP_JZ    0x03   // Jump if top of stack == 0 (pops value)
#define OP_JNZ   0x04   // Jump if top of stack != 0 (pops value)

// Phase 4: Scheduler - SCUMM-compatible
#define OP_YIELD 0x80   // breakHere: Yield to scheduler (SCUMM 0x80)
#define OP_DELAY 0x2E   // delay: Delay N frames (SCUMM 0x2E)
#define OP_STOP  0xA0   // stopObjectCode: Halt execution (SCUMM 0xA0)

// Phase 5: Game integration - SCUMM-compatible where possible
#define OP_LDROOM   0x30  // Load room: room_id spawn_x(16) spawn_y(16) - SCUMM64 specific
#define OP_SET_EGO_WALKTO 0x2F  // Stage loadRoomWithEgo's walk dest into
                                // VM_WALK_X/Y for the next OP_LDROOM:
                                // x(16) y(16).  Replaces the old STG 252/253
                                // staging, which aliased the remap targets
                                // for SCUMM Var[142]/Var[144] (the banana
                                // counter).  See the handler.
#define OP_WALKTO   0x9E  // walkActorTo: x(16) y(16) (SCUMM 0x9E)
#define OP_PRINT    0x50  // Display message: msg_id - legacy, use 0x14 for SCUMM
#define OP_PRINTEGO 0x52  // Display ego speech: msg_id - legacy, use 0xD8 for SCUMM
#define OP_PRINT_AT 0x42  // In-bitmap label: col row color msg_id (5 bytes total)
#define OP_PRINT_GLYPH 0xB8 // label in the game's charset: pops x y colour [obj]; flags len text[len]
#define OP_TEXT_SLOT 0xBA   // slot-0 text position: [x y] flags
#define OP_DRAW_BOX    0xB9 // drawBox: pops x1 y1 x2 y2 colour (1 byte)
#define OP_MSGHI    0x57  // msg-id high-byte prefix: hi - sets MSGID_HI_FETCH
                          // for the next PRINT/DIALOGUE opcode (oversized global
                          // script SC_056).
                          // low-5-bits 0x11 avoid the var-base handlers (0x53's
                          // 0x13 collided with ACTOROPS — caught by check_opcode_map.py)

// Phase 11: SCUMM-compatible actor opcodes (base opcodes for v5 encoding)
#define OP_PRINT_BASE    0x14  // print base: actor(B,bit7), msg_id(B,bit6) - simplified from SCUMM text
#define OP_PRINTEGO_SCUMM 0xD8  // printEgo(text): msg_id - uses ego's talk color (no var encoding)
#define OP_ACTOROPS_BASE 0x13  // actorOps base: actor(B,bit7), sub_op, params (sub_op always immediate)

// ActorOps sub-operations
// SCUMM v5 actor sub-ops (numbering matches ScummVM o5_actorOps case switch,
// after the v4→v5 convertTable remap in scumm_disasm.py). Only TALKCOLOR is
// functionally implemented; the rest are payload-skip stubs so scripts that
// emit them execute cleanly. Payload sizes must match ScummVM exactly, or
// the sub-op stream desyncs and subsequent bytecode is misinterpreted.
#define ACTOROPS_DUMMY         0x00  // 1 byte
#define ACTOROPS_COSTUME       0x01  // 1 byte
#define ACTOROPS_STEP_DIST     0x02  // 2 bytes (x_speed, y_speed)
#define ACTOROPS_SOUND         0x03  // 1 byte
#define ACTOROPS_WALKANIM      0x04  // 1 byte
#define ACTOROPS_TALKANIM      0x05  // 2 bytes (start_frame, stop_frame)
#define ACTOROPS_STANDANIM     0x06  // 1 byte
#define ACTOROPS_ANIMATION     0x07  // 3 bytes
#define ACTOROPS_INIT          0x08  // 0 bytes — SO_DEFAULT / initActor(0)
#define ACTOROPS_ELEVATION     0x09  // 2 bytes (word)
#define ACTOROPS_ANIM_DEFAULT  0x0A  // 0 bytes
#define ACTOROPS_PALETTE       0x0B  // 2 bytes (slot, color)
#define ACTOROPS_TALKCOLOR     0x0C  // 1 byte — implemented
#define ACTOROPS_NAME          0x0D  // null-terminated string
#define ACTOROPS_INIT_ANIM     0x0E  // 1 byte
#define ACTOROPS_WIDTH         0x10  // 1 byte
#define ACTOROPS_SCALE         0x11  // 2 bytes (v5) / 1 byte (v4)
#define ACTOROPS_NEVER_ZCLIP   0x12  // 0 bytes
#define ACTOROPS_ALWAYS_ZCLIP  0x13  // 1 byte
#define ACTOROPS_IGNORE_BOXES  0x14  // 0 bytes
#define ACTOROPS_FOLLOW_BOXES  0x15  // 0 bytes
#define ACTOROPS_ANIM_SPEED    0x16  // 1 byte
#define ACTOROPS_SHADOW        0x17  // 1 byte

// EGA palette index -> closest C64 colour, for actorOps TalkColor and
// Palette (see the TALKCOLOR arm for the references and the two misfits).
const u8 ega_to_c64[16] = {
     0,  /*  0 black       → 0  black       */
     6,  /*  1 blue        → 6  blue        */
     5,  /*  2 green       → 5  green       */
     3,  /*  3 cyan        → 3  cyan        */
     2,  /*  4 red         → 2  red         */
     4,  /*  5 magenta     → 4  purple      */
     9,  /*  6 brown       → 9  brown       */
    15,  /*  7 light grey  → 15 light grey  */
    11,  /*  8 dark grey   → 11 dark grey   */
    14,  /*  9 light blue  → 14 light blue  */
    13,  /* 10 light green → 13 light green */
     3,  /* 11 light cyan  → 3  cyan        */
    10,  /* 12 light red   → 10 light red   */
    10,  /* 13 light mag   → 10 light red   */
     7,  /* 14 yellow      → 7  yellow      */
     1,  /* 15 white       → 1  white       */
};

#if GAME_ACTOR_PALETTE
// actorOps Costume / Palette halves of the actor palette (romcall.h
// VM_ACTOR_SPRSRC / ACTOR_SPRCOL), hand-coded in vm/vm_fetch.s next to the
// costume -> main-colour table build_crt fills (cc65 spent ~3x the bytes).
extern void __fastcall__ vm_costume_palette(u8 costume);
extern void vm_actor_palette(void);
#endif
// actorOps TalkAnimNr / Init+AnimDefault halves of the per-actor talk chores
// (romcall.h ACTOR_TALK_START/STOP), hand-coded in vm/vm_fetch.s.
extern void vm_actor_talkanim(void);
extern void vm_actor_talk_default(void);
// actorOps, whole opcode (vm/vm_fetch.s).
extern void vm_op_actorops(void);
// Script-start opcodes (vm/vm_slot_helpers.s): return 1 = all slots busy
// (YIELD_YIELD set, PC not advanced), 0 = done.
extern u8 vm_op_call(void);
extern u8 vm_op_start_global(void);
extern u8 vm_op_start_script_v(void);
extern void vm_op_chain_global(void);
#if GAME_LABEL_VAR_POS
extern void vm_print_at_var_pos(void);
#endif

// Phase 13: Local variables (per-slot storage)
#define OP_LDL   0x0B   // Push local[n] to stack
#define OP_STL   0x06   // Pop stack to local[n]

// Phase 14: Actor position queries
#define OP_GETACTX  0x43  // Get actor X: actor_id -> push X to stack (wait-for-result)
#define OP_GETACTY  0x44  // Get actor Y: actor_id -> push Y to stack (wait-for-result)
#define OP_GETACTX_V 0xC3 // getActorX var-form: actor via Global[var_idx] (3 bytes)
#define OP_GETACTY_V 0xC4 // getActorY var-form: actor via Global[var_idx] (3 bytes)
// 0x45/0xC5 were OP_LDBITVAR, whose dispatch came out as
// unreachable (the converter emits packed-bit reads via emit_bit_read,
// never this opcode).  Reclaimed for getActorFacing: it was the
// only literal/var-form pair left whose low 5 bits hit no var-form base.
#define OP_GETACTFACING   0x45  // getActorFacing: actor_id (byte) -> push facing (query=7)
#define OP_GETACTFACING_V 0xC5  // ...actor via Global[var_idx] (3 bytes: op, var_lo, var_hi)
#define OP_SETOBJNAME 0x46  // Set object name override: obj_lo obj_hi msg_id (fire-and-forget)
#define OP_WALKDIST 0x47  // walkActorToActor dist prefix: 2 bytes (op, mi64_dist).
#define OP_LDL_INDEXED 0xA4  // Local[base + pop]: 5 bytes (op, base, ext_lo, ext_hi, ext_cnt) — body in Bank 18 ROMH
#define OP_STL_INDEXED 0xA5  // Local[base + pop] = pop: 5 bytes, same layout (vm/conv_local_indexed.s)
#define OP_LDTAB       0xA6  // push table[pop]: 2+2n bytes (op, n, word*n) — constant local arrays, same body
#define OP_LOCALS      0xA7  // 1 byte: give this slot a Local[7+] frame (vm_slot_helpers.s _vm_op_locals)
                           // Stores dist in VM_WALKOBJ_DIST ($FFBE); the next
                           // WALKOBJ's MAIN drain applies +/-dist, empties it ($FF).
                           // (0x47 was OP_STBITVAR, unreachable since 2026-05-17.)

// Phase 18: isScriptRunning and variable-ref object ops
#define OP_IS_SCRIPT_RUNNING 0x41  // isScriptRunning: script_num -> push 0/1 to stack
#define OP_SETSTATE_VAR 0x48  // setState(stack_obj, state): pop obj_id, set state
#define OP_DRAW_OBJECT_V 0x54 // drawObject(<stack obj>, x, y): the reposition form
                              // for a VARIABLE object (MI1 hell maze LS_213's park).
                              // Bytecode: 0x54 pad pad x_lo x_hi y (6 bytes) — same
                              // layout as 0x05 so both share one handler; the obj
                              // bytes are ignored and the id is popped instead.
#define OP_GETSTATE_VAR 0x4A  // getState(stack_obj): pop obj_id, push state (wait-for-result)
#define OP_SETOWN_VAR   0x4B  // setOwnerOf(stack_obj, owner): pop obj_id, set owner
#define OP_GETOWN_VAR   0x4C  // getOwnerOf(stack_obj): pop obj_id, push owner (wait-for-result)
#define OP_PICKUP_VAR   0x4D  // pickupObject(stack_obj): pop obj_id, pick up

// Phase 15: Camera/scroll control
#define OP_PANCAMERA  0x12  // Pan camera to X: x_lo x_hi (3 bytes, sets panning)
#define OP_SETCAMERA  0x38  // Set camera instantly: x_lo x_hi (3 bytes, pending for game loop)
#define OP_ROOMSCROLL 0x39  // Set scroll bounds: min_lo min_hi max_lo max_hi (5 bytes)
#define OP_FOLLOWCAM  0x3B  // Follow actor: actor_id (2 bytes)
#define OP_SETSCREEN  0x74  // setScreen(top, bottom): 3 bytes.  In SCUMM64 only
                            // toggles room_fullscreen (bottom>=200 → 1).
// WaitForCamera: sub-op 0x02 of OP_WAIT (0xAE)
#define WAIT_CAMERA_SUBOP 0x02
// WaitForSentence: sub-op 0x03 of OP_WAIT (0xAE) — block until SC_002 done
#define WAIT_SENTENCE_SUBOP 0x03

// Phase 7: High-priority gaps (internal)
#define OP_INCG     0x17  // Increment global[n]
#define OP_DECG     0x19  // Decrement global[n] (moved from 0x18 - now used by JMP)
#define OP_LE       0x24  // Pop a,b; push (b<=a)
#define OP_GE       0x25  // Pop a,b; push (b>=a)
// OP_AND 0x26 retired: never emitted by the converter.
// OP_OR 0x27 retired: never emitted by the converter.
// OP_NOT 0x28 retired: never emitted by the converter.
#define OP_BAND     0x01  // Bitwise AND: pop a,b; push (a & b)
#define OP_BOR      0x02  // Bitwise OR: pop a,b; push (a | b)

// Phase 7 continued: Script control and utilities
#define OP_CALL     0x2A  // Start script at offset (finds free slot)
#define OP_CALL_BG  0x63  // Start script at offset, freeze-proof (SCUMM startScriptQuick/F)
// Recursive variants (SCUMM startScript opcode bit 0x40): same 4-byte layout,
// but the slot allocation skips the duplicate-kill so multiple instances of
// the same script id COEXIST (ScummVM runScript: `if (!recursive)
// stopScript(script)`).  Implemented with zero new state: the arm stages
// INIT_SCRIPT_ID=0 (vm_find_and_init_slot's existing no-kill sentinel, used
// by room-object verb scripts) and patches the real id into
// SCRIPT_ID_TABLE[LAST_INIT_SLOT] right after allocation — so stopScript /
// isScriptRunning still see the id.  MI1: jail cells x3, hellcliff fires x4,
// bar patron ping-pongs, mansion dog feeds (converter emits these only for
// SCUMM sources with bit 0x40 set).
#define OP_CALL_REC     0xAA
#define OP_CALL_BG_REC  0xE3
// _vm_op_call decodes REC from opcode bit 7 and BG from bit 6.
#if OP_CALL != 0x2A || OP_CALL_BG != 0x63 || OP_CALL_REC != 0xAA || OP_CALL_BG_REC != 0xE3
#error vm_slot_helpers.s _vm_op_call assumes CALL $2A / BG $63 / REC $AA / BG_REC $E3
#endif
#define OP_RAND     0x16  // Push random number 0..max onto stack (literal max)
#define OP_RAND_V   0x96  // Same, with max popped from eval stack (var-form,
                          // ScummVM v5 PARAM_1=var bit on OP_RAND).
                          // Bit 7 of the opcode is the dispatch flag.
#define OP_DIV      0x1A  // Pop a,b; push b/a (integer division)
// OP_NEG 0x29 retired: never emitted by the converter.
#define OP_DUP      0x0C  // Duplicate top of stack
#define OP_DROP     0x0D  // Pop and discard top of stack
#define OP_MOD      0x1F  // Pop a,b; push b%a (modulo)
// XSCALE: pop a SCUMM-scale X, push the SCUMM64-scale X.  Runtime twin of the
// converter's build-time _scale_x, for the one operand class that cannot be
// scaled at build time — a SCUMM-scale value the ENGINE produces.  The only
// such value today is VAR_CAMERA_POS_X (Var[2]), which game/cam_gate.s deliberately
// keeps in SCUMM units for ScummVM parity (scripts poll `Var[2] == 160`),
// and which v4/v5 cutscenes routinely turn into walk targets and wait
// thresholds (`Var[140] = VAR_CAMERA_POS_X - 185`).  Emitted only by the
// converter, only for games whose manifest x_scale is 0.5.
#define OP_XSCALE   0x08  // Pop x (SCUMM scale); push x/2, negatives clamped to 0

// Phase 7: Game UI integration
// OP_VERBOP 0x3A retired: never emitted by the converter.

// Phase 8: Object & Inventory
#define OP_PICKUP   0x33  // Pick up object: obj_id - adds to inventory
#define OP_GETOWN   0x31  // Get object owner: obj_id -> push owner to stack
#define OP_SETOWN   0x32  // Set object owner: obj_id owner - changes ownership
#define OP_DRAW_OBJECT 0x05  // drawObject(obj, xpos, ypos): reposition obj's hit-box at runtime.
                             // Bytecode: 0x05 obj_lo obj_hi x_lo x_hi y (6 bytes).
                             // Mirrors SCUMM v3/v4 GF_SMALL_HEADER o5_drawObject form,
                             // used by metaroom entry scripts (forest room 58 paths).
#define OP_SETSTATE 0x07  // Set object state: obj_lo obj_hi state (fire-and-forget)
#define OP_GETSTATE 0x0F  // Get object state: obj_lo obj_hi -> push state to stack
// OP_FINDOBJ 0x34 retired: findObject always converts to OP_FINDOBJ_V.
#define OP_FINDOBJ_V 0x72 // findObject var-coords: op + x_var_idx(2) + y_var_idx(2) = 5 bytes.
#define OP_ACTORFROMPOS_V 0x3C // actorFromPos var-coords: same 5-byte layout as OP_FINDOBJ_V
                          // NOT 0x35 — that is OP_GETINVCOUNT, whose branch sits
                          // EARLIER in the dispatch chain and silently swallowed
                          // every actorFromPos.  check_opcode_map.py
                          // now rejects duplicate #define values in this file.
                          // Reads Global[x_idx] as x word, Global[y_idx] low byte as y.
                          // Converter emits this for findObject(Var, Var) / (Local, Local)
                          // — the SCUMM norm (VAR_VIRT_MOUSE_X/Y at runtime).

// Phase 16: Inventory queries
#define OP_GETINVCOUNT 0x35  // Get inventory count: actor_id -> push count to stack
#define OP_FINDINV     0x3D  // Find Nth inventory item: actor_id index -> push obj_id to stack
// SCUMM v5 variable-param opcodes (base opcode, use mask to match)
#define OP_WALKOBJ_BASE  0x36  // walkActorToObject base: actor(B,bit7), obj(W,bit6)
#define OP_PUTACT_BASE   0x0E  // putActor base: actor(B,bit7), x(W,bit6), y(W,bit5)

// Phase 9: Unified wait opcode - SCUMM-compatible
#define OP_WAIT     0xAE  // wait: sub_op [params] - unified wait (SCUMM 0xAE)
// Wait sub-operations (based on SCUMM v5)
#define WAIT_ACTOR   0x00  // WaitForActor: wait for actor to stop (1 byte actor param)
#define WAIT_MESSAGE 0x01  // WaitForMessage: wait for text to finish (no params)

// Phase 10: Cutscene control
#define OP_CUTSCENE    0x40  // Begin cutscene: disable input, hide cursor
#define OP_ENDCUTSCENE 0xC0  // End cutscene: enable input, show cursor

// Phase 11: Override (cutscene skip) and object scripts
#define OP_BEGINOVERRIDE 0x58  // Begin skippable section: addr_lo addr_hi - sets skip target
#define OP_ENDOVERRIDE   0x59  // End skippable section: clears override state
#define OP_STARTOBJ      0x37  // Start object script: obj_lo obj_hi verb - runs object's verb script
#define OP_STARTOBJ_V    0x6F  // Start object script: pops verb (top), obj (next) from stack

// Phase 17: Global scripts (from ROM)
#define OP_START_GLOBAL 0x2B  // Start global script: script_num (1 byte)
#define OP_START_SCRIPT_V 0x73  // Var-form startScript: pop script_num from eval stack.
                                // script_num >= 200 → bundle's LS table (room-local
                                // script LS_N).  script_num < 200 → global index
                                // (same path as OP_START_GLOBAL).  Args are passed
                                // via Global[20..N-1] like every other startScript.
#define OP_IS_SCRIPT_RUNNING_V 0x77 // Var-form isScriptRunning: pop script_num from
                                    // eval stack, push 1 if running / 0 if not.
                                    // Complement to OP_START_SCRIPT_V: any SCUMM
                                    // `isScriptRunning(VarN)` poll needs this.

// Phase 12: Dialogue opcodes (SCUMM64-specific)
#define OP_DIALOGUE_BEGIN 0xB0  // Enter dialogue mode: clear choices, hide verbs
#define OP_DIALOGUE_ADD   0xB1  // Add choice: choice_id(B) msg_id(B)
// OP_DIALOGUE_WAIT 0xB2 retired: never emitted by the converter.
#define OP_DIALOGUE_END   0xB3  // Exit dialogue mode, restore verb UI

// Phase 18: Verb dispatch opcodes
#define OP_CHAIN_LOCAL     0x4F  // Chain to room local script (same slot, keep locals)
#define OP_CHAIN_GLOBAL    0x5A  // Chain to global script (stop current, start global)
#define OP_DO_SENTENCE     0x5B  // Request default C verb dispatch, stop slot
#define OP_DO_SENTENCE_ARGS 0x55 // doSentence(verb,objA,objB) explicit args: set
#define OP_SAVE_VERBS      0x9B // saveRestoreVerbs: sub a b c (5 B); see the handler
#define OP_ACTOR_CLASS     0x9C // setClass/classOfIs of an actor class: c (2 B), actor popped
                                 // Var107/108/109 + pending, CONTINUE (no stop).
                                 // 6 bytes: op verb aLo aHi bLo bHi
#define OP_GET_VERB_ENTRY  0x5D  // Check if obj has verb handler, push 1 (simplified)
#define OP_GETACTROOM      0x5E  // Get actor's current room (wait-for-result, query=3)
#define OP_PUTACTINROOM    0x5F  // putActorInRoom: actor room (3 bytes, fire-and-forget)
#define OP_PUTACTINROOM_V  0xDF  // putActorInRoom, actor via Global[var_idx] (4 bytes: op, var_lo, var_hi, room)
#define OP_PUTACTINROOM_LV 0x78  // putActorInRoom, lit actor + var room (4 bytes: op, actor, room_var_lo, room_var_hi)
#define OP_PUTACTINROOM_VV 0x79  // putActorInRoom, var actor + var room (5 bytes: op, actor_var_lo, actor_var_hi, room_var_lo, room_var_hi)
#define OP_SETBOXFLAGS     0x60  // setBoxFlags(box, flags): set walkbox lock flags
#define OP_GETACTWALKBOX   0x61  // getActorWalkBox: actor_id -> push walkbox index (wait-for-result)
#define OP_STOP_SCRIPT     0x62  // stopScript(N): stop any slot running script N
#define OP_GETDIST         0x5C  // getDist: pop thing_a, thing_b from stack (wait-for-result)
#define OP_CLASSOFIS       0x70  // classOfIs: pop obj_id, count cls1..clsN → push 1/0 (wait-for-result)
#define OP_WALKSPEED       0x71  // setActorWalkSpeed (ego-only): 3 bytes (op, scumm_sx, scumm_sy)
#define OP_GETACTCOSTUME   0x56  // getActorCostume: actor_id (byte) → push current costume (query=6)
#define OP_GETACTCOSTUME_V 0xD6  // ...actor via Global[var_idx] (3 bytes: op, var_lo, var_hi)
#define OP_GETACTMOVING    0x75  // getActorMoving: actor_id (byte) → push moving flag (wait-for-result, query=5)
#define OP_GETACTMOVING_V  0xF5  // getActorMoving, actor via Global[var_idx] (3 bytes: op, var_lo, var_hi)
#define OP_DELAY_VAR       0x2D  // delayVariable: pop 16-bit delay from stack
// Text variable substitution: PRINT/PRINTEGO handlers snapshot VM_GLOBAL_VAL
// to $CE1E/$CE1F at PRINT time. This captures the value from the preceding STG
// before other slots can overwrite it. The renderer reads from the snapshot.

// Stubs with SCUMM v5 variable params (parse operands, do nothing)
#define OP_FACEACTOR_BASE 0x09  // faceActor base: actor(B,bit7), object(W,bit6) - stub
#define OP_ANIMCOSTUME_BASE 0x11  // animateCostume base: actor(B,bit7), anim(B,bit6) - stub
// NOTE: OP_LDG moved from 0x11 to 0x0A to avoid conflict with animateCostume

// Sound opcodes. Both are EXACT matches
// with a fixed 4-byte layout — the old masked (op & 0x1F) == 0x1C startSound
// stub (and its $7C/$7D exclusion dance) is gone; the converter emits only
// these bytes. Operand: bit 7 of the first param byte = id is a global var
// INDEX (id_lo = var idx, id_hi unused), else a 16-bit immediate.
#define OP_SOUND_CMD   0x1C  // $1C subop id_lo id_hi; subop bits0-2:
                             //   0=startSound 1=stopSound 2=stopAllSounds
#define OP_SOUND_QUERY 0x3F  // $3F flags id_lo id_hi → push isSoundRunning
#define OP_STR_COPY 0xBC     // copyString(dst, src): BC dst src (string store)
#define OP_LOADSTR_MSG 0xBD  // BD msg: room message as a template -> STRING_LOAD_BUF
#define OP_SOUND_KLUDGE 0xBB // $BB n; pops n args, answers in VAR_SOUNDRESULT
// (Bodies live in Bank 18 — vm/conv_vmops.c; the mailbox/status addresses
// they touch are the fixed EasyFlash-RAM equates of src/snd/snd_state.inc.)

// ============================================================================
// Test bytecode lives in vm_fetch.s (assembly) for correct address resolution
// cc65's address-of operator fails in ROM context - generates garbage addresses
// ============================================================================

// Assembly function to set SCRIPT_BASE - must use assembly because
// cc65's address-of operator fails in ROM context
extern void vm_init_script_base(void);

// Assembly functions for global variable access - replaces unrolled C code
// Parameters passed via VM_GLOBAL_IDX ($CF5A), VM_GLOBAL_VAL_LO/HI ($CF5B-$CF5C)
extern void vm_read_global(void);   // Reads global[idx] into VAL
extern void vm_write_global(void);  // Writes VAL to global[idx]
extern void vm_read_local(void);    // Reads local[idx] for ACTIVE_SLOT into VAL
extern void vm_write_local(void);   // Writes VAL to local[idx] for ACTIVE_SLOT
extern void vm_clear_locals(void);  // Clears all 32 bytes of local storage
// MAINCALL thunks (vm_slot_helpers.s) — call a MAIN routine synchronously
// from this bank-17 code.  The trampoline turns the cart off, JSRs the MAIN
// entry named by MAINCALL_VEC[], and restores bank 17 / 16K / $01=$37 (and
// I=1) before returning.  rom/romcall_asm.s holds the byte layout, the
// invariants and the why.
//
// These MUST be real functions, never an inline `ldx #n / jsr $DFBE`.  cc65
// dead-strips inline-asm register loads around user labels, and it did
// exactly that here: OP_CLASSOFIS compiled to a bare `jsr $DFBE` with no
// index, which would have called whatever MAINCALL_VEC[X] happened to hold.
// memory/feedback_cc65_inline_asm_dead_strip.md.
extern void mc_classofis(void);
extern void mc_getstate(void);
extern void mc_findobj(void);
extern void mc_actorfrompos(void);
extern void mc_walkflush(void);     // game/npc_walk.s drain_pending_walk via vector 7, Y=4
#if GAME_HAS_IMAGE_VERBS
extern void mc_verbimg(void);      // image verbs (game/ui_verbimg.s, plan M5.1)
#endif
extern void vm_startobj_sync(void); // OP_STARTOBJ[_V] nested start (vm_slot_helpers.s)
#if GAME_HAS_LABEL_FONT
extern void vm_print_glyph(void);  // OP_PRINT_GLYPH (vm_slot_helpers.s, plan M5.5)
extern void vm_draw_box(void);     // OP_DRAW_BOX (vm_slot_helpers.s, plan M5.4)
#endif
#if GAME_TEXT_POSITION
extern void vm_op_loadstr_msg(void);      // OP_LOADSTR_MSG (vm_fetch.s)
extern void vm_op_str_copy(void);         // OP_STR_COPY (vm_fetch.s, GAME_STRING_STORE)
extern void vm_op_text_slot(void);        // OP_TEXT_SLOT (vm_slot_helpers.s)
#if GS_TALK_ACTOR_ADDR
extern void vm_talk_actor_sync(void);     // vm_fetch.s: VAR_TALK_ACTOR = VM_MSG_ACTOR
#endif
extern void vm_text_slot_resolve(void);   // stage a speech line's anchor + row
extern void vm_text_slot_drop(void);      // discard a pending cur (print held)
#endif
extern void mc_invcount(void);
extern void mc_findinv(void);

extern void vm_eval_push(void);     // Push VAL to eval stack
extern void vm_getown_sync(void);   // getObjectOwner of VAL, in place (vm_tick_phase1.s)
extern void vm_eval_pop(void);      // Pop eval stack to VAL
extern void vm_binop_read(void);    // Read stack[SP] -> $CF54/55, stack[SP-1] -> VAL
extern void vm_binop_write(void);   // Write VAL back to stack[SP-1]

// ---------------------------------------------------------------------------
// vm_set_owner — SCUMM putOwner(), applied SYNCHRONOUSLY.
//
// pickupObject and setOwnerOf used to stage their operands in one-byte
// mailboxes ($CF95 / $CF96-$CF98) for the main loop to drain once a frame.
// A mailbox holds ONE object, but scripts routinely change several owners in
// a single VM tick, and every one but the last was silently dropped:
//   - room 14's cereal OC is `PICKUP 89; PICKUP 87; SETOWN 87,14` — the
//     cereal (89) was overwritten by the key (87) before the drain ran, so
//     the cereal could never be picked up at all;
//   - SC_119's part-2 hand-off strips the part-1 inventory with TEN
//     setOwnerOf calls in a row, of which only the last survived (which is
//     why the sword and shovel still crossed the cart seam).
// 31 room scripts across both carts hit this, plus the globals.
//
// ScummVM's putOwner is immediate and the inventory list is a derived view
// (o5_pickupObject: addObjectToInventory + putOwner + putClass + putState),
// so write the owner byte here and let the main loop rebuild the list once
// per frame off VM_INV_DIRTY.  obj_state is pinned low-RAM BSS, readable and
// writable from the VM ROM without a bank flip.
//
// Ids >= MAX_OBJECTS are room-only and have no state slot — SCUMM tracks
// their owner too, but SCUMM64's object model dropped that storage in the
// object-model migration, so those stay no-ops exactly as before.
// ---------------------------------------------------------------------------
#define OBJ_STATE_OWNER_BASE 0x1DF5   /* obj_state[0].owner; stride 2 */
#define VM_MAX_OBJECTS       236      /* game_limits.h MAX_OBJECTS */
#define VM_OWNER_PLAYER      1
// The player's actor id for pickups and printEgo: ScummVM's VAR(VAR_EGO)
// (putOwner(obj, VAR(VAR_EGO)) in o5_pickupObject; printEgo = actorTalk by
// VAR_EGO).  A game that declares VAR_EGO in boot_vars gets VAR_EGO_ADDR
// (game_limits.h) and the live value is read; MI1 only ever writes 1 there,
// Indy3 swaps in 2 (Henry, playable) and 3/6/7/8/10 in cutscenes (plan M5).
#if VAR_EGO_ADDR
#define VM_EGO_ACTOR  (*(volatile u8*)VAR_EGO_ADDR)
#else
#define VM_EGO_ACTOR  VM_OWNER_PLAYER
#endif

static void vm_set_owner(u8 obj_id, u8 owner)
{
    if (obj_id != 0 && obj_id < VM_MAX_OBJECTS) {
        (*(volatile u8*)(OBJ_STATE_OWNER_BASE + ((u16)obj_id << 1))) = owner;
        (*(volatile u8*)VM_INV_DIRTY) |= VM_INV_DIRTY_OWNER;
    }
}

// ---------------------------------------------------------------------------
// vm_set_owner16 — the VARIABLE forms (SETOWN_VAR 0x4B, PICKUP_VAR 0x4D) pop a
// FULL u16 object id into VM_GLOBAL_VAL_LO/HI.  Both used to hand vm_set_owner
// the low byte alone, and its `obj_id < VM_MAX_OBJECTS` guard then passed for
// the TRUNCATED value — so the write landed on a real but wrong slot instead
// of being the no-op the comment above promises:
//     banana 274 -> 18 / 275 -> 19  (nameless phantom inventory entries)
//     banana 298 -> 42 business card, 299 -> 43 T-shirt  (two forged items)
// The rest of the object model is already 16-bit aware here — SETSTATE_VAR
// routes hi!=0 to the EXT2 side table, and GETOWN_VAR stashes the full u16
// after an identical hi-byte-drop bug.  This closes the asymmetry.
//
// Identity-space ids (>= MAX_OBJECTS) genuinely have nowhere to store an
// owner, so they stay no-ops — but a COUNTED one.  VM_OWN_OVF saturates at
// $FF so a drop is greppable from a live machine (cf. EXT2_OVF).
// ---------------------------------------------------------------------------
#define VM_OWN_OVF VM_OWN_OVF_ADDR   /* $CB56, u8 saturating — see romcall.h */

static void vm_set_owner16(u8 owner)
{
    if ((*(volatile u8*)VM_GLOBAL_VAL_HI) == 0) {
        vm_set_owner((*(volatile u8*)VM_GLOBAL_VAL_LO), owner);
        /* lo == 0 is SCUMM's "no object", not an overflow — it is < MAX. */
        if ((*(volatile u8*)VM_GLOBAL_VAL_LO) < VM_MAX_OBJECTS)
            return;
    }
    if ((*(volatile u8*)VM_OWN_OVF) != 0xFF)
        (*(volatile u8*)VM_OWN_OVF) += 1;
}

// SCUMM v5 variable parameter fetching
// Set VM_OPCODE and VM_FETCH_OFFSET before calling these
// Result in VM_GLOBAL_VAL_LO/HI, offset advanced automatically
extern void __fastcall__ vm_fetch_byte_param(u8 mask);  // For byte params
extern void __fastcall__ vm_fetch_word_param(u8 mask);  // For word params

// Phase 1 scheduler - assembly implementation (loops over 8 slots)
extern void vm_tick_phase1(void);
// Opcode yield check (asm for cc65 ROM safety)
extern void vm_check_yield(void);
// Bit variable ops (assembly for compactness)
// vm_op_ldbitvar / vm_op_stbitvar removed (dead — see vm_fetch.s)
extern void vm_op_loadstr_lit(void); // LOADSTR_LIT: SCUMM string_ops sub-op 1
extern void vm_op_str_getchar(void); // SCUMM string_ops sub=4 on slot 29
extern void vm_op_str_setchar(void); // SCUMM string_ops sub=3 on slot 29
extern void vm_op_ldbitvar_v(void);  // LDBITVAR_V: runtime-indexed bit read
extern void vm_op_stbitvar_v(void);  // STBITVAR_V: runtime-indexed bit write
extern void vm_op_dialogue_add_dyn(void); // DIALOGUE_ADD_DYN: dynamic-text choice
#if GAME_SENTENCE_STACK
extern void vm_sent_push(void);    // vm_slot_helpers.s: a queued sentence -> the stack
#endif
#if GAME_EGO_DYNAMIC
extern void vm_ego_follow(void);   // vm_slot_helpers.s: bind FCAM_AID if playable
extern void vm_ego_sync(void);     // ... bind Var[VAR_EGO] if playable
#endif
extern void vm_op_print_dyn_var(void);    // PRINT_DYN_VAR: dynamic-text actor speech
extern void vm_op_div(void);      // DIV: pop a,b; push b/a (16-bit signed)
extern void vm_op_mul(void);      // MUL: pop a,b; push b*a (16-bit)
// Shared body for the six comparison opcodes 0x20-0x25 (vm/vm_cmpops.s).
// Pops, compares (signed on hi, unsigned on lo), pushes 0/1 and advances the
// PC itself — callers must NOT also advance.
extern void vm_cmp_impl(void);
extern void vm_addsub_impl(void);  // ADD/SUB: pop a,b; push b+a / b-a; advances PC
extern void vm_op_mod(void);      // MOD: pop a,b; push b%a
extern void vm_op_band(void);     // BAND: pop a,b; push (a & b) bitwise
extern void vm_op_bor(void);      // BOR: pop a,b; push (a | b) bitwise
extern void vm_op_clear_text(void); // CLEAR_TEXT: set VERBOP_CLEAR_TEXT command
// DRAW_OBJECT (0x05) body relocated to Bank 18 (gfx/conv_drawobj.s);
// dispatched inline via the $1D00 trampoline — no Bank-17 extern needed.
extern void vm_op_actor_class(void); // ACTOR_CLASS: vm_fetch.s
extern void vm_op_verb_off(void);   // VERB_OFF: set VERBOP_VERB_OFF command
extern void vm_op_dlg_print_ego(void); // DLG_PRINT_EGO: print ego msg from C state
extern void vm_op_ldg_indexed(void);  // LDG_INDEXED: pop index, push globals[base+index]
extern void vm_op_stg_indexed(void);  // STG_INDEXED: pop index, pop val, store globals[base+index]
extern void vm_op_lda_indexed(void);  // LDA_INDEXED: pop index, push RAM_array[index]
extern void vm_op_sta_indexed(void);  // STA_INDEXED: pop index, pop val, store RAM_array[index]
// Byte comparison (asm for cc65 ROM safety - avoids runtime calls for > <)
// Compares TEMP_RESULT_LO vs TEMP_RESULT_HI, sets CMP_RESULT ($CFF8)
// Result: 1 = LO > HI, 0 = EQ, 0xFF = LO < HI
extern void vm_byte_cmp(void);
#define CMP_RESULT (*(volatile u8*)0xCFF8)

// Slot dispatch helpers - assembly (table-based lookup for 8 slots)
extern void __fastcall__ vm_set_slot_state(u8 state);  // Sets STATE + WAIT_TYPE for ACTIVE_SLOT
extern u8 vm_get_slot_bank(void);      // Returns bank byte for ACTIVE_SLOT
extern void vm_get_slot_rom_off(void); // Returns ROM offset in VM_GLOBAL_VAL
extern void vm_get_slot_msg_off(void); // Returns msg offset in VM_GLOBAL_VAL
// vm_slot_push_pending removed — Phase 2: results pushed directly to save areas
extern u8 vm_find_and_init_slot(void);  // Find free slot, init it. Returns 0=ok, 1=busy
extern void __fastcall__ gscript_fill_buffer(u8 slot_idx);   // Initial buffer fill (carry-safe asm)
extern void __fastcall__ gscript_check_refill(u8 slot_idx);  // Refill check + conditional refill (carry-safe asm)
extern void vm_is_script_running(void); // Check if script_id ($CFE0) is running in any slot
extern void vm_stop_script(void);      // Stop any slot running script_id ($CFE0)
extern void vm_slot_stop(void);        // Clear PC/STATE/bank/SCRIPT_ID for ACTIVE_SLOT
extern u8 vm_putact_enqueue(void);     // Enqueue PUTACT entry from $CF56/$02ED-$02EF;
                                       // 0 = enqueued, 1 = queue full (retry, no PC advance)
extern void vm_set_box_flags(void);    // OP_SETBOXFLAGS: full handler in asm
extern void vm_handle_putactinroom(void); // OP_PUTACTINROOM: full handler in asm
extern void vm_handle_putactinroom_v(void); // OP_PUTACTINROOM_V: var-actor variant (asm)
extern void vm_handle_putactinroom_lv(void); // OP_PUTACTINROOM_LV: lit-actor, var-room (asm)
extern void vm_handle_putactinroom_vv(void); // OP_PUTACTINROOM_VV: var-actor, var-room (asm)
extern void vm_handle_stop_script(void);  // OP_STOP_SCRIPT: full handler in asm
extern void vm_handle_getdist(void);   // OP_GETDIST: pop a,b from stack, wait-for-result
extern void vm_handle_getverbentry(void); // OP_GET_VERB_ENTRY: pop obj,verb, wait-for-result
extern void vm_handle_delay_var(void); // OP_DELAY_VAR: pop delay, set slot DELAYED directly
extern void vm_chain_save_locals(void);   // Save current slot's locals to temp buffer
extern void vm_chain_restore_locals(void); // Copy saved locals to last initialized slot
extern void vm_freeze_scripts(void);  // CUTSCENE: set bit 7 on all non-active slot states
extern void vm_set_cutscene_bit(void);   // Set ACTIVE_SLOT's bit in $1DAE
extern void vm_clear_cutscene_bit(void); // Clear ACTIVE_SLOT's bit in $1DAE
extern void vm_unfreeze_scripts(void); // ENDCUTSCENE: clear bit 7 on all slot states
extern void vm_save_cutscene_ptr(void);  // OP_BEGINOVERRIDE: save addr→CUTSCENE_PTR[ACTIVE_SLOT]
extern void vm_clear_cutscene_ptr(void); // OP_ENDOVERRIDE:   clear CUTSCENE_PTR[ACTIVE_SLOT]
extern void vm_override_sync(void);      // VM_OVERRIDE_ACTIVE = any slot's CUTSCENE_PTR set
extern u8   vm_abort_cutscene_apply(void); // ESC handler: restore winning slot's PC, returns 1 if applied
extern void vm_eval_stack_save(void);    // Save eval stack + ptr to ACTIVE_SLOT's save area
extern void vm_eval_stack_restore(void); // Restore eval stack + ptr from ACTIVE_SLOT's save area

// SC_001 native boot Phase 3: verb_table[] helpers (vm_slot_helpers.s).
// vm_verb_slot_index maps SCUMM verb_id → slot index 0..42 or $FF.
extern u8 __fastcall__ vm_verb_slot_index(u8 verb_id);

// Forward declaration: used by Phase 2 OP_CUTSCENE/OP_ENDCUTSCENE hooks to
// dispatch Var[35]/Var[36] (VAR_CUTSCENE_START/END_SCRIPT) inline. Defined
// later in this file.
void vm_start_global_nested_impl(void);

// Top-level slot dispatcher (replaces the 8 unrolled per-slot arms in
// vm_tick_impl).  Iterates 0..VM_NUM_SLOTS-1, runs each RUNNING slot to its
// next yield point.  Implementation in vm_slot_helpers.s.
extern void vm_run_all_slots(void);

// Nested-script execution: push the caller's frame.  The pop and the
// vm_run_slot_until_idle runner live with it in vm_slot_helpers.s.
extern u8   vm_nest_push(void);

// ============================================================================
// RAM access macros
// ============================================================================

#define GLOBALS       ((volatile int*)VM_GLOBALS_ADDR)
#define STACK_PTR     (*(volatile u8*)VM_STACK_PTR)
#define ACTIVE_SLOT   (*(volatile u8*)VM_ACTIVE_SLOT)

// Working PC for vm_step_impl - MUST be different from slot PCs!
// Using reserved area at $CF4E-$CF4F
#define VM_PC         (*(volatile u16*)0xCF4E)
#define VM_PC_LO      (*(volatile u8*)0xCF4E)
#define VM_PC_HI      (*(volatile u8*)0xCF4F)
#define VM_HALTED     (*(volatile u8*)0xCF50)  // Working halt flag

// Slot access - each slot is 7 bytes
// Offset 0-1: pc (u16)
// Offset 2: state (u8)
// Offset 3: wait_type (u8)
// Offset 4-5: wait_param (u16)
// Offset 6: locals_idx (u8)
#define SLOT_BASE(n)  (VM_SLOTS_ADDR + (n) * VM_SLOT_SIZE)

// Slot 7's state byte (slot 7 = $4075-$407B):
#define SLOT7_STATE     (*(volatile u8*)0x4077)

// ============================================================================
// VM Function Implementations - Phase 0 Stubs
// ============================================================================

// Assembly clear routines - use safe ZP ($F7-$F8, not $FB which trampoline uses)
extern void vm_clear_globals(void);  // Clears $C7D0-$C7FF (48 bytes)
extern void vm_clear_state(void);    // Clears $CF20-$CF5F (64 bytes)

// Per-actor walkSpeed table (Phase 5 of NPC walkbox plan, flat-table revision).
// 16 B at $CB46-$CB55, indexed by actor_id (0 unused). Entry = packed
// (sx&0x0F)|((sy&0x0F)<<4), or 0 = "no override, use walker default".
// apply_for_slot{1,2} live in walk ROM bank 8 (gfx/actor_speed.s) — called
// from drain_putact via do_rom_call. set lives here in the VM bank because
// cross-bank ROM calls from vm_rom.c can't preserve the caller's bank.
//
// Replaces the original 4-entry FIFO. The FIFO had a race vs. put_actor_room:
// the script's actor_ops[STEP_DIST] would land in the cache, but put_actor_room
// would yield and other actors' STEP_DIST events could FIFO-evict the entry
// before drain_putact bound the slot and ran apply_for_slot{1,2}. Flat table
// eliminates the race — every actor has a permanent entry.
// Not static: vm_fetch.s _vm_op_actorops (STEP_DIST) calls it too.
void actor_speed_cache_set(void)
{
    // Inputs at $CFCE (actor), $CF54 (sx), $CF55 (sy) — staged by caller.
    // Writes packed to $CB46[actor]. Skips actor==0 / actor>=16.
    // Each nibble SATURATES at 16, stored as 0: speeds are floored at 1
    // before they get here, so a 0 nibble can mean 16, which
    // apply_actor_speed_to_slot (game/npc_walk.s) decodes back.  MI1 sets
    // walkSpeed(16,8) on the ego (rooms 34/52) and (16,4) on actor 7
    // (rooms 78/83).  A packed 0
    // (16,16) reads as "no override" = (8,2); no MI1 script uses it.
    __asm__("lda $CFCE\n"           // A = actor
            "beq aspc_done\n"
            "cmp #16\n"
            "bcs aspc_done\n"
            "tax\n"                 // X = actor
            "lda $CF54\n"
            "cmp #16\n"
            "bcc aspc_sx_ok\n"
            "lda #0\n"
            "aspc_sx_ok:\n"
            "sta $CFCF\n"           // tmp packed_lo
            "lda $CF55\n"
            "cmp #16\n"
            "bcc aspc_sy_ok\n"
            "lda #0\n"
            "aspc_sy_ok:\n"
            "asl a\n"
            "asl a\n"
            "asl a\n"
            "asl a\n"
            "ora $CFCF\n"
            "sta $CB46,x\n"         // table[actor] = packed
            "aspc_done:");
}

// VM_FUNC_INIT (0): Clear all VM state.
// Hand-ASM in vm_fetch.s (_vm_init_impl; Bank-17 reclaim) —
// byte-faithful to the former C body, preserved verbatim as the spec
// comment above the asm.  Called only from vm_dispatch.s.

// Eval stack slots - fixed addresses for each slot (2 bytes each)
// Using separate byte accesses since 16-bit writes fail in ROM context
// Base address: $40AC (MAIN VMSTATE, vm_main_state.s)
#define EVAL_STACK_0_LO  (*(volatile u8*)0x40AC)
#define EVAL_STACK_0_HI  (*(volatile u8*)0x40AD)
#define EVAL_STACK_1_LO  (*(volatile u8*)0x40AE)
#define EVAL_STACK_1_HI  (*(volatile u8*)0x40AF)
#define EVAL_STACK_2_LO  (*(volatile u8*)0x40B0)
#define EVAL_STACK_2_HI  (*(volatile u8*)0x40B1)
#define EVAL_STACK_3_LO  (*(volatile u8*)0x40B2)
#define EVAL_STACK_3_HI  (*(volatile u8*)0x40B3)

// Extended globals (4-7) for Phase 7 tests
#define GLOBAL_5_LO  (*(volatile u8*)0xCC2A)
#define GLOBAL_5_HI  (*(volatile u8*)0xCC2B)

// SCUMM cursor state — the single source of truth for cursor sprite-0
// visibility.  Byte view of Var[52] ($CC88); handle_input reads CURSORSTATE>0
// to enable the cursor sprite each tick.  See docs/plan_cursor_script_-
// ownership.md.  VAR_USERPUT (Var[53], $CC8A) is the input-enable companion in
// SCUMM but SCUMM64 doesn't gate on it yet (clicks use vm_cutscene_active), so the
// cursor opcodes leave it untouched.  The cursor handlers below use the literal
// $CC88 in inline asm; this macro documents its derivation.
#define VM_VAR_CURSORSTATE  (*(volatile u8*)GS_CURSORSTATE_ADDR)   // MI1: Var[52] $CC88 (plan M3.1)

// Temporary storage for arithmetic results (avoid local variables)
#define TEMP_RESULT_LO  (*(volatile u8*)0xCF52)
#define TEMP_RESULT_HI  (*(volatile u8*)0xCF53)

// Scheduler communication flags
// Set by vm_step_impl, read by vm_tick_impl
#define VM_YIELD_FLAG   (*(volatile u8*)0xCF58)   // 0=continue, 1=yield, 2=delay, 3=stop
#define VM_DELAY_COUNT  (*(volatile u8*)0xCF59)   // Delay frames lo when yield_flag==2
#define VM_DELAY_COUNT_HI (*(volatile u8*)0xCF9A) // Delay frames hi (freed ex-getOwn byte)
// NOTE: VM_OPCODE_COUNT must NOT be at $CF5A (VM_GLOBAL_IDX)!
// $CF5A is used by vm_read_global/vm_write_global as global index parameter.
// LDBITVAR/STG/etc write var_idx to $CF5A which clobbered the opcode count,
// causing premature yield when var_idx >= 16 and splitting push-pop pairs
// across ticks (the SCUMM Bar "Talk to pirate" eval stack corruption bug).
#define VM_OPCODE_COUNT (*(volatile u8*)0xCFE1)   // Opcodes executed this tick

#define YIELD_YIELD  1
#define YIELD_DELAY  2
#define YIELD_STOP   3

// Set by vm_find_and_init_slot when the caller stopped its own slot this
// dispatch (startScript/chainScript-of-self). Read by the start opcodes to
// halt the dead caller after the nested run — see vm_slot_helpers.s.
#define VM_SELF_RESTART (*(volatile u8*)0xCFF0)

// Global script refill routine at $031C-$0330 (21 bytes)
// (see romcall.c refill_code[])

// VM<->Game communication macros are in romcall.h:
// VM_PENDING_ROOM, VM_SPAWN_X_LO/HI, VM_SPAWN_Y_LO/HI at $CF60-$CF64
// NOTE: Must use byte writes from ROM - 16-bit writes fail!

// Assembly fetch routine - reads from (script_base + vm_pc + offset)
// Defined in vm_fetch.s - handles runtime script base switching
// __fastcall__ passes parameter in A register for efficiency
extern u8 __fastcall__ vm_fetch_byte(u8 offset);

// Helper macro wrapping the assembly function
#define FETCH_BYTE(offset) vm_fetch_byte(offset)

// x operand of OP_PANCAMERA / OP_SETCAMERA -> VAL_LO/HI.  x_hi $FF (the
// converter writes $FFFF; a real camera x never reaches $FF00) = pop x from
// the eval stack: panCameraTo/setCameraAt with a variable x, which the
// converter used to drop (room 53's LS_220 pans to its Local[0]).
static void cam_x_operand(void)
{
    if (FETCH_BYTE(2) == 0xFF) {
        vm_eval_pop();
    } else {
        (*(volatile u8*)VM_GLOBAL_VAL_LO) = FETCH_BYTE(1);
        (*(volatile u8*)VM_GLOBAL_VAL_HI) = FETCH_BYTE(2);
    }
}

// Cached opcode: loaded once per dispatch by vm_cache_opcode() in assembly.
// Eliminates ~98 redundant FETCH_BYTE(0) calls in the dispatch chain.
extern void vm_cache_opcode(void);
// NOTE: CACHED_OP must NOT share address with TEMP_RESULT_HI ($CF53)!
// Arithmetic handlers use TEMP_RESULT as scratch, which corrupts CACHED_OP
// for all subsequent handlers in the if/else dispatch chain.
extern void vm_copy_args_to_locals(void);  // vm/vm_slot_helpers.s
#define CACHED_OP (*(volatile u8*)0xCFE9)

// VM_FUNC_STEP (1): Execute single instruction
// NOTE: No local variables allowed (cc65 ROM constraint)
// All state accessed via volatile memory pointers
void vm_step_impl(void)
{
    // Cache opcode byte 0 once (also writes VICE trace data)
    vm_cache_opcode();

    // ========================================================================
    // CHAIN ORDER IS A PERFORMANCE CONTRACT — IT IS GENERATED, NOT HAND-PICKED
    //
    // This is a linear if/else on CACHED_OP, so an arm's POSITION is its
    // dispatch cost: every arm ahead of it burns ~9 cycles (lda/cmp/branch)
    // before its handler runs.  With the arms in their old authoring order
    // that came to 160 cycles PER OPCODE — 63% of this function's self time
    // and 28% of everything the VM spent.  In frequency order it is 55.
    //
    // The order below was produced by tools/perf/vm_reorder_dispatch.py from
    // profiles taken with tools/perf/vm_opcode_prof.py (rooms 10 and 33,
    // 2026-09-21; docs/plans/plan_perf_backlog.md §2.1).  To change it, re-measure
    // and re-run that tool — do not hand-move an arm, and when you ADD one,
    // put it wherever reads best and re-run the tool rather than guessing at
    // a position.
    //
    // TWO THINGS THE TOOL ENFORCES, AND WHY THEY MATTER:
    //
    //   * Two arms that can match the SAME opcode value are order dependent,
    //     because the later one is only ever reached for values the earlier
    //     one rejected.  Swapping such a pair runs the WRONG HANDLER and
    //     nothing complains.  There are exactly two: $69 must stay ahead of
    //     the (op & 0x1F) == OP_FACEACTOR_BASE arm, and OP_WALKSPEED ($71)
    //     ahead of (op & 0x1F) == OP_ANIMCOSTUME_BASE.
    //     tools/perf/vm_dispatch_overlap.py proves the rest are disjoint; run it
    //     after adding an arm, especially a masked set-test one.
    //
    //   * The query opcodes (FINDOBJ/GETOWN/GETSTATE/SETSTATE/
    //     IS_SCRIPT_RUNNING/CLASSOFIS) are pinned near the front regardless
    //     of what a sample says.  The cursor script polls them every frame
    //     while the pointer is over an object, so a profile taken with a
    //     still pointer reads them as cold when they are not — which is the
    //     finding that hoisted them in the 2026-07-07 investigation.  The
    //     insurance costs ~8 cycles per opcode out of ~160.
    // ========================================================================
    if (CACHED_OP == OP_LDI) {
        // LDI: Push immediate 16-bit value to eval stack
        // Bytecode format: 0x10 lo hi
        // Use the asm vm_eval_push helper so all 8 slots get written
        // (the earlier inline if/else cascade only handled slots 0-3 and
        // silently dropped writes for SP >= 4 while still incrementing SP).
        (*(volatile u8*)VM_GLOBAL_VAL_LO) = FETCH_BYTE(1);
        (*(volatile u8*)VM_GLOBAL_VAL_HI) = FETCH_BYTE(2);
        vm_eval_push();
        VM_PC = VM_PC + 3;
    }
    else if (CACHED_OP == OP_STG) {
        // STG: Pop stack to global[n]
        // Bytecode format: 0x15 global_idx
        vm_eval_pop();
        (*(volatile u8*)VM_GLOBAL_IDX) = FETCH_BYTE(1);
        vm_write_global();
        // Arm the no-yield guard when writing to Global[0]. The SCUMM
        // converter uses Global[0] as a Local→Var staging scratch for
        // var-form opcodes (e.g. LS_202's STG V0 → WALKOBJ at $0350-$0356,
        // LS_200's STG V0 → LDG V0 at $014E-$0150). Without a guard, the
        // opcode-count soft yield can fire between the producer's STG V0
        // and the consumer's read, letting another slot overwrite
        // Global[0] — which silently corrupts the staged value.
        // See vm_fetch.s for the consumer-side guard decrement.
        if ((*(volatile u8*)VM_GLOBAL_IDX) == 0) {
            (*(volatile u8*)0xCFD5) = 4;
        }
        VM_PC = VM_PC + 2;
    }
    else if (CACHED_OP == OP_YIELD) {
        // YIELD: Yield to scheduler, resume next tick
        VM_YIELD_FLAG = YIELD_YIELD;
        __asm__("jsr _vm_inc_pc");
    }
    else if (CACHED_OP == OP_LDL) {
        // LDL: Push local[n] to eval stack
        // Bytecode format: 0x0B local_idx
        (*(volatile u8*)VM_GLOBAL_IDX) = FETCH_BYTE(1);
        vm_read_local();
        vm_eval_push();
        VM_PC = VM_PC + 2;
    }
    else if (CACHED_OP == OP_LDG) {
        // LDG: Push global[n] to eval stack
        // Bytecode format: 0x11 global_idx
        (*(volatile u8*)VM_GLOBAL_IDX) = FETCH_BYTE(1);
        vm_read_global();
        vm_eval_push();
        VM_PC = VM_PC + 2;
    }
    else if (CACHED_OP == OP_JZ) {
        // JZ: Pop stack, jump if zero
        // Bytecode format: 0x03 addr_lo addr_hi
        // NOTE: Must read jump target BEFORE any PC modifications - FETCH_BYTE uses VM_PC!
        (*(volatile u8*)0xCF54) = FETCH_BYTE(1);  // jump_lo
        (*(volatile u8*)0xCF55) = FETCH_BYTE(2);  // jump_hi

        if (STACK_PTR > 0) {
            // Use vm_eval_pop so all 8 stack depths read correctly (the
            // earlier inline cascade only handled SP-1 ∈ {0,1,2,3} and
            // read EVAL_STACK_3 for SP-1 >= 3, returning a stale value).
            vm_eval_pop();
            TEMP_RESULT_LO = (*(volatile u8*)VM_GLOBAL_VAL_LO);
            TEMP_RESULT_HI = (*(volatile u8*)VM_GLOBAL_VAL_HI);
            if (TEMP_RESULT_LO == 0 && TEMP_RESULT_HI == 0) {
                VM_PC_LO = (*(volatile u8*)0xCF54);
                VM_PC_HI = (*(volatile u8*)0xCF55);
            } else {
                __asm__("lda #3\njsr _vm_pc_advance");
            }
        } else {
            // Stack underflow - just skip the instruction
            __asm__("lda #3\njsr _vm_pc_advance");
        }
    }
    else if (CACHED_OP == OP_STL) {
        // STL: Pop stack to local[n]
        // Bytecode format: 0x06 local_idx
        vm_eval_pop();
        (*(volatile u8*)VM_GLOBAL_IDX) = FETCH_BYTE(1);
        vm_write_local();
        VM_PC = VM_PC + 2;
    }
    else if (CACHED_OP == OP_JMP) {
        // JMP: Unconditional jump to 16-bit address
        // Bytecode format: 0x02 addr_lo addr_hi
        // NOTE: Must read both bytes BEFORE writing - FETCH_BYTE uses VM_PC!
        TEMP_RESULT_LO = FETCH_BYTE(1);
        TEMP_RESULT_HI = FETCH_BYTE(2);
        VM_PC_LO = TEMP_RESULT_LO;
        VM_PC_HI = TEMP_RESULT_HI;
    }
    else if (CACHED_OP == OP_JNZ) {
        // JNZ: Pop stack, jump if NOT zero
        // Bytecode format: 0x04 addr_lo addr_hi
        // NOTE: Must read jump target BEFORE any PC modifications - FETCH_BYTE uses VM_PC!
        (*(volatile u8*)0xCF54) = FETCH_BYTE(1);  // jump_lo
        (*(volatile u8*)0xCF55) = FETCH_BYTE(2);  // jump_hi

        if (STACK_PTR > 0) {
            // Use vm_eval_pop so all 8 stack depths read correctly.
            vm_eval_pop();
            TEMP_RESULT_LO = (*(volatile u8*)VM_GLOBAL_VAL_LO);
            TEMP_RESULT_HI = (*(volatile u8*)VM_GLOBAL_VAL_HI);
            if (TEMP_RESULT_LO != 0 || TEMP_RESULT_HI != 0) {
                VM_PC_LO = (*(volatile u8*)0xCF54);
                VM_PC_HI = (*(volatile u8*)0xCF55);
            } else {
                __asm__("lda #3\njsr _vm_pc_advance");
            }
        } else {
            // Stack underflow - just skip the instruction
            __asm__("lda #3\njsr _vm_pc_advance");
        }
    }
    // Phase 5: Game integration opcodes
    else if (CACHED_OP == OP_IS_SCRIPT_RUNNING) {
        // IS_SCRIPT_RUNNING: Check if script_num is active in any slot
        // Bytecode format: 0x41 script_num (2 bytes)
        // Pushes 0 (not running) or 1 (running) to eval stack
        (*(volatile u8*)0xCFE0) = FETCH_BYTE(1);  // target script_id
        vm_is_script_running();
        vm_eval_push();
        __asm__("lda #2\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_RAND || CACHED_OP == OP_RAND_V) {
        // RAND / RAND_V: Push random number 0..max INCLUSIVE onto stack
        // (ScummVM RandomSource::getRandomNumber -> `% (max + 1)`).
        //   OP_RAND   (0x16, 3 bytes): max from bytecode operand (max_lo max_hi)
        //   OP_RAND_V (0x96, 1 byte):  max popped from eval stack
        // LCG-based PRNG (seed*5+1 ^ seed_hi; seed_hi++), then `mod max` via
        // repeated subtraction.  PRNG state at $CF56-$CF57, seeded to $A5C3
        // on first use.  SCUMM corpus uses small max (<=33 for MI1), so
        // 8-bit modulo on the low byte suffices.
        //
        // `make DEBUG_RNG=1` replaces the LCG with a 1-byte xorshift8 whose
        // state is private (cart RAM $DFEF) instead of shared scratch — the
        // determinism the replay harness needs.  See the Makefile block.
        // Pre-2026-05-19: OP_RAND ignored max; OP_RAND_V didn't exist —
        // every random() call with a variable max was silently dropped by
        // the converter (~98 sites across 37 files).  See
        // project_op_rand_modulo_fix memory entry.
        __asm__(
            // Dispatch on bit 7 of CACHED_OP: 0x96 = var-max, 0x16 = lit-max.
            // $CF55 stashes pc_advance (1 for var, 3 for lit).
            "lda $CFE9\n"           // CACHED_OP
            "bmi rand_var_max\n"

            // Literal-max path: read max from bytecode, PC += 3
            "lda #1\n"
            "jsr _vm_fetch_byte\n"
            "sta $CF54\n"
            "lda #3\n"
            "bne rand_max_ready\n"  // always taken

            // Var-max path: pop max from eval stack, PC += 1
            "rand_var_max:\n"
            "jsr _vm_eval_pop\n"
            "lda $CF5B\n"           // VM_GLOBAL_VAL_LO
            "sta $CF54\n"
            "lda #1\n"

            "rand_max_ready:\n"
            "sta $CF55\n"           // stash pc_advance

#ifdef DEBUG_RNG
            // --- DEBUG_RNG: xorshift8 (1,1,2), one byte of state ----------
            // State lives at $DFEF (EasyFlash cart RAM — plain RAM from
            // every bank config, so Bank 17 reads it without banking the
            // KERNAL out).  $CF56 is touched ONLY as within-opcode scratch
            // here, which is exactly what its other consumers do; nothing
            // needs it to survive the opcode any more.
            //
            // The triple is full-period (255) and never yields 0, so the
            // seed test below can fire at most once per boot.  The shipping
            // LCG cannot promise that: it keeps its state in those same
            // shared scratch bytes, so an unrelated OP_STA_INDEXED can land
            // 0/0 on it and silently restart the sequence mid-run.  That is
            // the drift that desynchronises tools/emulator/replay_play.py.
            "lda $DFEF\n"
            "bne rand_seed_ok\n"
            "lda #$A5\n"           // any non-zero seed enters the 255-cycle
            "rand_seed_ok:\n"
            "sta $CF56\n"          // t = x
            "asl a\n"
            "eor $CF56\n"          // x ^= x << 1
            "sta $CF56\n"
            "lsr a\n"
            "eor $CF56\n"          // x ^= x >> 1
            "sta $CF56\n"
            "asl a\n"
            "asl a\n"
            "eor $CF56\n"          // x ^= x << 2
            "sta $DFEF\n"
#else
            // Seed init if zero (both bytes)
            "lda $CF56\n"
            "ora $CF57\n"
            "bne rand_seed_ok\n"
            "lda #$C3\n"
            "sta $CF56\n"
            "lda #$A5\n"
            "sta $CF57\n"
            "rand_seed_ok:\n"

            // LCG: seed_lo = (seed_lo*4 + seed_lo + 1) ^ seed_hi; seed_hi++
            "lda $CF56\n"
            "asl a\n"
            "asl a\n"
            "clc\n"
            "adc $CF56\n"
            "adc #1\n"
            "eor $CF57\n"
            // The raster line, mixed in on every roll.  $CF56/$CF57 are
            // shared opcode scratch (LDL/STL_INDEXED copy their operand
            // bytes there), so inside a yield-free retry loop the state was
            // reset to the same bytes each pass and every roll repeated:
            // MI2 room 56 LS_202's `getRandomNr(2)+1` category picker spun
            // forever on a used category, freezing the game.
            // The raster moves between any two rolls of such a loop.
            // Shipping only: DEBUG_RNG keeps its private $DFEF state.
            "eor $D012\n"
            "sta $CF56\n"
            "inc $CF57\n"
#endif

            // Modulo: A = seed_lo mod (rand_max + 1) via repeated subtraction.
            // INCLUSIVE, matching ScummVM: o5_getRandomNr calls
            // RandomSource::getRandomNumber(max), which is `% (max + 1)` —
            // SCUMM scripts are written against a [0, max] range.  `inc` also
            // gives both edge cases for free: max=0 -> divisor 1 -> result 0,
            // and max=255 -> divisor wraps to 0 -> `beq` pushes the raw
            // seed byte, which IS 0..255.
            //
            // This was exclusive ([0, max-1]) until 2026-09-16 and it hung
            // room 39: LS_206's cave-mouth picker is `getRandomNr(5-1)+1`
            // feeding a yield-free retry loop that spins until all five
            // Local[1..5] markers are set — value 5 could never come up, so
            // the VM never yielded and the whole main loop stopped.  The
            // converter's literal path emits RAND(N) + LDI(N+1) + MOD, which
            // was compensating for the old behaviour and now degrades to a
            // no-op, so no script needs re-converting.
            "inc $CF54\n"
            "beq rand_push\n"
            "rand_mod_loop:\n"
            "cmp $CF54\n"
            "bcc rand_push\n"
            "sec\n"
            "sbc $CF54\n"
            "bcs rand_mod_loop\n"   // always taken

            // Push result (0..max) onto eval stack
            "rand_push:\n"
            "sta $CF5B\n"           // VM_GLOBAL_VAL_LO
            "lda #0\n"
            "sta $CF5C\n"           // VM_GLOBAL_VAL_HI
            "jsr _vm_eval_push\n"

            "lda $CF55\n"
            "jsr _vm_pc_advance\n"
        );
    }
    else if (CACHED_OP == OP_MOD) {
        // MOD: Pop a,b; push b%a (assembly handler, 16-bit modulo)
        vm_op_mod();
    }
    else if (CACHED_OP == OP_ADD || CACHED_OP == OP_SUB) {
        // ADD / SUB: one shared asm body (vm/vm_cmpops.s _vm_addsub_impl):
        // b+a / b-a over the flat eval stack, PC advanced there.  The C arms
        // were triplicated per stack depth (MI2 Bank 17 space).
        vm_addsub_impl();
    }
    else if (CACHED_OP >= OP_EQ && CACHED_OP <= OP_GE) {
        // EQ / NE / LT / GT / LE / GE (0x20-0x25) — ONE shared body in
        // vm/vm_cmpops.s.  Keep it early in the chain: these are the most
        // frequently executed opcodes (every script `if`).  The leaf
        // advances the PC itself (tail-jmp to _vm_inc_pc).
        vm_cmp_impl();
    }
    else if (CACHED_OP == OP_GETACTX || CACHED_OP == OP_GETACTY ||
             CACHED_OP == OP_GETACTX_V || CACHED_OP == OP_GETACTY_V ||
             CACHED_OP == OP_GETACTROOM || CACHED_OP == OP_GETACTWALKBOX ||
             CACHED_OP == OP_GETACTMOVING || CACHED_OP == OP_GETACTMOVING_V ||
             CACHED_OP == OP_GETACTCOSTUME || CACHED_OP == OP_GETACTCOSTUME_V ||
             CACHED_OP == OP_GETACTFACING || CACHED_OP == OP_GETACTFACING_V) {
        // getActorX/Y/Room/WalkBox/Moving/Costume/Facing — all share the single
        // GETACTOR mailbox ($02F7-$02FA) and the wait-for-result pattern.
        // Literal forms (0x43/0x44/0x5E/0x61/0x75/0x56/0x45, 2 bytes): actor_id inline.
        // Var forms    (0xC3/0xC4/0xF5/0xD6/0xC5,           3 bytes): actor from
        //   Global[var_idx] — lets getActorX/Y(var) appear inside an
        //   expression with a var/local actor (local pre-staged to a global
        //   by the converter, e.g. room 42 LS_206's swim-target loop).
        //
        // The whole body (busy arbitration, operand decode, PC advance, slot
        // park) lives in vm/vm_getactor.s: the mailbox holds ONE request but
        // a tick dispatches every slot before the servicer runs, so a second
        // requester used to clobber the first and phase1 then handed the one
        // answer to a waiter of every wait type — a getActorX poller next to
        // a getActorWalkBox poller read a walkbox index as an X coordinate
        // (circus-grounds camera director; see the header of that file).
        // Now the second requester yields WITHOUT advancing its PC and
        // re-executes next tick, the same busy-retry shape as OP_STARTOBJ.
        __asm__("jsr _vm_getactor_arm");
    }
    else if ((CACHED_OP & 0x1F) == OP_PUTACT_BASE && CACHED_OP != OP_DELAY && CACHED_OP != OP_WAIT) {
        // putActor (SCUMM base 0x0E): actor(B), x(W), y(W)
        // SCUMM v5 encoding: bit7=actor var, bit6=x var, bit5=y var
        // Exclusions: 0x2E=DELAY, 0xAE=WAIT share low 5 bits
        (*(volatile u8*)VM_OPCODE) = CACHED_OP;
        (*(volatile u8*)VM_FETCH_OFFSET) = 1;

        // Fetch actor (byte param, bit 7)
        vm_fetch_byte_param(0x80);
        (*(volatile u8*)0xCF56) = (*(volatile u8*)VM_GLOBAL_VAL_LO);  // temp: actor ID

        // Fetch x (word param, bit 6) → scratch at $02ED/$02EE
        vm_fetch_word_param(0x40);
        (*(volatile u8*)0x02ED) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)0x02EE) = (*(volatile u8*)VM_GLOBAL_VAL_HI);

        // Fetch y (word param, bit 5) → scratch at $02EF
        vm_fetch_word_param(0x20);
        (*(volatile u8*)0x02EF) = (*(volatile u8*)VM_GLOBAL_VAL_LO);

        // Enqueue into PUTACT queue (assembly helper handles indexed writes).
        // Returns 1 when the queue is full — then we must NOT advance the PC:
        // yield so the game loop drains and re-execute this opcode next tick.
        // Re-entry is idempotent (operands are only re-derived into scratch).
        if (vm_putact_enqueue()) {
            VM_YIELD_FLAG = YIELD_YIELD;
        } else {
            // Advance PC by fetch offset.  NO yield here: SCUMM runs a script
            // to its next breakHere, so an actor-setup burst has to stay in
            // ONE dispatch or a cutscene in another slot can freezeScripts()
            // it half-done — that is what hid room 51's Fettucini brothers
            // (LS_204 placed two actors, 4 queue ops, and got frozen after
            // the second).  The queue is sized for the longest burst in the
            // game; overflow is the retry above, not a yield per entry.
            (*(volatile u8*)VM_PARAM_MASK) = (*(volatile u8*)VM_FETCH_OFFSET);
            __asm__("lda $CF5F\njsr _vm_pc_advance");
        }
    }
    // NOTE: OP_WAITWALK removed - now part of unified OP_WAIT (0xAE)
    else if (CACHED_OP == OP_GETOWN) {
        // GETOWN: Get object owner - pushes result to stack
        // Bytecode format: 0x31 obj_id
        // SYNCHRONOUS since 2026-10-10 (vm_getown_sync in vm_tick_phase1.s):
        // the per-slot WAIT_GETOWN round trip resumed the script a tick
        // later, and SC_002 keeps a counter in Var[100] across two of these
        // while SC_156 rewrites Var[100] every pass.  ScummVM resolves
        // getObjectOwner inside the opcode; so do we now.
        (*(volatile u8*)VM_GLOBAL_VAL_LO) = FETCH_BYTE(1);
        (*(volatile u8*)VM_GLOBAL_VAL_HI) = 0;
        vm_getown_sync();
        vm_eval_push();
        __asm__("lda #2\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_GETSTATE) {
        // GETSTATE: Get object state - pushes result to stack
        // Bytecode format: 0x0F obj_lo obj_hi (3 bytes)
        // Sets VM_GETSTATE_OBJ, slot waits for game loop to fill VM_GETSTATE_RESULT
        (*(volatile u8*)VM_GETSTATE_OBJ_LO) = FETCH_BYTE(1);
        (*(volatile u8*)VM_GETSTATE_OBJ_HI) = FETCH_BYTE(2);
        (*(volatile u8*)VM_GETSTATE_RESULT) = 0xFF;  // Mark as pending
        // Persistent-overlay probe (Bank 18 via the $1D00 trampoline): on
        // allowlist hit it answers the query in place (result 0..15, never
        // $FF) so cross-room state survives the room-local transient table;
        // on miss the query stays pending for the game loop's servicer.
        // See gfx/conv_persist.s.
        __asm__("lda #$5C\nsta $CF07\njsr $1D00");
        __asm__("lda #3\njsr _vm_pc_advance");
        // Resolve SYNCHRONOUSLY.
        // This used to park the slot in SLOT_WAITING/WAIT_GETSTATE and yield,
        // so the answer arrived a frame later — which broke every slot runner
        // that isn't the main tick (the nested startScript runner returned
        // having done nothing, and its caller's stop-before-start then killed
        // the parked instance: the captain's cabinet).  SCUMM resolves
        // getState inside the opcode; so do we now.
        // The overlay probe above may already have answered (result != $FF),
        // in which case svc_getstate early-outs and this is free.
        mc_getstate();
        (*(volatile u8*)VM_GLOBAL_VAL_LO) = (*(volatile u8*)VM_GETSTATE_RESULT);
        (*(volatile u8*)VM_GLOBAL_VAL_HI) = 0;
        vm_eval_push();
    }
    else if (CACHED_OP == OP_SETSTATE) {
        // SETSTATE: Set object state (fire-and-forget)
        // Bytecode format: 0x07 obj_lo obj_hi state (4 bytes)
        // Unified asm handler (vm_fetch.s) shared with OP_SETSTATE_VAR.
        // States < $FE post the VM_PENDING_SETSTATE mailbox; the class-24
        // sentinels $FE/$FF apply synchronously in Bank 18 (conv_untouch.s)
        // so back-to-back setClass(…,24) runs don't drop writes.
        __asm__("jsr _vm_op_setstate");
    }
    else if (CACHED_OP == OP_CLASSOFIS) {
        // CLASSOFIS: pop obj_id, read count + class bytes from bytecode.
        // Delegates to game-side eval_classofis (LOWCODE) via wait-for-result.
        // Bytecode: 0x70 count cls1..clsN
        // ScummVM ref: o5_ifClassOfIs — AND semantics, polarity via bit 7.
        //
        // CRITICAL: No C local variables! cc65 stack at $BFxx is in cart ROMH
        // during VM ROM execution (gotcha #15). All temps use volatile fixed RAM.
        // Also no volatile-to-volatile comparisons (gotcha #12).
        // Loop unrolled since MAX_CLASSOFIS_CLASSES == 5.
        vm_eval_pop();  // obj_id → VM_GLOBAL_VAL_LO/HI
        (*(volatile u8*)VM_CLASSOFIS_OBJ_LO) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)VM_CLASSOFIS_OBJ_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI);
        // Read count, clamp to 5
        (*(volatile u8*)VM_CLASSOFIS_COUNT) = FETCH_BYTE(1);
        if ((*(volatile u8*)VM_CLASSOFIS_COUNT) > MAX_CLASSOFIS_CLASSES)
            (*(volatile u8*)VM_CLASSOFIS_COUNT) = MAX_CLASSOFIS_CLASSES;
        // Copy class bytes (unrolled — volatile vs constant comparisons only)
        if ((*(volatile u8*)VM_CLASSOFIS_COUNT) >= 1)
            (*(volatile u8*)(VM_CLASSOFIS_CLASSES + 0)) = FETCH_BYTE(2);
        if ((*(volatile u8*)VM_CLASSOFIS_COUNT) >= 2)
            (*(volatile u8*)(VM_CLASSOFIS_CLASSES + 1)) = FETCH_BYTE(3);
        if ((*(volatile u8*)VM_CLASSOFIS_COUNT) >= 3)
            (*(volatile u8*)(VM_CLASSOFIS_CLASSES + 2)) = FETCH_BYTE(4);
        if ((*(volatile u8*)VM_CLASSOFIS_COUNT) >= 4)
            (*(volatile u8*)(VM_CLASSOFIS_CLASSES + 3)) = FETCH_BYTE(5);
        if ((*(volatile u8*)VM_CLASSOFIS_COUNT) >= 5)
            (*(volatile u8*)(VM_CLASSOFIS_CLASSES + 4)) = FETCH_BYTE(6);
        (*(volatile u8*)VM_CLASSOFIS_RESULT) = 0xFF;  // pending
        // Advance PC by 2 + count.
        // CRITICAL: volatile < volatile comparison broken in ROM (gotcha #12).
        // Use inline asm for the 16-bit add with carry.
        (*(volatile u8*)0xCF52) = 2 + (*(volatile u8*)VM_CLASSOFIS_COUNT);
        __asm__("clc\n"
                "lda $CF4E\n"    // VM_PC_LO
                "adc $CF52\n"    // TEMP_RESULT_LO
                "sta $CF4E\n"    // VM_PC_LO
                "bcc coi_nc\n"
                "inc $CF4F\n"    // VM_PC_HI
                "coi_nc:");
        // Synchronous resolve (phase 2).  This opcode used to park and cost a
        // whole frame per evaluation in the main tick, which is why the nested
        // runner grew a bespoke inline resolver for it (COIWRAP) in the first
        // place — SC_008 hits classOfIs in a loop and one frame per iteration
        // was unusable.  Resolving in the opcode makes the main tick behave
        // like the nested path always did, and retires that special case.
        mc_classofis();
        (*(volatile u8*)VM_GLOBAL_VAL_LO) = (*(volatile u8*)VM_CLASSOFIS_RESULT);
        (*(volatile u8*)VM_GLOBAL_VAL_HI) = 0;
        vm_eval_push();
    }
    else if (CACHED_OP == OP_STR_SETCHAR) {
        // STR_SETCHAR (0x7F): pop OFFSET, pop VALUE, write
        // str29_buf[OFFSET & $FF] = VALUE & $FF.
        // SCUMM string_ops sub=3 (setStringChar) on slot 29.
        vm_op_str_setchar();
    }
    else if (CACHED_OP == OP_NOP) {
        // NOP: No operation, just advance PC
        __asm__("jsr _vm_inc_pc");
    }
    else if (CACHED_OP == OP_BOR) {
        // BOR: Bitwise OR (assembly handler)
        vm_op_bor();
    }
    // Indexed opcodes moved to end of chain (see below)
    else if (CACHED_OP == OP_LOADSTR_MSG) {
        vm_op_loadstr_msg();  // room message as a template (vm_fetch.s)
    }
#if GAME_STRING_STORE
    else if (CACHED_OP == OP_STR_COPY) {
        vm_op_str_copy();   // copyString(dst, src), string store (vm_fetch.s)
    }
#endif
    else if (CACHED_OP == OP_LOADSTR_LIT) {
        // LOADSTR_LIT (0x7B): SCUMM string_ops sub-op 1 (loadString).
        // Variable-length: opcode + slot + len + text_bytes[len].
        // Writes into STRING_LOAD_BUF / STRING_LOAD_LEN when slot==24.
        // See vm_fetch.s _vm_op_loadstr_lit for details.
        vm_op_loadstr_lit();
    }
    else if (CACHED_OP == OP_STOP) {
        VM_YIELD_FLAG = YIELD_STOP;
    }
    else if (CACHED_OP == OP_PUTACTINROOM || CACHED_OP == OP_PUTACTINROOM_V ||
             CACHED_OP == OP_PUTACTINROOM_LV || CACHED_OP == OP_PUTACTINROOM_VV) {
        // All four putActorInRoom forms share one handler; it reads the
        // opcode byte to decode which operands are variables (see vm_fetch.s).
        vm_handle_putactinroom();
    }
    else if (CACHED_OP == OP_CALL || CACHED_OP == OP_CALL_BG
             || CACHED_OP == OP_CALL_REC || CACHED_OP == OP_CALL_BG_REC) {
        // CALL / CALL_BG / CALL_REC / CALL_BG_REC offset_lo offset_hi id:
        // start a room-local script, nested.  vm/vm_slot_helpers.s.
        if (vm_op_call()) return;   // all slots busy: YIELD_YIELD, retry
    }
    else if (CACHED_OP == 0x6A) {
        // CLEAR_TEXT: Assembly handler sets VERBOP_CLEAR_TEXT, advances PC
        vm_op_clear_text();
    }
    else if (CACHED_OP == OP_DELAY) {
        // DELAY: Delay N frames.
        // Bytecode format: 0x2E count_lo count_mid count_hi (SCUMM 24-bit; we
        // keep the low 16 bits — max 65535 frames ≈ 18 min, more than any MI1
        // delay needs; bits 16-23 are 0 for every MI1 delay).  Capturing the
        // mid byte is essential: room 42 LS_205 delays 0x7080 (28800) and
        // 0x0E10 (3600) frames — truncating to the low byte alone collapsed
        // them to 0x80/0x10 (~2s / 0.3s), firing LS_205/208 almost instantly.
        VM_DELAY_COUNT    = FETCH_BYTE(1);  // low byte
        VM_DELAY_COUNT_HI = FETCH_BYTE(2);  // mid byte -> DELAY_HI
        VM_YIELD_FLAG = YIELD_DELAY;
        __asm__("lda #3\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_SET_EGO_WALKTO) {
        // SET_EGO_WALKTO x_lo x_hi y_lo y_hi (5 bytes) — stage
        // loadRoomWithEgo's walk destination for the room change that the
        // OP_LDROOM immediately following this opcode is about to request.
        // (Never stage it in SCUMM globals: those are game state, e.g. MI1's
        // banana counter.)
        //
        // It borrows VM_WALK_X/Y, the vm_pending_walk mailbox: game_change_room
        // zeroes VM_PENDING_WALK on every room change but leaves the four
        // coordinate bytes alone, and handle_room_change (game.c) consumes
        // them before the main loop's walk drain.  The bytes are not
        // self-clearing (walkActor writes them too), so the walk is ARMED by
        // stamping VM_PENDING_WALK with $FF, which matches no actor id:
        // handle_room_change snapshots it before game_change_room zeroes it,
        // and the ordinary drain ignores it.
        (*(volatile u8*)VM_WALK_X_LO) = FETCH_BYTE(1);
        (*(volatile u8*)VM_WALK_X_HI) = FETCH_BYTE(2);
        (*(volatile u8*)VM_WALK_Y_LO) = FETCH_BYTE(3);
        (*(volatile u8*)VM_WALK_Y_HI) = FETCH_BYTE(4);
        (*(volatile u8*)VM_PENDING_WALK) = 0xFF;   /* LDROOM walk-to armed */
        __asm__("lda #5\njsr _vm_pc_advance");
    }
    else if ((CACHED_OP & 0x1F) == OP_ACTOROPS_BASE && CACHED_OP != OP_DIALOGUE_END && CACHED_OP != OP_PICKUP && CACHED_OP != OP_START_SCRIPT_V) {
        // actorOps (SCUMM base 0x13), one sub-op per opcode.  Hand-coded in
        // vm/vm_fetch.s (_vm_op_actorops; the per-sub-op ScummVM notes live
        // there).  NOTE: 0xB3 (OP_DIALOGUE_END) & 0x1F == 0x13 too — excluded
        // in the test above, with OP_PICKUP and OP_START_SCRIPT_V.
        vm_op_actorops();
    }
    else if (CACHED_OP == 0x64) {
        vm_op_stg_indexed();
    }
    else if (CACHED_OP == 0x66) {
        vm_op_sta_indexed();
    }
    else if (CACHED_OP == OP_VERB_OPS) {
        // OP_VERB_OPS (0x7A): 0x7A sub_op [payload].  Each sub-op pops
        // verb_id from the eval stack, maps it to a slot via
        // vm_verb_slot_index, and either mutates verb_table[slot] or
        // updates global UI state.
        //
        // subop staged at $CFFE, slot at $CFFF.  RAM-scratch staging
        // (rather than C locals) was originally required when the cc65
        // software stack sat at top-of-MAIN ($BFF6, cart-shadowed); the
        // stack has since relocated to $1B00 (see Makefile post-link
        // patch + ef_startup_cc65.s), so a clean rewrite using C locals
        // would also work — left as-is to avoid churn while Phase 3
        // settles.  $CFFE/$CFFF are zeroed by vm_init_impl and not used
        // elsewhere.
        // Body relocated to Bank 18 (vm/conv_vmops.c, CONV_FUNC_VM_VERBOPS
        // $57) to reclaim VM ROM — the sub-op ladder is a pure RAM leaf.  The
        // Bank-17 work that can't move stays caller-side: pop the verb id, map
        // it to a slot, fetch the (up-to-2) operand bytes, and pre-resolve them
        // as globals for SETXY_VAR (vm_read_global is side-effect-free, so we
        // resolve unconditionally and let the leaf pick).  The leaf returns the
        // PC-advance count at $03B2.
        (*(volatile u8*)0xCFFE) = FETCH_BYTE(1);   // subop
        vm_eval_pop();
#if GAME_VERB_LABEL_COUNT
        if ((*(volatile u8*)0xCFFE) == VERB_OP_TEXT_INLINE) {
            // A kept verb label's text, inline: 7A 24 label len bytes[len].
            // Copied into the label store (fixed, top of HIRAM — writes to
            // $E000+ land in RAM whatever $01 says) within the opcode, so the
            // Name is instant as in ScummVM; the old one-frame setObjectName
            // path parked SC_012 inside the nested cutscene-start chain.
            // The converter shifted A-Z to PETSCII.
            u8 n = FETCH_BYTE(3), i;
            u8 label = FETCH_BYTE(2);
            u8* d = (u8*)(VERB_LABELS_ADDR + ((u16)label << 4));
            for (i = 0; i < n; ++i)
                d[i] = FETCH_BYTE(4 + i);
            d[n] = 0;
            if (label < GAME_VERB_LABEL_GRID)
                VERB_DIRTY_RAISE(VERB_DIRTY_GRIDLABEL);
            else
                VERB_DIRTY_RAISE(VERB_DIRTY_LABEL);
            (*(volatile u8*)0x03B2) = 4 + n;  // VOPS_ADV, shared advance below
        } else {
#endif
        (*(volatile u8*)0xCFFF) = vm_verb_slot_index(
            (*(volatile u8*)VM_GLOBAL_VAL_LO));    // slot ($FF = none)
        (*(volatile u8*)0x03AE) = FETCH_BYTE(2);   // VOPS_B2: text/color/x/var-idx
        (*(volatile u8*)0x03AF) = FETCH_BYTE(3);   // VOPS_B3: y/var-idx
        (*(volatile u8*)VM_GLOBAL_IDX) = (*(volatile u8*)0x03AE);
#if GAME_VERB_NEW_NOOP
        // ScummVM o5_verbOps SO_VERB_NEW, FM-Towns v3: a verb that already
        // exists, not saved, is left as it is (Zak's SC_015 re-News "Push"
        // without a SetXY).  Every placed verb of such a game has a Y.
        if ((*(volatile u8*)0xCFFE) == VERB_OP_NEW && (*(volatile u8*)0xCFFF) != 0xFF
            && !(*(volatile u8*)(VERB_TABLE_HICOLOR + (*(volatile u8*)0xCFFF)) & 0xF0)
            && *(volatile u8*)(VERB_TABLE_Y + (*(volatile u8*)0xCFFF)))
            (*(volatile u8*)0xCFFF) = 0xFF;
#endif
        vm_read_global();
        (*(volatile u8*)0x03B0) = (*(volatile u8*)VM_GLOBAL_VAL_LO);  // VOPS_V2 = Var[b2]
        (*(volatile u8*)VM_GLOBAL_IDX) = (*(volatile u8*)0x03AF);
        vm_read_global();
        (*(volatile u8*)0x03B1) = (*(volatile u8*)VM_GLOBAL_VAL_LO);  // VOPS_V3 = Var[b3]
        __asm__("lda #$57\nsta $CF07\njsr $1D00");
#if GAME_HAS_IMAGE_VERBS
        mc_verbimg();   // image verbs: bind / draw / erase (game/ui_verbimg.s)
#endif
#if GAME_VERB_LABEL_COUNT
        }
#endif
        __asm__("lda $03B2\njsr _vm_pc_advance");  // VOPS_ADV
    }
#if GAME_HAS_LABEL_FONT
    else if (CACHED_OP == OP_PRINT_GLYPH) {
        vm_print_glyph();   // stages, advances the PC, renders synchronously
    }
    else if (CACHED_OP == OP_DRAW_BOX) {
        vm_draw_box();
    }
#endif
#if GAME_TEXT_POSITION
    else if (CACHED_OP == OP_TEXT_SLOT) {
        vm_op_text_slot();   // loadDefault + parts [+ saveDefault]; advances
    }
#endif
    else if (CACHED_OP == OP_PRINT_AT) {
        // PRINT_AT: in-bitmap label at (col, row) with color.
        // Bytecode: 0x42 col row color msg_id (5 bytes).  Stage args at
        // VM_PRINT_AT_* + VM_PENDING_MSG, signal type=3; the main loop
        // renders via bmptext_string with no auto-clear (see
        // game/vm_msg_tick.s).  Used for room 63's dance map where
        // SCUMM's `print(254, [Pos, Color, Text])` paints persistent
        // labels on the bitmap.  YIELD after staging so the main loop
        // drains VM_PENDING_MSG before the next OP_PRINT_AT overwrites
        // it.  (A "only the LAST staged PRINT_AT renders" bug was fixed
        // as a side effect of a memory-collision fix.)
        (*(volatile u8*)VM_PRINT_AT_COL)   = FETCH_BYTE(1);
        (*(volatile u8*)VM_PRINT_AT_ROW)   = FETCH_BYTE(2);
#if GAME_LABEL_VAR_POS
        // col $FE: the position is SCUMM x, y on the eval stack (MI2 room
        // 80's Pos(Local[0], Local[1])); vm_fetch.s converts it to a cell.
        if (FETCH_BYTE(1) == 0xFE) vm_print_at_var_pos();
#endif
        (*(volatile u8*)VM_PRINT_AT_COLOR) = FETCH_BYTE(3);
        (*(volatile u8*)VM_PENDING_MSG)    = FETCH_BYTE(4);
#if GAME_LABEL_VAR_POS
        // msg $FE: the text is STRING_LOAD_BUF (a template just loaded),
        // as OP_PRINT_DYN_VAR stages it for speech.
        if (FETCH_BYTE(4) == 0xFE) (*(volatile u8*)0x1DAB) = MSG_ID_DYN_STRBUF;
#endif
        (*(volatile u8*)VM_MSG_TYPE)       = MSG_TYPE_PRINT_AT;
        (*(volatile u8*)VM_PENDING_MSG_OWNER) = (*(volatile u8*)VM_ACTIVE_SLOT);
        __asm__("lda #5\njsr _vm_pc_advance");
        VM_YIELD_FLAG = YIELD_YIELD;
    }
    // ========== Phase 7: High-priority opcodes ==========
    // NOTE: All opcodes use unrolled code - cc65 ROM constraints prohibit
    //       local variables and dynamic array indexing!
    else if (CACHED_OP == OP_STOP_SCRIPT) {
        vm_handle_stop_script();
    }
    else if (CACHED_OP == OP_START_GLOBAL) {
        // START_GLOBAL script_num: start a global script, nested.
        // vm/vm_slot_helpers.s.
        if (vm_op_start_global()) return;   // busy: YIELD_YIELD, retry
    }
    else if (CACHED_OP == OP_WALKSPEED) {
        // setActorWalkSpeed for ego (slot 0). Bytecode: 0x71 scumm_sx scumm_sy.
        //
        // Phase 5b: stop halving sx — the walker now stores X speed in
        // HALF-game-pixel units (calc_movement_factor's halve_dxf_rts
        // halves at the end), so passing scumm_sx through directly
        // produces screen-rate (sx, sy) matching ScummVM's intent.
        // Do NOT halve sy: SCUMM64 y is 1:1 with SCUMM, so walkSpeed's y is
        // already game rows/tick.  It was halved from April 2026 (first on a
        // "y is half-scale" slip, then kept so LS_200's 2-tick-cadence
        // getDist poll could not step over the Melee bridge's <= 2 window).
        // Since walks follow the bridge line the poll hits it at
        // the faithful speed, and the halving made every vertical walk run
        // at half the original rate.
        // Floor each at 1 (no zero-rate axis allowed).
        (*(volatile u8*)0xCF54) = FETCH_BYTE(1);
        if ((*(volatile u8*)0xCF54) == 0) (*(volatile u8*)0xCF54) = 1;
        (*(volatile u8*)0xCF55) = FETCH_BYTE(2);
        if ((*(volatile u8*)0xCF55) == 0) (*(volatile u8*)0xCF55) = 1;
        // Cache the speed for actor 1 (ego). sx/sy already at $CF54/$CF55.
        (*(volatile u8*)0xCFCE) = EGO_ACTOR_ID;   // actor = ego
        actor_speed_cache_set();           // asm helper in game/actor_speed.s
        if ((*(volatile u8*)0xCFCD) == 0) {
            (*(volatile u8*)0xCFC8) = (*(volatile u8*)0xCF54);
            (*(volatile u8*)0xCFC9) = (*(volatile u8*)0xCF55);
        } else {
            (*(volatile u8*)0xCB9A) = (*(volatile u8*)0xCF54); // backing[0]+24 (relocated)
            (*(volatile u8*)0xCB9B) = (*(volatile u8*)0xCF55);
        }
        __asm__("lda #3\njsr _vm_pc_advance");
    }
    // ========== Phase 12: Dialogue opcodes ==========
    else if ((CACHED_OP & 0x1F) == OP_ANIMCOSTUME_BASE && CACHED_OP != OP_GETOWN && CACHED_OP != OP_DIALOGUE_ADD) {
        // animateCostume (base 0x11): actor(B,bit7), anim(B,bit6).
        // Exclusions: 0x31=GETOWN, 0xB1=DIALOGUE_ADD share low 5 bits.
        // anim==255: signal the game loop to stop the actor's walk.
        // SCUMM v4/v5 anim decode (ScummVM Actor::animateActor, version 3-6):
        //   chore = 0x3F - (anim>>2) + 2 ;  dir = oldDirToNewDir(anim & 3)
        // chore 2 (anim 252-255) = stop+stand, chore 3 (anim 248-251) =
        // setDirection, chore 4 (anim 244-247) = turnToDirection.  So the actual
        // direction commands are anim 244-251 (NOT 12-15/16-19 — that naive
        // cmd=anim/4 reading is v0/v1 only; in v4/v5 those low values are
        // startAnimActor costume anims).  For 244-251 re-face the actor instantly
        // (we don't do gradual turns): dir = anim & 3 = oldDir (0=W,1=E,2=S,3=N)
        // → SCUMM64 facing (E=0,W=1,S=2,N=3), stored per actor in ACTOR_FACING
        // (romcall.h) for the main loop to apply, so two actors turned in one
        // tick both land.
        // anim < 244 = startAnimActor chore band (gestures, throws, the dogs'
        // eat sequence): posted to the per-actor chore table below for the
        // chore-driven renderer (Slice 2 maps (costume,chore)->cycle). Was
        // ignored before 2026-06-27.
        u8 act, anim;
        (*(volatile u8*)VM_OPCODE) = CACHED_OP;
        (*(volatile u8*)VM_FETCH_OFFSET) = 1;
        vm_fetch_byte_param(0x80);  // actor (byte, bit 7)
        act = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)VM_STOP_WALK_ACTOR) = act;
        vm_fetch_byte_param(0x40);  // anim (byte, bit 6)
        anim = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        if (anim != 0xFF) {
            (*(volatile u8*)VM_STOP_WALK_ACTOR) = 0;  // not anim 255, clear
            if (anim >= 244 && anim <= 251 && act >= 1 && act <= 15) {
                static const u8 olddir_to_facing[4] = {1, 0, 2, 3};
                actor_facing(act) = olddir_to_facing[anim & 3];
            } else if (anim < 244 && act >= 1 && act <= 15) {
                // startAnimActor chore band (anim 0..243): the actor's _frame.
                // Per-actor table + a post serial (romcall.h ACTOR_CHORE*), so
                // two actors animated in one tick both land and a re-post of
                // the same chore still reads as new (SCUMM restarts the anim).
                // The tables are under the KERNAL: stores only from here.
                // No isInCurrentRoom gate (plan_planted_chore_sequences §4.2):
                // every consumer is keyed by the current room already.
                ++(*(volatile u8*)CHORE_SERIAL);
                actor_chore(act) = anim;
                actor_chore_ser(act) = (*(volatile u8*)CHORE_SERIAL);
#if GAME_LIMB_COMP
                // Limb compositor post ring: every post, in order.
                ((volatile u8*)LC_RING_ACT)[(*(volatile u8*)CHORE_SERIAL) & LC_RING_MASK] = act;
                ((volatile u8*)LC_RING_CHORE)[(*(volatile u8*)CHORE_SERIAL) & LC_RING_MASK] = anim;
#endif
            }
        }
        // Straight to A from the fetch offset — see the faceActor arm below
        // for why the VM_PARAM_MASK staging step is skippable (bank 17 space).
        __asm__("lda $CF5D\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == 0x67 || CACHED_OP == 0x68 ||
             CACHED_OP == 0x87 || CACHED_OP == 0x88) {
        // 0x87/0x88 = CURSOR_SOFT_ON/OFF (moved off 0x6E/0x76, which are the
        // PUTACT|0x60 / WALKOBJ|0x40 var-forms — see opcodes.py + memory
        // project_road49_putactor_cursor_opcode_collision).
        // Cursor visibility opcodes (CursorShow/Hide/SoftOn/SoftOff) write
        // the cursor refcount (GS_CURSORSTATE_ADDR) ONLY — never VAR_USERPUT, since SC_018/SC_019
        // issue a cursor- AND a userput-variant and the converter routes only
        // the cursor variants here (writing both would double-count and invert
        // visibility).  Implemented in vm_fetch.s (_vm_op_cursor) rather than
        // inline asm because cc65 miscompiled the CURSOR_OFF `lda #0` into
        // `txa`, storing X instead of 0.  See docs/plan_cursor_script_-
        // ownership.md.
        __asm__("jsr _vm_op_cursor");
    }
    else if (CACHED_OP == OP_LDROOM) {
        // LDROOM: Set pending room change (6 bytes, unchanged format)
        // loadRoomWithEgo's walk destination, when there is one, arrives in
        // VM_WALK_X/Y via the OP_SET_EGO_WALKTO immediately above.
        // The sentinel/preserve decision and the room-0 blank-screen body are
        // relocated to Bank 18 (vm/conv_vmops.c, CONV_FUNC_VM_LDROOM $56) to
        // reclaim VM ROM — both are pure RAM/IO leaves.  Operand fetch, PC
        // advance, and the slot-bank yield decision stay caller-side.
        (*(volatile u8*)VM_PENDING_ROOM) = FETCH_BYTE(1);
        // Chore posts from here on belong to the new room (romcall.h
        // VM_ROOMCHG_SERIAL): game_change_room keeps them.
        (*(volatile u8*)VM_ROOMCHG_SERIAL) = (*(volatile u8*)CHORE_SERIAL);
#if GAME_EGO_DYNAMIC
        // loadRoomWithEgo (spawn x $FFFE) moves VAR_EGO: bind it first.
        if (FETCH_BYTE(2) == 0xFE && FETCH_BYTE(3) == 0xFF) vm_ego_sync();
#endif
        (*(volatile u8*)VM_SPAWN_X_LO) = FETCH_BYTE(2);
        (*(volatile u8*)VM_SPAWN_X_HI) = FETCH_BYTE(3);
        (*(volatile u8*)VM_SPAWN_Y_LO) = FETCH_BYTE(4);
        (*(volatile u8*)VM_SPAWN_Y_HI) = FETCH_BYTE(5);
        // Bank-18 body: (0xFFFF spawn → preserve actors + snapshot $1CD1 +
        // zero spawn) else clear preserve; and room 0 → blank screen.
        __asm__("lda #$56\nsta $CF07\njsr $1D00");
        // Advance PC past the opcode
        __asm__("lda #6\njsr _vm_pc_advance");
        if ((*(volatile u8*)VM_PENDING_ROOM) != 0) {
            // Room-local scripts (bank==0): stop the slot (killed on room change anyway).
            // Global scripts (bank!=0): yield so the script survives the room change
            // and resumes in the new room (e.g., cutscene script 117 loads rooms 70/72).
            // NOTE: vm_get_slot_bank() returns in A register. cc65 captures it correctly
            // via the function call ABI, but we must store to a volatile to compare.
            (*(volatile u8*)0xCF54) = vm_get_slot_bank();
#if GAME_XROOM_BY_SLOT_BANK
            // A v5 room's local scripts run from its script bank, not bank 0.
            // Yielded, MI2's LS_202 went on past loadRoom(82) and undid the map's
            // entry script.  ScummVM's startScene ends the running local script.
            if ((*(volatile u8*)0xCF54) == (*(volatile u8*)ROOM_SCRIPT_BANK))
                (*(volatile u8*)0xCF54) = 0;
#endif
            if ((*(volatile u8*)0xCF54) != 0) {
                VM_YIELD_FLAG = YIELD_YIELD;
            } else {
                VM_YIELD_FLAG = YIELD_STOP;
            }
        }
        // Room 0: no yield/stop — script continues to next opcode
    }
    else if (CACHED_OP == OP_SETCAMERA) {
        // SETCAMERA: Instant camera reposition (game loop handles reload)
        // Bytecode format: 0x38 x_lo x_hi (3 bytes; $FFFF = x from the stack)
        cam_x_operand();
        (*(volatile u8*)VM_SETCAMERA_X_LO) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)VM_SETCAMERA_X_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI);
        (*(volatile u8*)VM_PENDING_SETCAMERA) = 1;
        (*(volatile u8*)VM_CAMERA_FOLLOW) = 0;  // Stop following actor
        __asm__("lda #3\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_START_SCRIPT_V) {
        // START_SCRIPT_V: startScript with the id popped from the eval
        // stack (>= 200 room-local, else global).  vm/vm_slot_helpers.s.
        if (vm_op_start_script_v()) return;   // busy: YIELD_YIELD, retry
    }
    // ========== Sound ==========
    else if (CACHED_OP == OP_SETSCREEN) {
        // SETSCREEN(top, bottom): viewport bounds.  Bytecode: 0x74 top bottom.
        // SCUMM64 only tracks the binary "fullscreen vs game area" distinction
        // (bottom >= 200 → fullscreen, suppress UI); the actual top/bottom
        // pixel values aren't honored.  SCUMM uses (0,200) for cutscenes
        // and (0,144) for normal gameplay; the boot-time room metadata
        // flag (ROOM_FLAG_FULLSCREEN, set by ls.py's fullscreen heuristic)
        // already covers most rooms — this runtime override is for
        // SC_001's intro/credits sequence and any cutscene that re-mode-
        // switches mid-room.  vm_rom.bin cannot link room_fullscreen, so
        // the request goes through VM_SETSCREEN_REQ, which
        // game/handle_input.s applies each pass.
        u8 bottom = FETCH_BYTE(2);
        (*(volatile u8*)VM_SETSCREEN_REQ) = (bottom >= 200) ? 1 : 0;
        __asm__("lda #3\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_CUTSCENE) {
        // CUTSCENE: Increment nesting counter + freeze scripts.
        // Matches ScummVM's beginCutscene(): increments cutSceneStackPointer,
        // sets slot's cutsceneOverride, calls freezeScripts().
        // $1DAE tracks per-slot cutscene ownership (1 bit per slot).
        // Only actually freeze on the outermost call (counter was 0).
        // When a room script is killed by vm_kill_room_slots, its bit in
        // $1DAE is checked and cutscene_active is decremented accordingly.
        TEMP_RESULT_LO = (*(volatile u8*)VM_CUTSCENE_ACTIVE);
        (*(volatile u8*)VM_CUTSCENE_ACTIVE) = TEMP_RESULT_LO + 1;
        // Set cutscene ownership bit for this slot
        vm_set_cutscene_bit();
        if (TEMP_RESULT_LO == 0) {
            vm_freeze_scripts();
        }
        __asm__("jsr _vm_inc_pc");
        // Phase 2: on outermost begin, dispatch VAR_CUTSCENE_START_SCRIPT
        // (Var[35] per ScummVM's ScummEngine::setupScummVars). Mirrors
        // ScummVM beginCutscene's runScript call. Inert when Var[35]==0.
        // Engine reads only the low byte — script numbers fit in 8 bits.
        if (TEMP_RESULT_LO == 0) {
            // Remember the outermost arg for the matching end script (the
            // converter staged it into Global[20]; see OP_ENDCUTSCENE).
            (*(volatile u8*)VM_CUTSCENE_OUTER_ARG) = (*(volatile u8*)(0xCC20 + 2*20));
            TEMP_RESULT_LO = (*(volatile u8*)(0xCC20 + 2*35));
            if (TEMP_RESULT_LO != 0) {
                (*(volatile u8*)0xCF04) = TEMP_RESULT_LO;  // PARAM_A
                vm_start_global_nested_impl();
            }
        }
    }
    else if (CACHED_OP == OP_BEGINOVERRIDE) {
        // BEGINOVERRIDE addr_lo addr_hi: register an ESC-skip target for the
        // surrounding cutscene. Mirrors ScummVM o5_beginOverride: writes the
        // slot's resume PC into per-slot CUTSCENE_PTR[ACTIVE_SLOT] so the
        // ESC handler can resume the right slot (was slot-0-only previously).
        (*(volatile u8*)VM_OVERRIDE_ACTIVE) = 1;
        (*(volatile u8*)VM_OVERRIDE_ADDR_LO) = FETCH_BYTE(1);
        (*(volatile u8*)VM_OVERRIDE_ADDR_HI) = FETCH_BYTE(2);
        vm_save_cutscene_ptr();
        __asm__("lda #3\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_SOUND_CMD || CACHED_OP == OP_SOUND_QUERY) {
        // $1C subop id_lo id_hi / $3F flags id_lo id_hi (both fixed 4
        // bytes, exact match — the old masked (op & 0x1F) == 0x1C
        // startSound stub and its $7C/$7D exclusion dance are gone; the
        // converter emits only these exact bytes). Bit 7 of the first
        // param byte: id operand is a global var INDEX (converter-
        // remapped), else a 16-bit immediate.
        //
        // Only the operand FETCH stays here (a Bank-17 call); everything
        // else — including the var-form resolve, which for a plain global
        // is just a fixed-RAM read at $CC20+2*idx — happens in the cold
        // Bank-18 bodies (vm/conv_vmops.c, cf. OP_FOLLOWCAM). Bank 17 is
        // byte-for-byte full; keep this caller minimal.
        //   $1C → CONV_FUNC_VM_SOUND_CMD ($5A): push (cmd, id) into the
        //         SID driver's command ring + reset VAR_MUSIC_TIMER on
        //         start (ScummVM o5_startSound).
        //   $3F → CONV_FUNC_VM_SOUND_QUERY ($5B): isSoundRunning(id) →
        //         VM_GLOBAL_VAL (incl. pending mailbox STARTs), pushed
        //         to the eval stack below.
        (*(volatile u8*)0x03B4) = FETCH_BYTE(1);   // SND_P1 (subop/flags)
        (*(volatile u8*)0x03B5) = FETCH_BYTE(2);   // SND_P2 (id_lo / var idx)
        (*(volatile u8*)0x03B6) = FETCH_BYTE(3);   // SND_P3 (id_hi)
        if (CACHED_OP == OP_SOUND_CMD) {
            __asm__("lda #$5A\nsta $CF07\njsr $1D00");
        } else {
            __asm__("lda #$5B\nsta $CF07\njsr $1D00");
            vm_eval_push();
        }
        __asm__("lda #4\njsr _vm_pc_advance");
    }
#if GS_SOUND_RESULT_ADDR
    else if (CACHED_OP == OP_SOUND_KLUDGE) {
        // [args] $BB n: the body (vm/conv_sound.s) pops the n args itself.
        (*(volatile u8*)0x03B4) = FETCH_BYTE(1);   // SND_P1 (n)
        __asm__("lda #$62\nsta $CF07\njsr $1D00");
        __asm__("lda #2\njsr _vm_pc_advance");
    }
#endif
    // ========== Stubs with SCUMM v5 variable params ==========
    else if (CACHED_OP == OP_MUL) {
        // MUL: Pop a,b; push b*a (assembly handler, 16-bit, advances PC)
        vm_op_mul();
    }
    else if ((CACHED_OP & 0x1F) == 0x1E && CACHED_OP != OP_GETACTROOM
             && CACHED_OP != OP_STR_GETCHAR) {
        // walkActorTo (SCUMM base 0x1E): actor(B), x(W), y(W)
        // Exclusion: 0x7E (OP_STR_GETCHAR) shares low 5 bits with 0x1E
        // (both & 0x1F == 0x1E); it's handled by the dedicated dispatcher
        // earlier in the chain.  Without the exclusion, STR_GETCHAR is
        // misinterpreted as a walkActorTo variant and PC desyncs.
        // SCUMM v5 encoding: bit7=actor var, bit6=x var, bit5=y var
        // Setup for variable parameter fetching
        (*(volatile u8*)VM_OPCODE) = CACHED_OP;
        (*(volatile u8*)VM_FETCH_OFFSET) = 1;  // Start after opcode

        // Fetch actor (byte param, bit 7) - store actor ID as pending walk flag
        vm_fetch_byte_param(0x80);
        (*(volatile u8*)0xCF56) = (*(volatile u8*)VM_GLOBAL_VAL_LO);  // temp: actor ID

        // The mailbox holds ONE walk, drained after the tick, and ScummVM has
        // no such limit (startWalkActor runs inside the opcode).  So a walk
        // for ANOTHER actor already queued this tick must not be clobbered:
        // start it NOW (MAINCALL -> npc_walk.s drain_pending_walk), then queue
        // this one.  Checked before x/y are fetched, because those land in
        // the shared VM_WALK_X/Y.  The same actor overwrites (the later walk
        // wins, as in SCUMM); $FF is loadRoomWithEgo's walk-to arm, not an
        // actor, and is overwritten as before.  Found when MI1's click
        // router stopped pre-walking the ego: on the island map SC_033's
        // walkActorTo(ego) was lost to LS_200's walkActorTo(monkey) in the
        // same tick, and the exit's relative putActor ran from the ego's
        // unmoved position.
        //
        // NOT a busy-retry (yield without advancing, re-run next tick), as it
        // was until 2026-10-19: re-running re-fetched the operands from the
        // converter's scratch globals (Var[0] actor, Var[248]/[249] x/y),
        // which other scripts rewrite in between.  The Damn Forest's two
        // fireflies (LS_201) each walkActor(Var[0], ...); the other one's
        // getActorMoving left a 1 in Var[0], so the retried walk went to the
        // ego, who then followed the fireflies' random targets forever.
        // The actor id is re-read after the flush: the drain may reuse $CF56.
        TEMP_RESULT_LO = (*(volatile u8*)VM_PENDING_WALK);
        if (TEMP_RESULT_LO != 0 && TEMP_RESULT_LO != 0xFF
            && TEMP_RESULT_LO != (*(volatile u8*)0xCF56)) {
            mc_walkflush();
            (*(volatile u8*)0xCF56) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        }

        // Fetch x (word param, bit 6)
        vm_fetch_word_param(0x40);
        (*(volatile u8*)VM_WALK_X_LO) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)VM_WALK_X_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI);

        // Fetch y (word param, bit 5)
        vm_fetch_word_param(0x20);
        (*(volatile u8*)VM_WALK_Y_LO) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)VM_WALK_Y_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI);

        // Store actor ID as pending walk flag (non-zero = pending, value = actor)
        (*(volatile u8*)VM_PENDING_WALK) = (*(volatile u8*)0xCF56);
        // Yield after setting walk - game loop will start the walk
        VM_YIELD_FLAG = YIELD_YIELD;
        // Advance PC by fetch offset (variable length instruction)
        // Use VM_PARAM_MASK as temp since we're done with params
        (*(volatile u8*)VM_PARAM_MASK) = (*(volatile u8*)VM_FETCH_OFFSET);
        __asm__("lda $CF5F\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_MSGHI) {
        // OP_MSGHI (0x57): set the high byte of the NEXT message opcode's
        // msg-id.  Emitted by the converter for >255 references (MI1's SC_056)
        // and on every message opcode of a limits.room_msg_wide room.
        // Written straight into the dedicated MSGID_HI_FETCH byte (a normal
        // <256 message never runs OP_MSGHI, so it reads the 0 left by the prior
        // fetch/dialogue-add).  2 bytes (opcode, hi).
        (*(volatile u8*)MSGID_HI_FETCH) = FETCH_BYTE(1);
        __asm__("lda #2\njsr _vm_pc_advance");
    }
    else if ((CACHED_OP & 0x7F) == OP_PRINT_BASE) {
        // Matches exactly {0x14, 0x94}: 0x14 = literal actor, 0x94 =
        // var-encoded actor (SCUMM bit-7 param flag; the converter emits
        // it for `print(Var[n], [Text(...)])` — the print-
        // attribution fix).  vm_fetch_byte_param(0x80) below decodes
        // either form from VM_OPCODE's bit 7.
        // BUG-FIX HISTORY: an earlier `(CACHED_OP & 0x1F) ==
        // OP_PRINT_BASE && CACHED_OP != OP_FINDOBJ` check matched ALL
        // opcodes whose low 5 bits are 0x14 — including OP_SETSCREEN
        // (0x74) — misdispatching SC_001's intro `set_screen 0,144`.
        // The 0x7F mask keeps 0x74 excluded (0x74 & 0x7F = 0x74).
        // print (SCUMM base 0x14): actor(B,bit7), msg_id(B)
        //
        // Capture last-written global value for text variable substitution.
        // VM_GLOBAL_VAL still holds the value from the preceding STG (neither
        // vm_cache_opcode nor vm_check_yield touch $CF5B/$CF5C between opcodes).
        // This snapshot survives until the renderer reads it next frame.
        // PRINT_CAPTURE_ADDR: game.json global_space.print_capture (a slot
        // the game never touches; bmptext_font.s var_to_digits reads it).
        (*(volatile u8*)PRINT_CAPTURE_ADDR)       = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)(PRINT_CAPTURE_ADDR + 1)) = (*(volatile u8*)VM_GLOBAL_VAL_HI);

        (*(volatile u8*)VM_OPCODE) = CACHED_OP;
        (*(volatile u8*)VM_FETCH_OFFSET) = 1;

        // Fetch actor (byte param, bit 7)
        vm_fetch_byte_param(0x80);
        (*(volatile u8*)0xCF57) = (*(volatile u8*)VM_GLOBAL_VAL_LO);  // temp: save actor

        // Fetch msg_id (byte param, bit 6) - our simplified text handling
        vm_fetch_byte_param(0x40);

        // Guard: don't overwrite a pending global script message (0xFE).
        // Local entry scripts can issue PRINTs during the room-change tick loop;
        // the global script's message must take priority.
        if ((*(volatile u8*)VM_PENDING_MSG) != 0xFE) {
            (*(volatile u8*)VM_MSG_ACTOR) = (*(volatile u8*)0xCF57);
            (*(volatile u8*)VM_PENDING_MSG) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
            (*(volatile u8*)VM_MSG_TYPE) = 2;  // Actor speech type
            (*(volatile u8*)VM_MSG_ACTIVE) = 1;
#if GS_TALK_ACTOR_ADDR
            vm_talk_actor_sync();     // VAR_TALK_ACTOR = speaker (vm_fetch.s)
#endif
#if GAME_TEXT_POSITION
            vm_text_slot_resolve();   // anchor + row for the speech dispatch
#endif
            // Record which slot owns this raw pending so the message-routing
            // tail only lets THIS slot set up DLG_SOURCE (see romcall.h
            // VM_PENDING_MSG_OWNER).
            (*(volatile u8*)VM_PENDING_MSG_OWNER) = (*(volatile u8*)VM_ACTIVE_SLOT);
        }
#if GAME_TEXT_POSITION
        else {
            vm_text_slot_drop();      // held behind a $FE message
        }
#endif

        // Advance PC by fetch offset
        // Guard: ensure we advance at least 3 bytes (opcode + 2 params)
        if ((*(volatile u8*)VM_FETCH_OFFSET) < 3) {
            (*(volatile u8*)VM_FETCH_OFFSET) = 3;
        }
        (*(volatile u8*)VM_PARAM_MASK) = (*(volatile u8*)VM_FETCH_OFFSET);
        __asm__("lda $CF5F\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_PRINTEGO_SCUMM) {
        // PRINTEGO_SCUMM (0xD8): msg_id - print using ego's talk color
        // Capture last-written global for text variable substitution (same as PRINT_BASE)
        (*(volatile u8*)PRINT_CAPTURE_ADDR)       = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)(PRINT_CAPTURE_ADDR + 1)) = (*(volatile u8*)VM_GLOBAL_VAL_HI);
        if ((*(volatile u8*)VM_PENDING_MSG) != 0xFE) {
            (*(volatile u8*)VM_MSG_ACTOR) = VM_EGO_ACTOR;  // VAR(VAR_EGO)
            (*(volatile u8*)VM_PENDING_MSG) = FETCH_BYTE(1);
            (*(volatile u8*)VM_MSG_TYPE) = 2;
            (*(volatile u8*)VM_MSG_ACTIVE) = 1;
#if GS_TALK_ACTOR_ADDR
            vm_talk_actor_sync();
#endif
#if GAME_TEXT_POSITION
            vm_text_slot_resolve();
#endif
            (*(volatile u8*)VM_PENDING_MSG_OWNER) = (*(volatile u8*)VM_ACTIVE_SLOT);
        }
#if GAME_TEXT_POSITION
        else {
            vm_text_slot_drop();
        }
#endif
        __asm__("lda #2\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_PRINT) {
        // PRINT: msg_id - display message (legacy, fixed color)
        if ((*(volatile u8*)VM_PENDING_MSG) != 0xFE) {
            // Narrator line: stamp VM_MSG_ACTOR = 0xFF (ScummVM's
            // setTalkingActor(0xFF) analog).  vm_msg_actor is a sticky
            // mailbox — without this, a narrator/fallback line after an
            // ego print inherits actor 1 and the talk-anim gate
            // (game/ego_sprite.s) flaps ego's mouth for text that isn't his
            // (the print-attribution fix).
            (*(volatile u8*)VM_MSG_ACTOR) = 0xFF;
            (*(volatile u8*)VM_PENDING_MSG) = FETCH_BYTE(1);
            (*(volatile u8*)VM_MSG_TYPE) = 0;
#if GS_TALK_ACTOR_ADDR
            vm_talk_actor_sync();
#endif
            (*(volatile u8*)VM_PENDING_MSG_OWNER) = (*(volatile u8*)VM_ACTIVE_SLOT);
        }
        __asm__("lda #2\njsr _vm_pc_advance");
    }
    // OP_PRINTEGO (0x52) dispatch removed — converter only
    // emits OP_PRINTEGO_SCUMM (0xD8); the legacy 0x52 handler was dead.
    else if (CACHED_OP == OP_INCG) {
        // INCG: Increment global[n]
        // Bytecode format: 0x17 var_idx
        (*(volatile u8*)VM_GLOBAL_IDX) = FETCH_BYTE(1);
        vm_read_global();
        TEMP_RESULT_LO = (*(volatile u8*)VM_GLOBAL_VAL_LO) + 1;
        (*(volatile u8*)VM_GLOBAL_VAL_LO) = TEMP_RESULT_LO;
        if (TEMP_RESULT_LO == 0) {
            (*(volatile u8*)VM_GLOBAL_VAL_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI) + 1;
        }
        vm_write_global();
        __asm__("lda #2\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_DECG) {
        // DECG: Decrement global[n]
        // Bytecode format: 0x18 var_idx
        (*(volatile u8*)VM_GLOBAL_IDX) = FETCH_BYTE(1);
        vm_read_global();
        // Decrement 16-bit value with borrow
        if ((*(volatile u8*)VM_GLOBAL_VAL_LO) == 0) {
            (*(volatile u8*)VM_GLOBAL_VAL_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI) - 1;
        }
        (*(volatile u8*)VM_GLOBAL_VAL_LO) = (*(volatile u8*)VM_GLOBAL_VAL_LO) - 1;
        vm_write_global();
        __asm__("lda #2\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_BAND) {
        // BAND: Bitwise AND (assembly handler)
        vm_op_band();
    }
    else if (CACHED_OP == 0x69) {
        // VERB_OFF: Assembly handler sets VERBOP_VERB_OFF, advances PC
        vm_op_verb_off();
    }
    else if (CACHED_OP == 0x6C) {
        // DLG_PRINT_EGO: print ego's dialogue line from C-side stored msg_id
        vm_op_dlg_print_ego();
    }
    else if (CACHED_OP == OP_WAIT) {
        // WAIT (0xAE): Unified wait opcode with sub-operations
        // Format: 0xAE sub_op [params]
        if (FETCH_BYTE(1) == WAIT_MESSAGE) {
            // WaitForMessage: wait for text to finish (no additional params)
            // Check VM_MSG_ACTIVE flag at $CF92 - if set, yield and retry.
            // Also yield if a message is PENDING but not yet displayed
            // (VM_PENDING_MSG != 0xFF). This happens when PRINT and
            // WAIT_MESSAGE execute in the same tick — the game loop hasn't
            // had a chance to call bmptext yet. Without this check, the
            // script skips past WAIT_MESSAGE immediately during room
            // transition startup loops (e.g. cutscene script 117).
            if ((*(volatile u8*)0xCF92) != 0 ||
                (*(volatile u8*)VM_PENDING_MSG) != 0xFF) {
                // Message active or pending — yield without advancing PC
                VM_YIELD_FLAG = YIELD_YIELD;
            } else {
                // Message done - advance past opcode + sub-op, then yield.
                // The yield is a barrier: when several slots are stacked on
                // the same WAIT_MESSAGE and the message ends, we want all of
                // them to advance past their WAIT this frame before any of
                // them gets to run its next opcode (often a fresh PRINT,
                // which would re-set VM_MSG_ACTIVE and re-trap later slots
                // for another full message duration). The Circus dialog
                // hangs without this (freezing every slot but the dialog
                // owner would also close the race; this replaces that).
                __asm__("lda #2\njsr _vm_pc_advance");
                VM_YIELD_FLAG = YIELD_YIELD;
            }
        } else if (FETCH_BYTE(1) == WAIT_ACTOR) {
            // WaitForActor: wait for actor to stop walking
            // Format: 0xAE 0x00 actor_id
            // Use $CF56 as temp for wait type (safe - used by putActor which is done)
            (*(volatile u8*)0xCF56) = FETCH_BYTE(2);  // actor_id
#if GAME_EGO_DYNAMIC
            if ((*(volatile u8*)0xCF56) == 0xFF) {     // on the eval stack
                vm_eval_pop();
                (*(volatile u8*)0xCF56) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
            }
#endif
            __asm__("lda #3\njsr _vm_pc_advance");
            // Choose wait type based on actor→NPC slot mapping
            // EGO_ACTOR_ID = ego, others = NPC (check slot actor IDs at $02D8/$02D9)
#if GAME_XNPC
            // A painted extra NPC's walk either swaps it into a slot first
            // (game/npc_extra.s; the walk opcode yields until that is done)
            // or runs on its own walker 2/3 (an IgnoreBoxes actor while no
            // slot actor stands still): then VM_XN_WALK says so, and this
            // wait runs again next tick, as ScummVM's o5_wait re-runs itself.
            // Never the slot 1 default below (somebody else's walk).  (The
            // re-run re-reads the actor operand: a GAME_EGO_DYNAMIC eval-stack
            // operand would pop twice; no such game paints extra NPCs.)
            if ((*(volatile u8*)VM_XN_ACTOR) != (*(volatile u8*)0xCF56) &&
                (*(volatile u8*)(VM_XN_ACTOR + 1)) != (*(volatile u8*)0xCF56)) {
#endif
            if ((*(volatile u8*)0xCF56) == EGO_ACTOR_ID) {
                (*(volatile u8*)0xCF56) = WAIT_WALK;
            } else if ((*(volatile u8*)0x02D9) == 0 || (*(volatile u8*)0xCF56) == (*(volatile u8*)0x02D8)) {
                // Default to NPC slot 0 when only one NPC exists
                (*(volatile u8*)0xCF56) = WAIT_NPC0_WALK;
            } else {
                (*(volatile u8*)0xCF56) = WAIT_NPC1_WALK;
            }
            // Set slot to waiting state using assembly helper
            (*(volatile u8*)VM_GLOBAL_VAL_LO) = (*(volatile u8*)0xCF56);
            vm_set_slot_state(SLOT_WAITING);
            VM_YIELD_FLAG = YIELD_YIELD;
#if GAME_XNPC
            } else if (((*(volatile u8*)VM_XN_ACTOR) == (*(volatile u8*)0xCF56) &&
                        (*(volatile u8*)VM_XN_WALK)) ||
                       ((*(volatile u8*)(VM_XN_ACTOR + 1)) == (*(volatile u8*)0xCF56) &&
                        (*(volatile u8*)(VM_XN_WALK + 1)))) {
                if (VM_PC_LO < 3) --VM_PC_HI;      /* back over 0xAE 0x00 actor */
                VM_PC_LO -= 3;
                VM_YIELD_FLAG = YIELD_YIELD;
            }
#endif
        } else if (FETCH_BYTE(1) == WAIT_CAMERA_SUBOP) {
            // WaitForCamera: wait for camera pan to finish (no additional params)
            // Check VM_CAMERA_PANNING flag - if set, yield and retry
            if ((*(volatile u8*)VM_CAMERA_PANNING) != 0) {
                // Camera still panning - set WAIT state
                __asm__("lda #2\njsr _vm_pc_advance");
                (*(volatile u8*)VM_GLOBAL_VAL_LO) = WAIT_CAMERA;
                vm_set_slot_state(SLOT_WAITING);
                VM_YIELD_FLAG = YIELD_YIELD;
            } else {
                // Camera done - advance past opcode + sub-op
                __asm__("lda #2\njsr _vm_pc_advance");
            }
        } else if (FETCH_BYTE(1) == WAIT_SENTENCE_SUBOP) {
            // waitForSentence (ScummVM o5_wait SO_WAIT_FOR_SENTENCE): block
            // until the sentence queue is drained AND VAR_SENTENCE_SCRIPT
            // (Global[33], normally SC_002) is not running. Paired with
            // OP_DO_SENTENCE_ARGS. Three "busy" signals cover the dispatch
            // pipeline so we never advance early:
            //   - VM_PENDING_SENTENCE set: queued, check_pending_sentence
            //     hasn't consumed it yet.
            //   - SENTENCE_START_CMD ($19C1, relocated 2026-07-25) != 0:
            //     SC_002 start deferred to
            //     the next vm_tick_phase1; slot not allocated yet.
            //   - sentence script active in some slot (vm_is_script_running).
            // Plus a SCUMM64-specific bridge.  (A second one, the queued
            // startObject flag $CFAA, went when startObject became nested.)
            //   - VM_CUTSCENE_ACTIVE ($CFA5): the spawned handler chain is
            //     mid-cutscene (room-48 LS_204/205 putActor ego onto the
            //     cable mount). Without these, waitForSentence returned the
            //     instant SC_002 ended and LS_203 read ego's box BEFORE the
            //     mount script repositioned it → the crossing never landed.
            //   ScummVM has no such test: a script that waits inside its OWN
            //   cutscene would never go on (Zak's SC_073).  game.json dialect
            //   "wait_sentence_in_cutscene" drops it.
            if ((*(volatile u8*)VM_PENDING_SENTENCE) != 0 ||
                (*(volatile u8*)0x19C1) != 0
#if GAME_SENTENCE_STACK
                || (*(volatile u8*)SENT_STACK_N) != 0
#endif
#if !GAME_WAIT_SENTENCE_IN_CUTSCENE
                || (*(volatile u8*)0xCFA5) != 0
#endif
                ) {
                VM_YIELD_FLAG = YIELD_YIELD;   // still busy — re-poll, no advance
            } else {
                // target = Global[33] lo (the sentence script's NUMBER).  This
                // now matches room-local sentence scripts too: they used to be
                // started from a bytecode offset with slot id 0, so this poll
                // could never see them and waitForSentence returned early.
                (*(volatile u8*)0xCFE0) = (*(volatile u8*)0xCC62);
                vm_is_script_running();
                if ((*(volatile u8*)VM_GLOBAL_VAL_LO) != 0) {
                    VM_YIELD_FLAG = YIELD_YIELD; // SC_002 running — re-poll
                } else {
                    // Sentence complete — advance past opcode + sub-op.
                    __asm__("lda #2\njsr _vm_pc_advance");
                }
            }
        } else {
            // Unknown wait sub-op - skip opcode+subop, continue
            (*(volatile u8*)0xCFFD) = FETCH_BYTE(1);  // Store sub-op for debug
            __asm__("lda #2\njsr _vm_pc_advance");
        }
    }
    else if (CACHED_OP == OP_DIV) {
        // DIV: Pop a,b; push b/a (assembly handler, 16-bit signed, advances PC)
        vm_op_div();
    }
    else if (CACHED_OP == OP_XSCALE) {
        // XSCALE (1 byte): SCUMM x -> SCUMM64 x.  Clamps a negative to 0 exactly
        // as ls.py's _scale_x does — SCUMM64's walkbox pipeline cannot route to a
        // negative X, so "off the left edge" becomes "the left edge".
        vm_eval_pop();                 // -> VM_GLOBAL_VAL_LO/HI
        if ((*(volatile u8*)VM_GLOBAL_VAL_HI) & 0x80) {
            (*(volatile u8*)VM_GLOBAL_VAL_LO) = 0;
            (*(volatile u8*)VM_GLOBAL_VAL_HI) = 0;
        } else {
            __asm__("lsr $CF5C");      // VM_GLOBAL_VAL_HI
            __asm__("ror $CF5B");      // VM_GLOBAL_VAL_LO
        }
        vm_eval_push();
        __asm__("jsr _vm_inc_pc");
    }
    else if (CACHED_OP == OP_DUP) {
        // DUP: Duplicate top of stack
        // [..., a] -> [..., a, a]
        if (STACK_PTR >= 1) {
            if (STACK_PTR == 1) {
                EVAL_STACK_1_LO = EVAL_STACK_0_LO;
                EVAL_STACK_1_HI = EVAL_STACK_0_HI;
            } else if (STACK_PTR == 2) {
                EVAL_STACK_2_LO = EVAL_STACK_1_LO;
                EVAL_STACK_2_HI = EVAL_STACK_1_HI;
            } else if (STACK_PTR == 3) {
                EVAL_STACK_3_LO = EVAL_STACK_2_LO;
                EVAL_STACK_3_HI = EVAL_STACK_2_HI;
            }
            // Stack overflow protection
            if (STACK_PTR < 8) {
                STACK_PTR = STACK_PTR + 1;
            }
        }
        __asm__("jsr _vm_inc_pc");
    }
    else if (CACHED_OP == OP_DROP) {
        // DROP: Pop and discard top of stack
        // [..., a] -> [...]
        if (STACK_PTR > 0) {
            STACK_PTR = STACK_PTR - 1;
        }
        __asm__("jsr _vm_inc_pc");
    }
    else if (CACHED_OP == OP_SETBOXFLAGS) {
        // setBoxFlags(box, flags): 3 bytes, fire-and-forget
        // Handled entirely in assembly for space efficiency
        vm_set_box_flags();
    }
    else if (CACHED_OP == OP_GETDIST) {
        // getDist: both args on eval stack, handled by assembly
        vm_handle_getdist();
    }
    else if (CACHED_OP == OP_DELAY_VAR) {
        // delayVariable: pop 16-bit delay from stack, set slot DELAYED directly
        vm_handle_delay_var();
    }
    // ========================================================================
    // Phase 8: Object & Inventory opcodes
    // ========================================================================
    else if (CACHED_OP == OP_PICKUP) {
        // PICKUP: Pick up object into player inventory
        // Bytecode format: 0x33 obj_id
        // Owner is written SYNCHRONOUSLY (vm_set_owner) — see the comment
        // there.  VM_PENDING_PICKUP still carries the id to the Bank-18
        // putState(obj,1) helper, which must also stay synchronous so a
        // later setState in the same script run wins.
        (*(volatile u8*)VM_PENDING_PICKUP) = FETCH_BYTE(1);
        vm_set_owner(FETCH_BYTE(1), VM_EGO_ACTOR);
        // A pickup runs the inventory script with arg 1 (ScummVM
        // o4_pickupObject: runInventoryScript(1)) — MI1's SC_009 then
        // scrolls the window to show the new item.
        (*(volatile u8*)VM_INV_DIRTY) |= VM_INV_DIRTY_PICKUP;
        __asm__("jsr _vm_pickup_state_sync");
        __asm__("lda #2\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_SETOWN) {
        // SETOWN: Set object owner
        // Bytecode format: 0x32 obj_id owner
        vm_set_owner(FETCH_BYTE(1), FETCH_BYTE(2));
        __asm__("lda #3\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_DRAW_OBJECT || CACHED_OP == OP_DRAW_OBJECT_V) {
        // DRAW_OBJECT: reposition an object's hit-box at runtime.
        // Bytecode: 0x05 obj_lo obj_hi x_lo x_hi y (6 bytes)
        //
        // x is already in SCUMM64 game coords (converter halves SCUMM cell*8 to
        // /2 game-coord pixels). y is in pixels (0-143). The asm helper walks
        // current_room_objects, updates the matching RoomObject's x/y, and
        // shifts walk_x/walk_y by the same delta — matching ScummVM's
        // o5_drawObject for GF_SMALL_HEADER (v3/v4) games.
        //
        // Applied synchronously (the call below blocks until the body
        // returns), so multiple OP_DRAW_OBJECTs in a row all apply — required
        // by the forest entry script which calls drawObject ~10 times per
        // pseudo-room (and ~100 times in room 058's init sweep).
        // Params live at $02BF-$02C3, NOT $0281-$0285: the wide-scroll column
        // helper owns $0283-$0284 (HELPER_SCR_COL, HELPER_ROWS).  The impl
        // recomputes $0283 each column load but
        // HELPER_ROWS ($0284) persists from load_wide_view — a drawObject's
        // x_hi byte left there made the next coarse-scroll blit run 32 rows
        // instead of 18, overwriting MAIN code past the bitmap and crashing
        // the alley after the Fester cutscene.  See gfx/conv_drawobj.s.
        (*(volatile u8*)0x02BF) = FETCH_BYTE(1);  // obj_lo ($FFFF = var form)
        (*(volatile u8*)0x02C0) = FETCH_BYTE(2);  // obj_hi
        (*(volatile u8*)0x02C1) = FETCH_BYTE(3);  // x_lo
        (*(volatile u8*)0x02C2) = FETCH_BYTE(4);  // x_hi
        (*(volatile u8*)0x02C3) = FETCH_BYTE(5);  // y
        // Var form (0x54) shares this handler and its 6-byte layout; the
        // converter writes $FFFF (never a valid object id) in the two inline
        // obj bytes and the real id is popped off the eval stack instead.
        // Bank 17 is byte-exact full, so ALL this side pays is the pop —
        // vm_eval_pop() leaves the id at VM_GLOBAL_VAL_LO/HI ($CF5B/$CF5C),
        // fixed addresses, and the Bank-18 body resolves the sentinel from
        // there (gfx/conv_drawobj.s @resolve_var_obj, which lives in the ROMH
        // half where there is room).  Staging it here instead cost 3 bytes
        // more than Bank 17 had.
        if (CACHED_OP == OP_DRAW_OBJECT_V)
            vm_eval_pop();                        // obj_id -> VM_GLOBAL_VAL_*
        // Body relocated to Bank 18 to reclaim ~139 B of VM ROM.
        // Reach it via the Bank-17→18 cart-on trampoline at $1D00: set FUNC_ID
        // ($CF07) = CONV_FUNC_DRAW_OBJECT (0x53), then JSR the stub, which flips
        // to Bank 18, runs the dispatcher, and restores Bank 17.  Cannot use
        // the $0200 path (it kills the cart on exit → would crash this Bank-17
        // caller).  See romcall_asm.s VM_BANK18_CALL_ADDR.
        __asm__("lda #$53\nsta $CF07\njsr $1D00");
        __asm__("lda #6\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_IS_SCRIPT_RUNNING_V) {
        // OP_IS_SCRIPT_RUNNING_V (0x77, 1 byte): pop 16-bit script_num from
        // eval stack, push 1 if any slot is running that script, else 0.
        // Converter emits this for any SCUMM `isScriptRunning(VarN)` —
        // without it, the converted loop reads stale Var[0] and spins.
        // Fixed SC_70's pirate-dialogue poll.
        vm_eval_pop();  // VM_GLOBAL_VAL_LO/HI = script_num
        (*(volatile u8*)0xCFE0) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        vm_is_script_running();
        vm_eval_push();
        __asm__("jsr _vm_inc_pc");
    }
    // ========================================================================
    // Variable-ref object ops: obj_id popped from eval stack
    // ========================================================================
    else if (CACHED_OP == OP_SETSTATE_VAR) {
        // SETSTATE_VAR: Pop obj_id from stack, set state
        // Bytecode format: 0x48 state (2 bytes)
        // Shared asm handler — see the OP_SETSTATE case above.
        __asm__("jsr _vm_op_setstate");
    }
    else if (CACHED_OP == OP_ACTOR_CLASS) {
        // Actor classes 20/21/22 + class 0:
        // per-actor VM_ACTOR_CLASS state.
        vm_op_actor_class();
    }
    else if (CACHED_OP == OP_GETSTATE_VAR) {
        // GETSTATE_VAR: Pop obj_id from stack, push state (wait-for-result)
        // Bytecode format: 0x4A (1 byte)
        vm_eval_pop();  // obj_id -> VM_GLOBAL_VAL_LO/HI
        (*(volatile u8*)VM_GETSTATE_OBJ_LO) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)VM_GETSTATE_OBJ_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI);
        (*(volatile u8*)VM_GETSTATE_RESULT) = 0xFF;  // Mark as pending
        // Persistent-overlay probe — see the OP_GETSTATE case above.
        __asm__("lda #$5C\nsta $CF07\njsr $1D00");
        __asm__("jsr _vm_inc_pc");
        // Synchronous resolve — see the OP_GETSTATE case above.
        mc_getstate();
        (*(volatile u8*)VM_GLOBAL_VAL_LO) = (*(volatile u8*)VM_GETSTATE_RESULT);
        (*(volatile u8*)VM_GLOBAL_VAL_HI) = 0;
        vm_eval_push();
    }
    else if (CACHED_OP == OP_SETOWN_VAR) {
        // SETOWN_VAR: Pop obj_id from stack, set owner
        // Bytecode format: 0x4B owner (2 bytes)
#if GAME_EGO_DYNAMIC
        // owner $FF = the owner was pushed after the object (setOwnerOf(o,
        // VAR_EGO)).
        (*(volatile u8*)0xCF54) = FETCH_BYTE(1);
        if ((*(volatile u8*)0xCF54) == 0xFF) {
            vm_eval_pop();
            (*(volatile u8*)0xCF54) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        }
        vm_eval_pop();  // obj_id -> VM_GLOBAL_VAL_LO/HI
        vm_set_owner16((*(volatile u8*)0xCF54));
#else
        vm_eval_pop();  // obj_id -> VM_GLOBAL_VAL_LO/HI
        vm_set_owner16(FETCH_BYTE(1));   // FULL u16 — see vm_set_owner16
#endif
        __asm__("lda #2\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_GETOWN_VAR) {
        // GETOWN_VAR: Pop obj_id from stack, push owner (wait-for-result)
        // Bytecode format: 0x4C (1 byte)
        // Per-slot getOwn: stash obj in THIS slot's record (offset 4); phase 1
        // resolves+delivers it per-slot — no shared $CF99/$CF9A channel, so
        // SC_023's per-frame getOwner can't clobber it.
        vm_eval_pop();  // obj_id -> VM_GLOBAL_VAL_LO/HI
        // SYNCHRONOUS (see OP_GETOWN).  The FULL u16 id is used: id >= 256
        // is a room object (OWNER_ROOM), never a compact slot's owner.
        vm_getown_sync();
        vm_eval_push();
        __asm__("jsr _vm_inc_pc");
    }
    else if (CACHED_OP == OP_PICKUP_VAR) {
        // PICKUP_VAR: Pop obj_id from stack, pick up
        // Bytecode format: 0x4D (1 byte)
        // Same synchronous putState(obj,1) as OP_PICKUP — see there.
        vm_eval_pop();  // obj_id -> VM_GLOBAL_VAL_LO/HI
        vm_set_owner16(VM_EGO_ACTOR);  // FULL u16 — see vm_set_owner16
        (*(volatile u8*)VM_INV_DIRTY) |= VM_INV_DIRTY_PICKUP;  // see OP_PICKUP
        // The putState(obj,1) companion goes through the $CF95 BYTE mailbox,
        // so it truncates the same way.  Skip it for hi != 0 rather than
        // stamping state 1 onto an unrelated compact object.  hi == 0 with
        // lo >= MAX_OBJECTS still goes through: conv_set_state routes those
        // to the EXT2 side table, which is their real storage.
        if ((*(volatile u8*)VM_GLOBAL_VAL_HI) == 0) {
            (*(volatile u8*)VM_PENDING_PICKUP) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
            __asm__("jsr _vm_pickup_state_sync");
        }
        __asm__("jsr _vm_inc_pc");
    }
    // OP_LDBITVAR (0x45) dispatch removed — converter
    // always emits packed-bit reads via emit_bit_read; the literal
    // OP_LDBITVAR was never reachable.  See OP_LDBITVAR_V for the
    // runtime-indexed form that is reachable.
    // OP_STBITVAR (0x47) dispatch removed — like OP_LDBITVAR,
    // the converter emits packed-bit writes via emit_bit_write; the
    // literal OP_STBITVAR was unreachable.  See OP_STBITVAR_V for the
    // runtime-indexed form that is reachable.  0x47 is now OP_WALKDIST.
    else if (CACHED_OP == OP_LDBITVAR_V) {
        // LDBITVAR_V (0x7C): runtime-indexed bit-variable read.
        // 3 bytes: opcode + bit_base_lo + bit_base_hi.  Pops index from
        // eval stack, pushes Bit[bit_base + index].
        vm_op_ldbitvar_v();
    }
    else if (CACHED_OP == OP_STBITVAR_V) {
        // STBITVAR_V (0x7D): runtime-indexed bit-variable WRITE.
        // 3 bytes: opcode + bit_base_lo + bit_base_hi.  Pops index then
        // value, sets Bit[bit_base + index] = (value != 0).
        vm_op_stbitvar_v();
    }
    else if (CACHED_OP == OP_STR_GETCHAR) {
        // STR_GETCHAR (0x7E): pop OFFSET, push str29_buf[OFFSET & $FF].
        // SCUMM string_ops sub=4 (getStringChar) on slot 29.
        vm_op_str_getchar();
    }
    else if (CACHED_OP == OP_SETOBJNAME) {
        // SETOBJNAME: Set object name override (wait-for-result)
        // Bytecode format: 0x46 obj_lo obj_hi msg_id (4 bytes)
        // Game loop processes and clears pending flag; VM waits for completion
        // so multiple setObjectName calls in one script are each processed.
        // One mailbox: if another script's rename is still pending (MAIN has
        // not applied it yet), wait without advancing and retry next tick —
        // posting now overwrote it.  SC_012 (sentence verb 100) and SC_022
        // (the verb labels) both rename at boot, and the grid lost "Open".
        // Same retry as DIALOGUE_ADD.
        if ((*(volatile u8*)VM_PENDING_SETOBJNAME) != 0) {
            VM_YIELD_FLAG = YIELD_YIELD;
            return;
        }
        (*(volatile u8*)VM_SETOBJNAME_OBJ_LO) = FETCH_BYTE(1);
        (*(volatile u8*)VM_SETOBJNAME_OBJ_HI) = FETCH_BYTE(2);
        // Variable-object form: obj operand $FFFF is a sentinel — the
        // converter pushed the object id on the eval stack right before
        // this opcode (setObjectName(Local[N],...) — the corroding-mug
        // renames).  Only the HI byte is tested: no real SCUMM64 object id
        // has hi byte $FF.  Same 4-byte encoding, so OPCODE_SIZES and the
        // PC advance below are unchanged.
        if ((*(volatile u8*)VM_SETOBJNAME_OBJ_HI) == 0xFF) {
            vm_eval_pop();
            (*(volatile u8*)VM_SETOBJNAME_OBJ_LO) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
            (*(volatile u8*)VM_SETOBJNAME_OBJ_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI);
        }
        (*(volatile u8*)VM_SETOBJNAME_MSG) = FETCH_BYTE(3);
        (*(volatile u8*)VM_PENDING_SETOBJNAME) = 1;

        // Capture the message source for the deferred MAIN apply so a GLOBAL
        // script's setObjectName resolves against its own inline message table,
        // not get_room_message's current-room table.  Mirrors the PRINT-path
        // DLG_SOURCE setup further down (the VM_PENDING_MSG block): a global
        // script has bank!=0 AND msg_off!=0xFFFF; room/streaming scripts have
        // the 0xFFFF msg_off sentinel and are left on the room-message path
        // (SRC_BANK=0, MAIN uses get_room_message — unchanged).  ACTIVE_SLOT is
        // the issuing slot here, so the vm_get_slot_* helpers read the right
        // slot.  See romcall.h VM_SETOBJNAME_SRC_* and the §4 bug doc.
        (*(volatile u8*)VM_SETOBJNAME_SRC_BANK) = 0;
        if (vm_get_slot_bank() != 0) {
            vm_get_slot_msg_off();  // msg_off -> VM_GLOBAL_VAL_LO/HI ($CF5B/$CF5C)
            if (!((*(volatile u8*)VM_GLOBAL_VAL_LO) == 0xFF &&
                  (*(volatile u8*)VM_GLOBAL_VAL_HI) == 0xFF)) {
                (*(volatile u8*)VM_SETOBJNAME_SRC_BANK) = vm_get_slot_bank();
                // msg_tbl = rom_off + msg_off, computed in asm (cc65 gotcha #12:
                // volatile<volatile triggers broken tosltax; mirrors the
                // PRINT-path computation that stores DLG_SOURCE_MSG_TBL).
                // msg_off is still in $CF5B/$CF5C from vm_get_slot_msg_off above.
                __asm__(
                    "lda $CF5B\n"      // msg_off_lo
                    "sta $CF57\n"
                    "lda $CF5C\n"      // msg_off_hi
                    "sta $CF52\n"
                    "jsr _vm_get_slot_rom_off\n"  // rom_off -> $CF5B/$CF5C
                    "lda $CF5B\n"      // rom_off_lo
                    "clc\n"
                    "adc $CF57\n"      // + msg_off_lo
                    "sta $028D\n"      // VM_SETOBJNAME_SRC_TBL_LO
                    "lda $CF5C\n"      // rom_off_hi
                    "adc $CF52\n"      // + msg_off_hi + carry
                    "sta $028E\n"      // VM_SETOBJNAME_SRC_TBL_HI
                );
            }
        }

        // Advance PC by 4
        __asm__("lda #4\njsr _vm_pc_advance");

        // Wait for game loop to process (clears pending flag)
        (*(volatile u8*)VM_GLOBAL_VAL_LO) = WAIT_SETOBJNAME;
        vm_set_slot_state(SLOT_WAITING);
        VM_YIELD_FLAG = YIELD_YIELD;
    }
    else if (CACHED_OP == OP_PANCAMERA) {
        // PANCAMERA: Animate camera to target X position
        // Bytecode format: 0x12 x_lo x_hi (3 bytes; $FFFF = x from the stack)
        cam_x_operand();
        (*(volatile u8*)VM_CAMERA_TARGET_X_LO) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)VM_CAMERA_TARGET_X_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI);
        (*(volatile u8*)VM_CAMERA_PANNING) = 1;
        // WAIT_CAMERA waits on BUSY (cam_gate.s recomputes it each camera pass);
        // set it here so a waitForCamera in the same tick waits for the pan.
        (*(volatile u8*)VM_CAMERA_BUSY) = 1;
        (*(volatile u8*)VM_CAMERA_FOLLOW) = 0;  // Stop following actor
        __asm__("lda #3\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_ROOMSCROLL) {
        // ROOMSCROLL: Set scroll bounds
        // Bytecode format: 0x39 min_lo min_hi max_lo max_hi (5 bytes)
        (*(volatile u8*)VM_CAMERA_MIN_X_LO) = FETCH_BYTE(1);
        (*(volatile u8*)VM_CAMERA_MIN_X_HI) = FETCH_BYTE(2);
        (*(volatile u8*)VM_CAMERA_MAX_X_LO) = FETCH_BYTE(3);
        (*(volatile u8*)VM_CAMERA_MAX_X_HI) = FETCH_BYTE(4);
        __asm__("lda #5\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_FOLLOWCAM) {
        // FOLLOWCAM: Set camera to follow actor.  Bytecode: 0x3B actor_id.
        // Mirrors ScummVM setCameraFollows (engines/scumm/camera.cpp:62-86):
        // when followed actor lives in a different room than the displayed
        // one, ScummVM calls startScene(actor->getRoom()).  We queue
        // VM_PENDING_ROOM so the main loop's handle_room_change runs it.
        // Body in Bank 18 (vm/conv_vmops.c), a pure RAM leaf.  Stage the fetched actor id, then trampoline via
        // $1D00 with FUNC_ID = CONV_FUNC_VM_FOLLOWCAM ($55).  PC advance stays
        // caller-side (cf. OP_DRAW_OBJECT).
        (*(volatile u8*)0x03B3) = FETCH_BYTE(1);   // FCAM_AID
#if GAME_EGO_DYNAMIC
        // $FF = the actor is on the eval stack (actorFollowCamera(Var[n])).
        if ((*(volatile u8*)0x03B3) == 0xFF) {
            vm_eval_pop();
            (*(volatile u8*)0x03B3) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        }
        // A playable actor the ego object does not represent is bound first
        // (MAINCALL -> game/ego_bind.s): followcam then finds its room.
        vm_ego_follow();
#endif
        __asm__("lda #$55\nsta $CF07\njsr $1D00");
        __asm__("lda #2\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_GETINVCOUNT) {
        // GETINVCOUNT: Get inventory count for actor - pushes count to stack
        // Bytecode format: 0x35 actor_id (2 bytes).  actor_id $FF = pop the
        // actor from the eval stack (getInventoryCount(VAR_EGO), MI1 SC_009).
        (*(volatile u8*)VM_GETINVCOUNT_ACTOR) = FETCH_BYTE(1);
        if ((*(volatile u8*)VM_GETINVCOUNT_ACTOR) == 0xFF) {
            vm_eval_pop();
            (*(volatile u8*)VM_GETINVCOUNT_ACTOR) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        }
        (*(volatile u8*)VM_GETINVCOUNT_RESULT) = 0xFF;  // Mark as pending
        __asm__("lda #2\njsr _vm_pc_advance");
        mc_invcount();        // synchronous — phase 2
        (*(volatile u8*)VM_GLOBAL_VAL_LO) = (*(volatile u8*)VM_GETINVCOUNT_RESULT);
        (*(volatile u8*)VM_GLOBAL_VAL_HI) = 0;
        vm_eval_push();
    }
    else if (CACHED_OP == OP_FINDINV) {
        // FINDINV: Find Nth inventory item for actor - pushes obj_id to stack
        // Bytecode format: 0x3D actor_id index (3 bytes).  index is SCUMM's
        // 1-based n (svc_findinv counts from 0).  A byte of $FF pops that
        // operand from the eval stack: index first (pushed last), then the
        // actor — findInventory(VAR_EGO, Local[1]) in MI1 SC_009.
        (*(volatile u8*)VM_FINDINV_ACTOR) = FETCH_BYTE(1);
        (*(volatile u8*)VM_FINDINV_INDEX) = FETCH_BYTE(2);
        if ((*(volatile u8*)VM_FINDINV_INDEX) == 0xFF) {
            vm_eval_pop();
            (*(volatile u8*)VM_FINDINV_INDEX) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        }
        if ((*(volatile u8*)VM_FINDINV_ACTOR) == 0xFF) {
            vm_eval_pop();
            (*(volatile u8*)VM_FINDINV_ACTOR) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        }
        --(*(volatile u8*)VM_FINDINV_INDEX);   // 1-based -> 0-based (0 -> $FF: a miss)
        (*(volatile u8*)VM_FINDINV_RESULT) = 0xFF;  // Mark as pending
        __asm__("lda #3\njsr _vm_pc_advance");
        mc_findinv();         // synchronous — phase 2
        (*(volatile u8*)VM_GLOBAL_VAL_LO) = (*(volatile u8*)VM_FINDINV_RESULT);
        (*(volatile u8*)VM_GLOBAL_VAL_HI) = 0;
        vm_eval_push();
    }
    else if (CACHED_OP == OP_FINDOBJ_V) {
        // FINDOBJ_V: var-indexed coords variant. Layout: 0x72 x_var_idx(2) y_var_idx(2).
        // Both coords are ALWAYS var-encoded here — the converter handles mixed
        // literal/var inputs by staging the literal through a scratch global
        // (Global[0] for x, Global[248] for y typically) so the VM only ever
        // sees "both-var" at this opcode (0x34, the literal form, is retired).
        (*(volatile u8*)VM_OPCODE) = 0x80;           // force var path in vm_fetch_*_param
        (*(volatile u8*)VM_FETCH_OFFSET) = 1;
        vm_fetch_word_param(0x80);                    // x from Global[idx] (word)
        (*(volatile u8*)VM_FINDOBJ_X_LO) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)VM_FINDOBJ_X_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI);
        vm_fetch_byte_param(0x80);                    // y from Global[idx] low byte
        (*(volatile u8*)VM_FINDOBJ_Y) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)VM_FINDOBJ_RESULT) = 0xFF;     // lo: pending flag
        (*(volatile u8*)VM_FINDOBJ_RESULT_HI) = 0x00;  // hi: cleared until svc_findobj fills it
        __asm__("lda #5\njsr _vm_pc_advance");
        // Synchronous resolve.  16-bit result: MI1 SCUMM obj_ids span
        // 0x0100..0x03FF, and u8 truncation once collapsed 869 (0x0365) to
        // 0x65 and broke LS_201's `Local[2] == 869` branch.  Keep both bytes.
        mc_findobj();
        (*(volatile u8*)VM_GLOBAL_VAL_LO) = (*(volatile u8*)VM_FINDOBJ_RESULT);
        (*(volatile u8*)VM_GLOBAL_VAL_HI) = (*(volatile u8*)VM_FINDOBJ_RESULT_HI);
        vm_eval_push();
    }
    else if (CACHED_OP == OP_ACTORFROMPOS_V) {
        // ACTORFROMPOS_V: which ACTOR is at (x,y) — ScummVM o5_actorFromPos.
        // Layout 0x3C x_var_idx(2) y_var_idx(2), var coords only (every call
        // site passes VAR_VIRT_MOUSE_X/Y).  Room 002's LS_203 uses it to see
        // whether the click landed on the monkey; SC_023 as its actor
        // fallback when findObject misses.
        //
        // Borrows the FINDOBJ mailbox as pure scratch — the two queries can
        // never be in flight at once (both resolve inside their own opcode)
        // and this one deliberately does NOT raise the 0xFF pending flag, so
        // the game loop's svc_findobj still sees "nothing pending" and cannot
        // answer an actor query with an object id.
        (*(volatile u8*)VM_OPCODE) = 0x80;           // force var path
        (*(volatile u8*)VM_FETCH_OFFSET) = 1;
        vm_fetch_word_param(0x80);                    // x from Global[idx]
        (*(volatile u8*)VM_FINDOBJ_X_LO) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)VM_FINDOBJ_X_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI);
        vm_fetch_byte_param(0x80);                    // y from Global[idx]
        (*(volatile u8*)VM_FINDOBJ_Y) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        __asm__("lda #5\njsr _vm_pc_advance");
        mc_actorfrompos();
        (*(volatile u8*)VM_GLOBAL_VAL_LO) = (*(volatile u8*)VM_FINDOBJ_RESULT);
        (*(volatile u8*)VM_GLOBAL_VAL_HI) = 0;        // actor ids are u8
        vm_eval_push();
    }
    else if ((CACHED_OP & 0x3F) == OP_WALKOBJ_BASE) {
        // walkActorToObject (SCUMM base 0x36): actor(B), obj(W)
        // SCUMM v5 encoding: bit7=actor var, bit6=obj var
        (*(volatile u8*)VM_OPCODE) = CACHED_OP;
        (*(volatile u8*)VM_FETCH_OFFSET) = 1;

        // Fetch actor (byte param, bit 7) - store for NPC walk routing
        vm_fetch_byte_param(0x80);
        // One-walk mailbox, as walkActorTo above: another actor's walk
        // queued this tick is not clobbered; this one retries next tick
        // (no PC advance).  SC_002's walkActorToObject(ego) shares it with
        // every NPC script that walks by object or actor (MI1's monkey,
        // SC_043's walkActorToActor(2, ego), runs every tick).
        if (vm_pending_walkobj != 0
            && vm_walkobj_actor != (*(volatile u8*)VM_GLOBAL_VAL_LO)) {
            VM_YIELD_FLAG = YIELD_YIELD;
            return;
        }
        (*(volatile u8*)VM_WALKOBJ_ACTOR) = (*(volatile u8*)VM_GLOBAL_VAL_LO);

        // Fetch object ID (word param, bit 6) - store full 16-bit ID
        vm_fetch_word_param(0x40);
        (*(volatile u8*)VM_PENDING_WALKOBJ_LO) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)VM_PENDING_WALKOBJ_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI);

        // Advance PC by fetch offset
        (*(volatile u8*)VM_PARAM_MASK) = (*(volatile u8*)VM_FETCH_OFFSET);
        __asm__("lda $CF5F\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_ENDCUTSCENE) {
        // ENDCUTSCENE: Decrement nesting counter + clear ownership bit.
        // Only unfreeze when outermost cutscene ends (counter reaches 0).
        TEMP_RESULT_LO = (*(volatile u8*)VM_CUTSCENE_ACTIVE);
        if (TEMP_RESULT_LO != 0) {
            TEMP_RESULT_LO = TEMP_RESULT_LO - 1;
            (*(volatile u8*)VM_CUTSCENE_ACTIVE) = TEMP_RESULT_LO;
        }
        // Clear cutscene ownership bit for this slot
        vm_clear_cutscene_bit();
        // ScummVM parity (o5_endCutscene zeroes vm.cutScenePtr): drop this
        // slot's override resume PC.  SCUMM scripts routinely end a cutscene
        // without ENDOVERRIDE; a later cutscene re-using the slot would
        // otherwise satisfy the SPACE-skip abort scan with a stale target.
        vm_clear_cutscene_ptr();
        // ScummVM parity (endCutscene: VAR(VAR_OVERRIDE)=0, script.cpp:1775,
        // unconditional).  Only abortCutscene ever sets Var[5]=1, and nothing
        // else clears it — so a single SPACE-skip anywhere would otherwise
        // poison every later `if (VAR_OVERRIDE)` check for the whole session
        // (e.g. SC_056's tail wrongly takes its abort branch, skips
        // endOverride, and leaves VM_OVERRIDE_ACTIVE stuck → verbs hidden).
        GLOBAL_5_LO = 0;
        GLOBAL_5_HI = 0;
        if (TEMP_RESULT_LO == 0) {
            vm_override_sync();
            vm_unfreeze_scripts();
        }
        __asm__("jsr _vm_inc_pc");
        // Phase 2: on outermost end (counter reached 0), dispatch
        // VAR_CUTSCENE_END_SCRIPT (Var[36] per ScummVM). Mirrors ScummVM
        // endCutscene's runScript call. Inert when Var[36]==0.
        if (TEMP_RESULT_LO == 0) {
            // SCUMM64 dispatches the begin/end scripts at the OUTERMOST level
            // only, so the end script must get the arg the begin script saw.
            // The converter stages each endCutscene's own (static) arg, which
            // is the wrong one when nested cutscenes end out of order: MI1
            // room 77, SC_075 cutscene(1) starts SC_138 cutscene(2) and ends
            // first, so SC_019 ran with 2, skipped restoreVerbs(1,128,2) and
            // the verb panel stayed saved (hidden) for the rest of the game.
            // Args are < 256 (the converter staged hi = 0).
            (*(volatile u8*)(0xCC20 + 2*20)) = (*(volatile u8*)VM_CUTSCENE_OUTER_ARG);
            TEMP_RESULT_LO = (*(volatile u8*)(0xCC20 + 2*36));
            if (TEMP_RESULT_LO != 0) {
                (*(volatile u8*)0xCF04) = TEMP_RESULT_LO;  // PARAM_A
                vm_start_global_nested_impl();
            }
        }
    }
    // ========== Phase 11: Override and object scripts ==========
    else if (CACHED_OP == OP_ENDOVERRIDE) {
        vm_clear_cutscene_ptr();
        vm_override_sync();
        // ScummVM parity (endOverride: VAR(VAR_OVERRIDE)=0 for v4+,
        // script.cpp:1850).  MI1 is v4.  Mirrors the endCutscene clear above.
        GLOBAL_5_LO = 0;
        GLOBAL_5_HI = 0;
        __asm__("jsr _vm_inc_pc");
    }
    else if (CACHED_OP == OP_STARTOBJ) {
        // STARTOBJ obj_lo obj_hi verb: start the object's verb script and run
        // it NESTED to its first yield, as ScummVM's runObjectScript does.
        // It used to be a one-deep mailbox
        // the main loop drained after the tick, so the caller always read the
        // callee's effects a pass late (Loom's hover icon never showed) and a
        // second startObject in the same tick had to busy-retry (room 48).
        (*(volatile u8*)VM_STARTOBJ_OBJ_LO) = FETCH_BYTE(1);
        (*(volatile u8*)VM_STARTOBJ_OBJ_HI) = FETCH_BYTE(2);
        (*(volatile u8*)VM_STARTOBJ_VERB) = FETCH_BYTE(3);
        (*(volatile u8*)VM_STARTOBJ_ARG_COUNT) = 0;
        // Advance FIRST: the nest push captures the caller's resume PC.
        __asm__("lda #4\njsr _vm_pc_advance");
        vm_startobj_sync();
    }
    else if (CACHED_OP == OP_STARTOBJ_V) {
        // STARTOBJ_V arg_count: pops verb, obj, then args from eval stack.
        // Bytecode: 0x6F arg_count.  Stack (top→bottom): verb, obj, arg[N-1]..arg[0].
        // Args go to $CFC0-$CFC5; svc_startobj copies them into the new
        // slot's locals.  Runs nested, as OP_STARTOBJ above.
        vm_eval_pop();  // verb
        (*(volatile u8*)VM_STARTOBJ_VERB) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        vm_eval_pop();  // obj
        (*(volatile u8*)VM_STARTOBJ_OBJ_LO) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)VM_STARTOBJ_OBJ_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI);
        // Read arg count and pop args (reverse stack order → write highest index first)
        (*(volatile u8*)VM_STARTOBJ_ARG_COUNT) = FETCH_BYTE(1);
        if ((*(volatile u8*)VM_STARTOBJ_ARG_COUNT) >= 2) {
            vm_eval_pop();  // arg[1]
            (*(volatile u8*)(VM_STARTOBJ_ARG_BASE + 2)) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
            (*(volatile u8*)(VM_STARTOBJ_ARG_BASE + 3)) = (*(volatile u8*)VM_GLOBAL_VAL_HI);
        }
        if ((*(volatile u8*)VM_STARTOBJ_ARG_COUNT) >= 1) {
            vm_eval_pop();  // arg[0]
            (*(volatile u8*)VM_STARTOBJ_ARG_BASE) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
            (*(volatile u8*)(VM_STARTOBJ_ARG_BASE + 1)) = (*(volatile u8*)VM_GLOBAL_VAL_HI);
        }
        __asm__("lda #2\njsr _vm_pc_advance");
        vm_startobj_sync();
    }
    else if (CACHED_OP == OP_DIALOGUE_BEGIN) {
        // DIALOGUE_BEGIN: Enter dialogue mode
        if ((*(volatile u8*)VM_DIALOGUE_CMD) != 0) {
            VM_YIELD_FLAG = YIELD_YIELD;
            return;
        }
        (*(volatile u8*)VM_DIALOGUE_CMD) = 1;
        // Save which slot owns this dialogue (for game loop cleanup detection)
        (*(volatile u8*)0x1DAC) = (*(volatile u8*)VM_ACTIVE_SLOT);
        // Also clear the verb mailbox (MI1 Global[193]) for scripts that poll it directly
        (*(volatile u8*)VM_VAR193_LO) = 0;
        (*(volatile u8*)VM_VAR193_HI) = 0;
        // Clear eval stack: handlers JMP back to dialogue loop without DROP,
        // leaking choice_ids. After 2 iterations, stack overflows 4 slots
        // and dispatch chain breaks (LDI/EQ silently fail at STACK_PTR>=4).
        STACK_PTR = 0;

        // Save dialogue source context for DLG_ADD message fetching.
        // If active slot is a global script, game loop needs to know
        // which ROM bank + msg table address to fetch dialogue option text from.
        (*(volatile u8*)0xCF54) = vm_get_slot_bank();  // slot_bank via helper

        (*(volatile u8*)0x1DA8) = (*(volatile u8*)0xCF54);  // DLG_SOURCE_BANK

        if ((*(volatile u8*)0xCF54) != 0) {
            // Check msg_off sentinel: 0xFFFF means streaming room script,
            // not a true global script. Use room message path instead.
            vm_get_slot_msg_off();
            if ((*(volatile u8*)VM_GLOBAL_VAL_LO) == 0xFF &&
                (*(volatile u8*)VM_GLOBAL_VAL_HI) == 0xFF) {
                // Streaming room script — set DLG_SOURCE to room's msg table.
                // get_room_message sets DLG_SOURCE_BANK=room_script_bank on return,
                // so subsequent fetch_dialogue_message calls see bank!=0 and take
                // the global script path. Providing the correct MSG_TBL here ensures
                // that path reads from the room's inline message table.
                (*(volatile u8*)0x1DA8) = (*(volatile u8*)ROOM_SCRIPT_BANK);
                (*(volatile u8*)0x1DA9) = (*(volatile u8*)0xCFDD);  // ROOM_MSG_TBL_LO
                (*(volatile u8*)0x1DAA) = (*(volatile u8*)0xCFDE);  // ROOM_MSG_TBL_HI
#if GAME_ROOM_MSG_WIDE
                if ((*(volatile u8*)0x1DAA) & 0x40) {    // table in the next bank (build_room)
                    (*(volatile u8*)0x1DAA) &= 0x3F;
                    ++(*(volatile u8*)0x1DA8);
                }
#endif
            } else {
                // Global script — compute DLG_SOURCE_MSG_TBL = rom_off + msg_off.
                // Done in asm to avoid gotcha #12 (volatile < volatile).
                // msg_off is still in $CF5B/$CF5C from vm_get_slot_msg_off above.
                __asm__(
                    "lda $CF5B\n"       // msg_off_lo
                    "sta $CF57\n"
                    "lda $CF5C\n"       // msg_off_hi
                    "sta $CF52\n"
                    "jsr _vm_get_slot_rom_off\n"
                    "lda $CF5B\n"       // rom_off_lo
                    "clc\n"
                    "adc $CF57\n"       // + msg_off_lo
                    "sta $1DA9\n"       // DLG_SOURCE_MSG_TBL_LO
                    "lda $CF5C\n"       // rom_off_hi
                    "adc $CF52\n"       // + msg_off_hi + carry
                    "sta $1DAA\n"       // DLG_SOURCE_MSG_TBL_HI
                );
            }
        }

        // Pin this menu's message source HERE, where DLG_SOURCE is still
        // authoritative for the owning slot.  Not after the tick in MAIN:
        // DIALOGUE_BEGIN does not yield, and any later slot's PRINT repoints
        // DLG_SOURCE (a menu of blank lines that still hides the verbs: MI1's
        // SC_092 menu opened while room 011's scripts ran).
        //
        // Capturing after the branches above covers all three cases (global,
        // streaming room, bank==0) with one copy.
        __asm__(
            "lda $1DA8\n"      // DLG_SOURCE_BANK     -> dlg_src_bank
            "sta $19A2\n"
            "lda $1DA9\n"      // DLG_SOURCE_MSG_TBL_LO -> dlg_src_tbl_lo
            "sta $19A3\n"
            "lda $1DAA\n"      // DLG_SOURCE_MSG_TBL_HI -> dlg_src_tbl_hi
            "sta $19A4\n"
        );

        __asm__("jsr _vm_inc_pc");
        // No yield needed: the immediately-following DIALOGUE_ADD checks
        // CMD != 0, sees CMD=1, and yields. The game loop then processes
        // CMD=1 (clears dlg_count) before DIALOGUE_ADD retries with CMD=2.
    }
    else if (CACHED_OP == OP_DIALOGUE_ADD || CACHED_OP == 0x6B) {
        // DIALOGUE_ADD (0xB1) / VERB_SETNAME (0x6B): Add a selectable choice
        // Format: opcode choice_id/verb_id msg_id (3 bytes)
        // VERB_SETNAME uses SCUMM verb_ids (120+) as choice_ids
        if ((*(volatile u8*)VM_DIALOGUE_CMD) != 0) {
            VM_YIELD_FLAG = YIELD_YIELD;
            return;
        }
#if GAME_INPUT_MENU
        // Choice 0: the converter's INPUT MENU marker, right after the
        // BEGIN (scumm2mi64/ls.py _room_input_menu, util.py
        // DLG_MSG_INPUT_MENU).  The menu's choices are verbs of the room's
        // input script (ScummVM checkExecVerbs), so no script owns it:
        // dlg_mode 2 and no owner slot; game/dlg_cmd.s keeps it up, the
        // room load ends it (game/roomload_rom.c), game/input_menu.s routes clicks.
        // The guard above has let MAIN consume the BEGIN first.
        if (FETCH_BYTE(1) == 0) {
            (*(volatile u8*)0x02DA) = 2;        // dialogue.h dlg_mode
            (*(volatile u8*)0x1DAC) = 0xFF;     // DLG_OWNER_SLOT: none
            __asm__("lda #3\njsr _vm_pc_advance");
            return;
        }
#endif
        (*(volatile u8*)VM_DIALOGUE_CHOICE_ID) = FETCH_BYTE(1);
        (*(volatile u8*)VM_DIALOGUE_MSG_ID) = FETCH_BYTE(2);
        // MSGID_HI_FETCH already holds this choice's high byte (set by an
        // OP_MSGHI prefix for SC_056's one >255 choice, else 0 from the prior
        // consume).  The game loop reads it into DLG_MSGID_HI_BITS, then clears
        // it.  Menu build never overlaps message render, so it cannot clash.
        (*(volatile u8*)VM_DIALOGUE_CMD) = 2;
        __asm__("lda #3\njsr _vm_pc_advance");
        VM_YIELD_FLAG = YIELD_YIELD;  // Yield so game loop processes the add
    }
    else if (CACHED_OP == OP_DIALOGUE_ADD_DYN) {
        // DIALOGUE_ADD_DYN (0xB4): dynamic-text choice.  Asm helper does
        // the CMD-guard, eval-pop, choice_id stash, CMD=5 mailbox, PC
        // advance, and yield-flag write in ~25 B — much smaller than the
        // equivalent compiled C.  See _vm_op_dialogue_add_dyn in vm_fetch.s.
        vm_op_dialogue_add_dyn();
    }
    else if (CACHED_OP == OP_PRINT_DYN_VAR) {
        // PRINT_DYN_VAR (0xB7): pop actor, render speech from STRING_LOAD_BUF.
        vm_op_print_dyn_var();
    }
    else if (CACHED_OP == OP_DIALOGUE_END) {
        // DIALOGUE_END: Exit dialogue mode
        if ((*(volatile u8*)VM_DIALOGUE_CMD) != 0) {
            VM_YIELD_FLAG = YIELD_YIELD;
            return;
        }
        (*(volatile u8*)VM_DIALOGUE_CMD) = 4;
        __asm__("jsr _vm_inc_pc");
    }
    // ========== Verb dispatch opcodes ==========
    else if (CACHED_OP == OP_CHAIN_LOCAL) {
        // CHAIN_LOCAL: Chain to room local script in same slot
        // Bytecode format: 0x4F offset_lo offset_hi
        // Overwrites current slot's PC, keeps locals and bank
        // Must read both bytes BEFORE writing — FETCH_BYTE uses VM_PC internally
        (*(volatile u8*)VM_GLOBAL_VAL_LO) = FETCH_BYTE(1);
        (*(volatile u8*)VM_GLOBAL_VAL_HI) = FETCH_BYTE(2);
        VM_PC_LO = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        VM_PC_HI = (*(volatile u8*)VM_GLOBAL_VAL_HI);
#if GAME_CHAIN_LOCAL_RENAMES
        // ScummVM chainScript puts the new script NUMBER in the slot.  Find it
        // by offset in the bundle's LS table ([40] count, [41..42] offset,
        // 3-byte entries id, off_lo, off_hi) so a stopScript/isScriptRunning
        // of the OLD number no longer hits this slot (Zak's plane: LS_209
        // chains to LS_201, which stopScript(209)s).
        {
            u8 n = *(volatile u8*)(0x0C20 + 40);
            u16 t = *(volatile u16*)(0x0C20 + 41);
            if (n && t) {
                volatile u8* e = (volatile u8*)(0x0C20 + t);
                for (; n; --n, e += 3) {
                    if (e[1] == (*(volatile u8*)VM_GLOBAL_VAL_LO) &&
                        e[2] == (*(volatile u8*)VM_GLOBAL_VAL_HI)) {
                        *(volatile u8*)(SCRIPT_ID_TABLE + ACTIVE_SLOT) = e[0];
                        break;
                    }
                }
            }
        }
#endif
        // Don't advance PC — new PC is the chain target
    }
    else if (CACHED_OP == OP_DO_SENTENCE) {
        // DO_SENTENCE: queue sentence handling. Always routes through
        // VAR_SENTENCE_SCRIPT (Global[33]) — check_pending_sentence starts
        // either a global sentence script (e.g. SC_002) or a room-local
        // override (e.g. LS_202 in room 57 which rewrites use→give before
        // chaining to SC_002). Sentence args come from SENTENCE_VERB /
        // SENTENCE_OBJ1 / SENTENCE_OBJ2 globals (Var[107]/108/109).
        //
        // The previous "bank != 0 → direct dispatch" re-entry guard is
        // gone: SC_002's startObject(var, var) now emits OP_STARTOBJ_V
        // which bypasses the sentence script directly, so there's no
        // re-entry risk.
        //
        // ScummVM o5_doSentence opens with the 0xFE STOP sentinel:
        //     if (verb == 0xFE) { _sentenceNum = 0;
        //                         stopScript(VAR(VAR_SENTENCE_SCRIPT));
        //                         clearClickedStatus(); return; }
        // It CANCELS the pending sentence and RETURNS — the calling script
        // carries on.  SCUMM64 queued it like any other verb and then stopped
        // the CALLER, so `doSentence(STOP)` did the opposite of its name.
        // The galley cereal's Open handler is the clean case: it does the
        // eat cutscene, then `doSentence(STOP)`, then the "Crunch" loop and
        // the toy prize.  The script died on that line — the flag it had
        // already set made the second try answer "I'm too sick to eat any
        // more" — and the bogus verb-254 sentence it queued fell through to
        // SC_003's canned default response.
#if GS_SENT_VERB_ADDR
        if ((*(volatile u8*)VM_SENTENCE_VERB_LO) == 0xFE) {
            (*(volatile u8*)VM_PENDING_SENTENCE) = 0;
            (*(volatile u8*)VM_SENTENCE_START_CMD) = 0;
            (*(volatile u8*)SENT_MBX_VERB) = 0;
#if GAME_SENTENCE_STACK
            (*(volatile u8*)SENT_STACK_N) = 0;     // _sentenceNum = 0
#endif
            // stopScript(VAR_SENTENCE_SCRIPT) — Global[33] at $CC62/$CC63.
            // Global[33] is a plain script number for both the global and the
            // room-local form, and verb_dispatch.s starts the room-local one
            // WITH that number as its slot id, so one unconditional
            // stopScript covers both.  (This used to be gated on bit 7 of the
            // hi byte, which marked a build-time bytecode offset — an
            // encoding that no longer exists.)
            (*(volatile u8*)0xCFE0) = (*(volatile u8*)0xCC62);
            vm_stop_script();
            __asm__("jsr _vm_inc_pc");   // 1-byte opcode; caller CONTINUES
        }
        else {
        // Snapshot the CURRENT sentence vars into the mailbox so the deferred
        // dispatch reads a clobber-proof copy (SC_023 rewrites Var[108] each
        // tick — see SENT_MBX_* in romcall.h).  This path re-dispatches the
        // live Var[107..109] the caller just built, so the snapshot is those.
        (*(volatile u8*)SENT_MBX_VERB)    = (*(volatile u8*)VM_SENTENCE_VERB_LO);
        (*(volatile u8*)SENT_MBX_OBJ1_LO) = (*(volatile u8*)VM_SENTENCE_OBJ1_LO);
        (*(volatile u8*)SENT_MBX_OBJ1_HI) = (*(volatile u8*)(VM_SENTENCE_OBJ1_LO+1));
        (*(volatile u8*)SENT_MBX_OBJ2_LO) = (*(volatile u8*)VM_SENTENCE_OBJ2_LO);
        (*(volatile u8*)SENT_MBX_OBJ2_HI) = (*(volatile u8*)(VM_SENTENCE_OBJ2_LO+1));
        (*(volatile u8*)VM_PENDING_SENTENCE) = 1;
#if GAME_DO_SENTENCE_CONTINUES
        // ScummVM o5_doSentence queues and RETURNS: the caller carries on.
        // MI2 room 60's LS_208 (the "I get the idea" climb) does
        // doSentence(9, Local[0], 0), waits for the hole to empty, then
        // loads room 61; stopped here, it never got past the first step.
        // game.json dialect "do_sentence_continues".
        __asm__("jsr _vm_inc_pc");
#else
        VM_YIELD_FLAG = YIELD_STOP;
#endif
        }
#else
        // No live sentence globals (game.json sentence_vars all null): the
        // converter never emits the bare form for this game.
        __asm__("jsr _vm_inc_pc");
#endif
    }
#if GAME_VERB_SAVE_RESTORE
    else if (CACHED_OP == OP_SAVE_VERBS) {
        // saveRestoreVerbs (ScummVM o5_saveRestoreVerbs): 0x49 sub a b c.
        // Every verb's SAVE ID (ScummVM VerbSlot::saveid) lives in the high
        // nibble of its hi-colour byte (VERB_TABLE_HICOLOR; text-verb games
        // only — image-verb games have no such array and never use the op).
        //   sub 1 save:    every verb a..b not yet saved gets id c and is
        //                  hidden (drawn and hit-tested as if Off);
        //   sub 2 restore: every verb a..b saved under c is un-saved;
        //   sub 3 delete:  every verb a..b saved under c is switched Off.
        // ScummVM keeps a saved verb in a SECOND slot so a New() of the same
        // id can coexist; SCUMM64 has one slot per verb id, so a New() while
        // saved replaces the saved state (VERB_OP_NEW clears the nibble).
        // Indy3's SC_021/022/023 hide and restore the interface around every
        // cutscene this way.  The strip repaints through VERB_DIRTY_SHOWN.
        // Compiled only for games that enable it (game.json
        // verb_slots.save_restore -> GAME_VERB_SAVE_RESTORE): Bank 17 is
        // too full for MI1 to carry an opcode its scripts never emit.
#ifdef VERB_TABLE_HICOLOR
        {
            u8 sub = FETCH_BYTE(1), id = FETCH_BYTE(2), last = FETCH_BYTE(3);
            u8 tag = (u8)(FETCH_BYTE(4) << 4);
            for (; id <= last && id != 0; id++) {
                u8 slot = vm_verb_slot_index(id);
                u8 h;
                if (slot == 0xFF) continue;
                h = *(volatile u8*)(VERB_TABLE_HICOLOR + slot);
                if (sub == 1) {
                    if ((h & 0xF0) == 0)
                        *(volatile u8*)(VERB_TABLE_HICOLOR + slot) = (u8)(h | tag);
                } else if ((h & 0xF0) == tag) {
                    *(volatile u8*)(VERB_TABLE_HICOLOR + slot) = (u8)(h & 0x0F);
                    if (sub == 3)
                        *(volatile u8*)(VERB_TABLE_FLAGS + slot) &= (u8)~VERB_FLAG_ON;
                }
                if (last == 0xFF) break;   // a..255: no wrap
            }
            VERB_DIRTY_RAISE(VERB_DIRTY_SHOWN);
        }
#endif
        __asm__("lda #5\njsr _vm_pc_advance");
    }
#endif
    else if (CACHED_OP == OP_DO_SENTENCE_ARGS) {
        // doSentence(verb, objA, objB) with explicit args — ScummVM-faithful.
        // Set the sentence vars (Var[107]/108/109) + the pending flag, then
        // CONTINUE (no YIELD_STOP). The main loop's check_pending_sentence
        // picks up the flag and starts SC_002 (VAR_SENTENCE_SCRIPT) in its
        // own slot, while the calling slot proceeds to the paired
        // waitForSentence. Bare OP_DO_SENTENCE can't do this: it re-dispatches
        // the *current* sentence vars and stops the caller, which loses the
        // operands and kills the `doSentence(...); waitForSentence; ...` idiom
        // (room-48 cable crossing LS_207 walks ego onto the cable mount).
        // Bytecode: 0x55 verb objA_lo objA_hi objB_lo objB_hi (6 bytes).
#if GAME_SENTENCE_STACK
        // A sentence already queued goes under this one (ScummVM _sentence[]),
        // and the game's own sentence globals are left alone, as there.
        vm_sent_push();
#elif GS_SENT_VERB_ADDR
        // Mirror the args into the game's own live sentence globals
        // (game.json sentence_vars; MI1 Var[107..109]) — a game without
        // them (Loom) gets only the mailbox snapshot below.
        (*(volatile u8*)VM_SENTENCE_VERB_LO)       = FETCH_BYTE(1);   // verb lo
        (*(volatile u8*)(VM_SENTENCE_VERB_LO + 1)) = 0;               // verb hi
        (*(volatile u8*)VM_SENTENCE_OBJ1_LO)       = FETCH_BYTE(2);   // objA lo
        (*(volatile u8*)(VM_SENTENCE_OBJ1_LO + 1)) = FETCH_BYTE(3);   // objA hi
        (*(volatile u8*)VM_SENTENCE_OBJ2_LO)       = FETCH_BYTE(4);   // objB lo
        (*(volatile u8*)(VM_SENTENCE_OBJ2_LO + 1)) = FETCH_BYTE(5);   // objB hi
#endif
        // Snapshot the explicit operands into the mailbox — the clobber-proof
        // copy the deferred dispatch reads (SC_023 zeroes Var[108] in the
        // ~8-frame window before SC_002 starts; see SENT_MBX_* in romcall.h).
        // Faithful to ScummVM's
        // o5_doSentence, which queues (verb,objA,objB) into _sentence[] at call
        // time and sets VAR_ACTIVE_* from the queue only when the sentence runs.
#if GAME_SENTENCE_STACK
        if (FETCH_BYTE(1) == 0xFF) {       // verb, objA, objB on the eval stack
            vm_eval_pop();
            (*(volatile u8*)SENT_MBX_OBJ2_LO) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
            (*(volatile u8*)SENT_MBX_OBJ2_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI);
            vm_eval_pop();
            (*(volatile u8*)SENT_MBX_OBJ1_LO) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
            (*(volatile u8*)SENT_MBX_OBJ1_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI);
            vm_eval_pop();
            (*(volatile u8*)SENT_MBX_VERB)    = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        } else {
#endif
        (*(volatile u8*)SENT_MBX_VERB)    = FETCH_BYTE(1);
        (*(volatile u8*)SENT_MBX_OBJ1_LO) = FETCH_BYTE(2);
        (*(volatile u8*)SENT_MBX_OBJ1_HI) = FETCH_BYTE(3);
        (*(volatile u8*)SENT_MBX_OBJ2_LO) = FETCH_BYTE(4);
        (*(volatile u8*)SENT_MBX_OBJ2_HI) = FETCH_BYTE(5);
#if GAME_SENTENCE_STACK
        }
#endif
        (*(volatile u8*)VM_PENDING_SENTENCE) = 1;
        __asm__("lda #6\njsr _vm_pc_advance");
        // No YIELD: fall through to the next opcode (the waitForSentence),
        // mirroring ScummVM's doSentence() which queues and returns.
    }
    else if (CACHED_OP == OP_GET_VERB_ENTRY) {
        // GET_VERB_ENTRY: Check if object has verb handler in bundle
        // Wait-for-result: pops [obj, verb], writes comm, sets WAITING.
        // C game loop scans bundle object script table, writes result.
        // Phase 1 pushes result (0=not found, 1=found) when ready.
        vm_handle_getverbentry();
    }
    // OP_GETACTROOM / OP_GETACTWALKBOX / OP_GETACTMOVING(_V) are handled by
    // the merged getActor* branch above (vm/vm_getactor.s).
    else if (CACHED_OP == OP_CHAIN_GLOBAL) {
        // CHAIN_GLOBAL script_num: SCUMM chainScript (stop this slot, run
        // the global now with our locals).  vm/vm_slot_helpers.s.
        vm_op_chain_global();
    }
    else if ((CACHED_OP & 0x1F) == OP_FACEACTOR_BASE) {
        // faceActor (base 0x09): actor(B,bit7), object(W,bit6).
        // (0x29 shares the low 5 bits; it was OP_NEG, retired.)
        // ScummVM Actor::faceToObject — face EAST when the target sits to the
        // actor's right, WEST otherwise (no other direction is possible).  The
        // compare needs BOTH positions, and turning an object id into a
        // position is the RAM side's job (resolve_getdist_pos handles actors
        // and objects alike), so post the pair to the mailbox and let
        // game/face_actor.s finish it.
        (*(volatile u8*)VM_OPCODE) = CACHED_OP;
        (*(volatile u8*)VM_FETCH_OFFSET) = 1;
        vm_fetch_byte_param(0x80);  // actor (byte, bit 7)
        (*(volatile u8*)VM_FACEOBJ_ACTOR) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        vm_fetch_word_param(0x40);  // object (word, bit 6)
        (*(volatile u8*)VM_FACEOBJ_OBJ_LO) = (*(volatile u8*)VM_GLOBAL_VAL_LO);
        (*(volatile u8*)VM_FACEOBJ_OBJ_HI) = (*(volatile u8*)VM_GLOBAL_VAL_HI);
        // Bank 17 is full to the byte, and the usual
        //   VM_PARAM_MASK = VM_FETCH_OFFSET; lda $CF5F
        // dance costs 6 bytes to stage a value vm_pc_advance only wants in A.
        // VM_PARAM_MASK is fetch-internal scratch that nothing reads after the
        // last param, so load the offset ($CF5D) straight into A instead.
        __asm__("lda $CF5D\njsr _vm_pc_advance");
    }
    // Indexed opcodes at end of chain to avoid pushing earlier handlers
    // past cc65's branch range limit.
    // NOTE: LDG_INDEXED moved from 0x63 to 0x6D to resolve collision with
    // OP_CALL_BG (also 0x63, handled earlier in this chain). The earlier
    // OP_CALL || OP_CALL_BG arm matched first, making this branch dead code
    // and silently misinterpreting LDG_INDEXED bytes as freeze-proof CALL.
    else if (CACHED_OP == 0x6D) {
        vm_op_ldg_indexed();
    }
    else if (CACHED_OP == 0x65) {
        vm_op_lda_indexed();
    }
    else if (CACHED_OP == OP_WALKDIST) {
        // walkActorToActor's dist (ScummVM script_v5.cpp:3362), staged for
        // the WALKOBJ that follows.  The side (+/-) needs the walker's live x,
        // so MAIN's walk-to-object drain applies it (game/face_actor.s).
        // Rare opcode: kept at the end of the chain.
        // While a WALKOBJ is still queued, wait (no PC advance): this dist
        // would otherwise be applied to THAT walk, and if the WALKOBJ that
        // follows had to retry (mailbox busy, above) it would run without
        // its dist.  Neither opcode yields on success, so once the mailbox
        // is empty the pair executes in one dispatch.
        if (vm_pending_walkobj != 0) {
            VM_YIELD_FLAG = YIELD_YIELD;
            return;
        }
        (*(volatile u8*)VM_WALKOBJ_DIST) = FETCH_BYTE(1);
        __asm__("lda #2\njsr _vm_pc_advance");
    }
    else if (CACHED_OP == OP_LDL_INDEXED || CACHED_OP == OP_STL_INDEXED ||
             CACHED_OP == OP_LDTAB) {
        // SCUMM local arrays `Local[base + Var[i]]` (Loom, plan M2.9b).  The
        // whole body — operand fetch, eval pop/push, slot-local vs converter
        // storage resolution, PC advance — runs in Bank 18 ROMH
        // (vm/conv_local_indexed.s); Bank 17 pays only this arm.  $5F =
        // CONV_FUNC_VM_LOCAL_IDX (gfx/bmptext_dispatch.s).  Rare: end of chain.
        // OP_LDTAB carries its table inline (up to 30 bytes), past the ~13
        // bytes a streaming slot's 32-byte window guarantees, so re-anchor the
        // window at PC first — the ACTOROPS Name precedent above.
        if (CACHED_OP == OP_LDTAB && (*(volatile u8*)0x026F) != 0)  // GSCRIPT_ACTIVE
            gscript_fill_buffer(*(volatile u8*)0xCF4D);              // ACTIVE_SLOT
        __asm__("lda #$5F\nsta $CF07\njsr $1D00");
    }
    else if (CACHED_OP == OP_LOCALS) {
        // First opcode of a script whose top local is >= 7: claim a Local[7+]
        // frame, or wait here while the pool is full (docs/archive/plan_vm_high_locals.md).
        // Once per script start: end of chain.
        __asm__("jsr _vm_op_locals");
    }
    else {
        // Unknown opcode - stop the slot
        VM_YIELD_FLAG = YIELD_STOP;
    }

    // ========== Global script message source setup ==========
    // After any PRINT/PRINTEGO handler sets VM_PENDING_MSG, check if the active
    // slot is a global script. If so, set up DLG_SOURCE so the RAM-side
    // fetch_dialogue_message() can retrieve the message text.
    //
    // For global scripts: save msg_id at $1DAB, set up DLG_SOURCE_BANK/MSG_TBL,
    // then set VM_PENDING_MSG = 0xFE to prevent later slots from re-entering.
    // For room scripts: leave VM_PENDING_MSG as raw msg_id (MAIN calls
    // get_room_message, game/room_msg.s).
    //
    // Skip if msg is already 0xFF (no message) or 0xFE (already handled).
    //
    // OWN-SLOT GATE: this block runs after EVERY opcode of EVERY slot, but only
    // the slot that PRINTed the message may route it.  A cross-room examine
    // (SC_002 -> item's LookAt handler, running with XROOM_SRC!=0) leaves its
    // pending RAW across slot boundaries via the streaming branch below; without
    // this gate a later slot — SC_023, the cursor script — would hit this block
    // with the meat's raw pending still set, misclassify it as its own global
    // message (bogus DLG_SOURCE), stamp 0xFE, and MAIN would never fetch the
    // real cross-room text -> blank line.  VM_PENDING_MSG_OWNER records the slot
    // that set the raw pending (at PRINT/PRINTEGO time); gating on it mirrors
    // ScummVM's per-sentence ownership.
    if ((*(volatile u8*)VM_PENDING_MSG) != 0xFF) {
        if ((*(volatile u8*)VM_PENDING_MSG) != 0xFE &&
            (*(volatile u8*)VM_ACTIVE_SLOT) == (*(volatile u8*)VM_PENDING_MSG_OWNER)) {
            (*(volatile u8*)0xCF54) = vm_get_slot_bank();
            // XROOM_SRC (cross-room dispatch msg source) is honored ONLY for
            // the streaming current-room branch below.  A genuine global script
            // routes by its own slot bank / rom_off+msg_off and must ignore
            // XROOM_SRC — otherwise the cross-room verb dispatch that *launched*
            // the script (Talk-to -> bar-pirate conversation SC_088/89/90)
            // leaves XROOM_SRC non-zero ($05/$8b) and suppresses the script's
            // own opening line.  Confirmed live: with XROOM_SRC!=0 the gate
            // skipped and the opening PRINT stayed raw -> blank; forcing it to 0
            // produced the $FE handoff.
            if ((*(volatile u8*)0xCF54) != 0) {
                // Check msg_off sentinel: 0xFFFF means streaming room script
                vm_get_slot_msg_off();
                if ((*(volatile u8*)VM_GLOBAL_VAL_LO) == 0xFF &&
                    (*(volatile u8*)VM_GLOBAL_VAL_HI) == 0xFF) {
                    // Streaming room script.  Honor XROOM_SRC here: a live
                    // cross-room dispatch (XROOM_SRC != 0) means
                    // get_room_message must fetch from the dispatched object's
                    // room, so leave VM_PENDING_MSG raw.  Only when XROOM_SRC
                    // == 0 do we point DLG_SOURCE at the current room's table.
#if GAME_XROOM_BY_SLOT_BANK
                    // ...but a script running from this room's own bank is not
                    // that dispatch.  MI2's SC_9 runs each carried item's icon
                    // handler from its home room on every refresh; they print
                    // nothing, so the latch stayed armed and room 20's "and
                    // it's mine, all mine!" came out as room 14's message 8.
                    if ((*(volatile u8*)0xCF54) == (*(volatile u8*)ROOM_SCRIPT_BANK))
                        (*(volatile u8*)XROOM_SRC) = 0;
#endif
                    if ((*(volatile u8*)XROOM_SRC) == 0) {
                        (*(volatile u8*)0x1DAB) = (*(volatile u8*)VM_PENDING_MSG);
                        (*(volatile u8*)0x1DA8) = (*(volatile u8*)ROOM_SCRIPT_BANK);
                        (*(volatile u8*)0x1DA9) = (*(volatile u8*)0xCFDD);  // ROOM_MSG_TBL_LO
                        (*(volatile u8*)0x1DAA) = (*(volatile u8*)0xCFDE);  // ROOM_MSG_TBL_HI
#if GAME_ROOM_MSG_WIDE
                        if ((*(volatile u8*)0x1DAA) & 0x40) {    // table in the next bank (build_room)
                            (*(volatile u8*)0x1DAA) &= 0x3F;
                            ++(*(volatile u8*)0x1DA8);
                        }
#endif
                        (*(volatile u8*)VM_PENDING_MSG) = 0xFE;
                    }
                } else {
                    // Global script — save msg_id, set up source, mark as handled
                    (*(volatile u8*)0x1DAB) = (*(volatile u8*)VM_PENDING_MSG);  // save msg_id
                    // MSGID_HI_FETCH already holds this message's high byte: it
                    // was set by an OP_MSGHI prefix (SC_056 >255 refs) or left 0
                    // by the previous fetch.  conv_fetch_global_impl reads it.
                    (*(volatile u8*)0x1DA8) = (*(volatile u8*)0xCF54);  // DLG_SOURCE_BANK

                    // Compute DLG_SOURCE_MSG_TBL = rom_off + msg_off entirely
                    // in assembly.  C codegen hits gotcha #12 (volatile < volatile
                    // triggers broken tosltax) and risks scratch clobbering between
                    // the two helper calls.
                    // msg_off is still in $CF5B/$CF5C from vm_get_slot_msg_off above.
                    __asm__(
                        "lda $CF5B\n"       // msg_off_lo
                        "sta $CF57\n"
                        "lda $CF5C\n"       // msg_off_hi
                        "sta $CF52\n"
                        "jsr _vm_get_slot_rom_off\n"  // rom_off → $CF5B/$CF5C
                        "lda $CF5B\n"       // rom_off_lo
                        "clc\n"
                        "adc $CF57\n"       // + msg_off_lo
                        "sta $1DA9\n"       // DLG_SOURCE_MSG_TBL_LO
                        "lda $CF5C\n"       // rom_off_hi
                        "adc $CF52\n"       // + msg_off_hi + carry
                        "sta $1DAA\n"       // DLG_SOURCE_MSG_TBL_HI
                    );

                    // Mark as handled so later slots don't overwrite DLG_SOURCE
                    (*(volatile u8*)VM_PENDING_MSG) = 0xFE;
                }
            }
        }
    }
}

// VM_FUNC_TICK (2): Scheduler tick - run all active slots
// NOTE: Fully unrolled due to cc65 ROM constraints (no loops, no variable indexing)
void vm_tick_impl(void)
{
    // ========== Phase 1: Assembly scheduler handles all 8 slots ==========
    // Sanity recovery, delay decrements, wait condition checks, result pushing
    vm_tick_phase1();

    // Handle cutscene skip (SPACE key during cutscene with override).
    //
    // Gate on VM_OVERRIDE_ACTIVE — skip is only meaningful when an override
    // address has been registered by OP_BEGINOVERRIDE.  Mirrors ScummVM's
    // abortCutscene which only acts when vm.cutScenePtr[stack] != 0.
    //
    // vm_abort_cutscene_apply finds the override-owning slot through
    // VM_CUTSCENE_OWNER LO/HI (any slot), clears its OWNER bit, decrements VM_CUTSCENE_ACTIVE, unfreezes when the
    // counter hits 0, and writes Var[5] = 1 (VAR_OVERRIDE) for the
    // resumed script to branch on.
    if ((*(volatile u8*)VM_OVERRIDE_ACTIVE) != 0 &&
        (*(volatile u8*)VM_SKIP_REQUESTED) != 0) {
        vm_abort_cutscene_apply();
        vm_override_sync();
        (*(volatile u8*)VM_SKIP_REQUESTED) = 0;
    }

    // ========== Phase 2: Run active slots ==========
    //
    // Global script support: slots with bank != 0 run from ROM via fetch-ahead
    // buffer (origin at $026D-$026E, active flag at $026F).  Per-slot dispatch
    // is implemented in vm_slot_helpers.s as vm_run_one_slot/vm_run_all_slots,
    // looping over the slot_base lookup table.
    vm_run_all_slots();
}


// Direct access to param_x bytes (at $CF00-$CF01)
#define PARAM_X_LO  (*(volatile u8*)0xCF00)
#define PARAM_X_HI  (*(volatile u8*)0xCF01)
// Direct access to param_a (at $CF04)
#define PARAM_A     (*(volatile u8*)0xCF04)

// VM_FUNC_START (3): Start script in slot
// param_x = script start PC offset
// Uses vm_find_and_init_slot assembly helper for compact slot search.
// If ROOM_SCRIPT_BANK ($CFE3) != 0, sets up streaming ROM parameters.
void vm_start_impl(void)
{
    (*(volatile u8*)0xCF54) = PARAM_X_LO;
    (*(volatile u8*)0xCF55) = PARAM_X_HI;
    (*(volatile u8*)0xCFE0) = (*(volatile u8*)ROOM_SCRIPT_BANK);
    if ((*(volatile u8*)ROOM_SCRIPT_BANK) != 0) {
        (*(volatile u8*)0x0335) = (*(volatile u8*)ROOM_SCRIPT_ROM_OFF_LO);
        (*(volatile u8*)0x0336) = (*(volatile u8*)ROOM_SCRIPT_ROM_OFF_HI);
        (*(volatile u8*)0x0337) = 0xFF;  // msg_off sentinel (room msgs via Bank 25)
        (*(volatile u8*)0x0338) = 0xFF;
    }
    // INIT_SCRIPT_ID comes from PARAM_A, which rom_vm_start_script fills from
    // its first argument.  Every caller passes 0 (entry script, exit script,
    // object verb dispatch) — those are id-less by design, matching SCUMM's
    // WIO_ROOM/object scripts.  The exception is the room-local SENTENCE
    // script (verb_dispatch.s @ls_found), which passes its real SCUMM number
    // so stopScript(VAR_SENTENCE_SCRIPT) and waitForSentence's is-running
    // poll can match it.  It used to be hardcoded 0 here, which is why every
    // room-local sentence dispatch leaked an unkillable slot.
    (*(volatile u8*)0x0339) = PARAM_A;
    (*(volatile u8*)0x0333) = 0;  // INIT_FREEZE_PROOF = 0 (room script, never a global)
    if (vm_find_and_init_slot()) {
        // All slots busy — force slot 7 free, retry
        SLOT7_STATE = 0;
        vm_find_and_init_slot();
    }
}

// VM_FUNC_START_GLOBAL_NESTED (6) / VM_FUNC_START_LOCAL_NESTED (8): hand-coded
// in vm/vm_slot_helpers.s with the script-start opcodes they share staging
// with (_vm_start_global_nested_impl, _vm_start_local_nested_impl).

// VM_FUNC_CROSS_ROOM_VERB (7): Cross-room verb dispatch
// Input: $CF68/$CF69=obj_id, $CF6D=verb, $3F81=bank, $3F82=flags
// Output: $CF08=1 if found (script started), 0 if not
void vm_cross_room_verb_impl(void)
{
    u8 bank = (*(volatile u8*)0x3F81);
    // Bundle base hi byte by bundle-location flag, as the normal room loader
    // (game/roomload_rom.c): ROMH_BUNDLE(0x04)→$A000, ROML_BUNDLE/16KB(0x40)
    // →$8000, otherwise small-ROML→$9D00.
    u8 rflags = (*(volatile u8*)0x3F82);
    u8 src_hi = (rflags & 0x04) ? 0xA0 : ((rflags & 0x40) ? 0x80 : 0x9D);
    u8 obj_lo = (*(volatile u8*)0xCF68);
    u8 obj_hi = (*(volatile u8*)0xCF69);
    u8 verb = (*(volatile u8*)0xCF6D);
    u8 osc, j;
    u16 oso, eoff;

    // Store bank and src_hi to fixed RAM (avoid ZP $F7-$F9 cc65 collision)
    (*(volatile u8*)0x3F83) = bank;
    (*(volatile u8*)0x3F84) = src_hi;

    // This scan reads another room's bundle through the running script's window,
    // so the window is foreign on EVERY exit, not just the started-a-script one.
    // A not-found return left it marked valid and the caller ran those bytes as
    // its own code: MI2's SC_22 hovering the bucket away from its home room took
    // a stray JZ out of its loop, hit a STOP, and hover died for good.
    (*(volatile u8*)0x026E) = 0xFF;  // GSCRIPT_BUF_ORIGIN_HI

    // Read bundle header (32 bytes → GSCRIPT_BUF)
    __asm__("lda #0\n sta $F7\n lda $3F84\n sta $F8\n lda $3F83\n sta $F9\n jsr $031C");

    osc = (*(volatile u8*)(GSCRIPT_BUF + 30));
    if (osc == 0) { (*(volatile u8*)0xCF08) = 0; return; }

    oso = (*(volatile u8*)(GSCRIPT_BUF + 31));
    // Read header byte 32 (obj_scripts_offset hi — past 32-byte buffer)
    __asm__("lda #$20\n sta $F7\n lda $3F84\n sta $F8\n lda $3F83\n sta $F9\n jsr $031C");
    oso = oso | ((u16)(*(volatile u8*)GSCRIPT_BUF) << 8);

    // Scan obj_scripts table entries
    eoff = oso;
    for (j = 0; j < osc; j++) {
        // Set refill address: src_hi + (eoff >> 8), eoff & 0xFF
        (*(volatile u8*)0x3F85) = eoff & 0xFF;
        (*(volatile u8*)0x3F86) = (eoff >> 8) + src_hi;
        __asm__("lda $3F85\n sta $F7\n lda $3F86\n sta $F8\n lda $3F83\n sta $F9\n jsr $031C");

        if ((*(volatile u8*)(GSCRIPT_BUF + 0)) == obj_lo &&
            (*(volatile u8*)(GSCRIPT_BUF + 1)) == obj_hi &&
            (*(volatile u8*)(GSCRIPT_BUF + 2)) == verb) {
            u8 elo = (*(volatile u8*)(GSCRIPT_BUF + 3));
            u8 ehi = (*(volatile u8*)(GSCRIPT_BUF + 4));

            // Scan-only mode ($3F40 == 0x5A): caller wants existence check
            // only (used by cross-room getVerbEntryPoint). Return found=1
            // without starting a slot.
            if ((*(volatile u8*)0x1868) == 0x5A) {  /* vm_queries.s scan-only flag */
                (*(volatile u8*)0xCF08) = 1;
                return;
            }

            // Re-read header for scripts_offset (bytes 26-27)
            __asm__("lda #0\n sta $F7\n lda $3F84\n sta $F8\n lda $3F83\n sta $F9\n jsr $031C");

            // Set up streaming context
            (*(volatile u8*)0xCF54) = elo;
            (*(volatile u8*)0xCF55) = ehi;
            (*(volatile u8*)0xCFE0) = bank;
            (*(volatile u8*)0x0335) = (*(volatile u8*)(GSCRIPT_BUF + 26));  // header[26]
            {
                u8 sh = (*(volatile u8*)(GSCRIPT_BUF + 27));  // header[27]
                if (src_hi == 0xA0) sh = sh + 0x20;
                (*(volatile u8*)0x0336) = sh;
            }
            (*(volatile u8*)0x0337) = 0xFF;
            (*(volatile u8*)0x0338) = 0xFF;
            (*(volatile u8*)0x0339) = 0;
            (*(volatile u8*)0x0333) = 0;  // INIT_FREEZE_PROOF = 0 (dialogue script is room-local)
            (*(volatile u8*)0x1DA8) = bank;  // DLG_SOURCE bank

            // Invalidate micro-buffer origin (refill trashed it)
            (*(volatile u8*)0x026E) = 0xFF;

            if (vm_find_and_init_slot()) {
                SLOT7_STATE = 0;
                vm_find_and_init_slot();
            }
            (*(volatile u8*)0xCF08) = 1;
            return;
        }
        eoff = eoff + 5;
    }
    (*(volatile u8*)0xCF08) = 0;
}
