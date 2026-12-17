// SCUMM64 Dialogue System - Script-driven implementation
// All dialogue logic now driven by VM opcodes (OP_DIALOGUE_BEGIN/ADD/WAIT/END)
// Game-side state for UI rendering and joystick navigation
//
// CRITICAL: All dialogue state variables are at fixed low-RAM addresses
// ($02DA-$02EB, $0C18-$0C1E) to avoid the DATA/BSS segment banking hazard.
// See dialogue.h for address definitions.

#include "dialogue.h"

void dialogue_init(void)
{
    u8 i;
    dlg_mode = 0;
    dlg_count = 0;
    dlg_selected = 0;
    dlg_scroll = 0;
    dlg_has_more = 0;
    dlg_dirty = 0;
    dlg_keep_scroll = 0;
    // Init dialogue source to room messages (0 = not global script)
    *(volatile unsigned char*)0x1DA8 = 0;  // DLG_SOURCE_BANK
    *(volatile unsigned char*)0x1DAC = 0xFF;  // DLG_OWNER_SLOT (no owner)
    for (i = 0; i < 6; i++) dlg_row_to_option[i] = 0xFF;
    for (i = 0; i < MAX_DIALOGUE_CHOICES; i++) {
        dlg_choice_ids[i] = 0;
        dlg_msg_ids[i] = 0;
    }
}
