// SCUMM64 save/load core — public API (see saveload.s)
#ifndef SAVELOAD_H
#define SAVELOAD_H

#include "mi64_types.h"

// Result / error codes (save_result, and return values of the API).
// Keep in sync with the ERR_* equates in saveload.s.
#define SAVE_OK         0
#define SAVE_ERR_NODEV  1   // device 8 not present on the bus
#define SAVE_ERR_EMPTY  2   // no file in the slot (read timeout on header)
#define SAVE_ERR_FORMAT 3   // bad magic or format version
#define SAVE_ERR_SHORT  4   // file truncated (timeout mid-payload)
#define SAVE_ERR_CRC    5   // checksum mismatch
#define SAVE_ERR_WRITE  6   // write error (ST after streaming)
#define SAVE_ERR_BUSY   7   // refused: cutscene active (not quiescent)
#define SAVE_ERR_OTHER_CART 8 // full load of a save another cart wrote (GAME_CART_ID)
#define SAVE_NEW_GAME   9   // boot menu ($11): the player chose "New game"
#define SAVE_IDLE       0xFF

// Request mailbox: UI (or the VICE monitor, for tests) sets this;
// save_poll() in the main loop consumes it and leaves the outcome in
// save_result.  Encoding: $80|slot = save, $40|slot = load, $60|slot =
// state-only load (poke state but skip the room re-entry — the
// requester drives the next room change; cart-handoff entry point),
// $C0|slot = probe (header-only validity check; the seam save uses it
// to verify the write — a driveless save can false-OK otherwise).
// $20|slot = delete the slot's file (only when game.json sets
// limits.save_delete; otherwise answered ERR_FORMAT).
// $10 / $11 = open the menu in boot mode (load row only; $11 adds "New
// game"), only when game.json sets limits.boot_menu; pause_menu.c answers in
// the res var when the menu closes (SAVE_OK or SAVE_NEW_GAME).
// Scripts use the same encodings through the Var[] mailbox pair from
// game.json limits.saveload_req_var/res_var (see saveload.s header).
extern u8 save_request;
extern u8 save_result;

// Set to 1 by the loader after it pokes state (any load — full, state-only,
// or the cart-2 boot handshake); the main loop consumes it and rebuilds the
// inventory[] cache from the freshly-loaded obj_state (see inv_rebuild()).
extern u8 inv_reload_pending;
extern u8 names_keep;          // a full load's room change keeps renames (game.c)

void save_poll(void);

// Direct API (the mailbox path calls these; the F5 menu UI calls them
// synchronously too).  save_probe leaves the slot's room id in
// save_probe_room when it returns SAVE_OK.
u8 __fastcall__ save_write(u8 slot);
u8 __fastcall__ save_read(u8 slot);
u8 __fastcall__ save_probe(u8 slot);
extern u8 save_probe_room;

#endif
