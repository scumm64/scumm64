// SCUMM64 ROM Call Wrappers — C remainder
//
// The wrappers are in romcall_asm.s (6502, clear of cc65 regbank clobbers);
// this file keeps only fetch_dialogue_message.

#include "romcall.h"

// game.c
extern u8 mask_bank_param;

// romcall_asm.s
extern void name_copy(u16 rom_offset, u8* dest, u8 count);

// ============================================================================
// Object Name Bank — ROM data lookup via RAM helper
// ============================================================================

// Name bank format (at $8000 when banked in):
//   $8000: Magic "NM64" (4 bytes)
//   $8004: Version (1 byte)
//   $8005: Room count (1 byte)
//   $8006: Room table offset (2 bytes; hi byte stored with $80 ORed in)
//   $8008: Room index (6 bytes per room)
//          - room_id (1), obj_count (1), data_offset (2), reserved (2)
//   Variable: Per-room data
//          - Object index: [obj_id (2), string_offset (2)] x count
//          - String pool: null-terminated strings

#define NAME_DATA_BUF     0x0340
#define NAME_OBJ_BUF      0x03C0

// rom/get_object_name.s: pure name-bank reader.
extern const char* rom_get_object_name(u16 obj_id, u8 room_id);

// ============================================================================
// Fetch dialogue message — dispatches to room messages or global script ROM
// ============================================================================

// Forward declaration
const char* rom_get_room_message(u8 room_id, u8 msg_id);

// game/room_msg.s: inline bundle messages and streaming ROM
extern const char* get_room_message(u8 msg_id);

// fetch_dialogue_message — thin MAIN dispatcher; the global-script reader
// runs in Bank 18 (game/conv_fetch_global.s).
//
//   DLG_SOURCE_BANK == 0 → room messages (inline bundle or streaming ROM),
//     handled by get_room_message (stays in MAIN; reads vary per room).
//   DLG_SOURCE_BANK != 0 → global-script inline message, batch-copied from ROM
//     into MSG_BUFFER by the Bank-18 impl via rom_conv_fetch_global, which
//     re-stamps the refill trampoline and returns the fixed MSG_BUFFER pointer.
const char* fetch_dialogue_message(u8 msg_id)
{
    if (*(volatile u8*)DLG_SOURCE_BANK == 0) {
        return get_room_message(msg_id);
    }
    rom_conv_fetch_global(msg_id);
    // Consume the msg-id high byte (SC_056 oversized-script support): clear it
    // so the next message — a normal <256 one with no OP_MSGHI prefix — reads
    // hi=0.  Speech sets it via OP_MSGHI; dialogue render sets it per choice.
    *(volatile u8*)MSGID_HI_FETCH = 0;
    return (const char*)MSG_BUFFER;
}

// rom_get_room_message — implemented in romcall_asm.s
