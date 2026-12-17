;; -------------------------------------------------------------------------
;; SID driver state — FIXED addresses in EasyFlash cartridge RAM ($DF00 page)
;; (census in rom/romcall.h.)
;;
;; Fixed equates (not linker-placed) because three separately-linked images
;; touch this state: the bank-3 driver (snd_rom.s), the MAIN-image IRQ stub
;; + fetch helper (snd_irq.s), and — at M2 — the Bank-17 VM opcode handlers
;; (mailbox writes, isSoundRunning reads).  EF RAM is always visible while
;; I/O is mapped, unaffected by $DE00/$DE02 (incl. kill) and untouched by
;; every RAM sweep — so all images can address it identically.
;;
;; $DF00/$DF01 are the EF bank/mode shadows (rom/efshadow.inc) — NOT ours.
;; -------------------------------------------------------------------------

;; ---- zero page (driver-owned, $1C-$1F; see romcall.h ZP notes) ----------
snd_zp_ptr        = $1C     ; 2 B: stream read pointer (IRQ-context only)
snd_zp_tmp        = $1E
snd_zp_val        = $1F

;; ---- engine-facing status (read by isSoundRunning at M2) ----------------
snd_music_id_lo   = $DF02   ; current music sound id (0 = none)
snd_music_id_hi   = $DF03
snd_music_run     = $DF04   ; nonzero = music playing
snd_music_pause   = $DF05   ; nonzero = stream advance suspended (§6.5)
snd_sfx_id_lo     = $DF06   ; current SFX sound id (0 = none, M3)
snd_sfx_id_hi     = $DF07
snd_sfx_run       = $DF08
snd_divert_base   = $DF09   ; SFX-stolen voice reg base 0/7/14; $FF = none

;; ---- music (Format B, src/snd/fmtb_core.s) --------------------------------
;; Music is Format B since 2026-10-13; the Format A music cursor that lived
;; at $DF0C-$DF12 is gone (SFX minis are still Format A records).
snd_music_loop    = $DF0A   ; track header flags bit0
snd_loop_guard    = $DF0B   ; SFX: one loop seek per frame
fmtb_bank         = $DF0C   ; bank holding the playing track
fmtb_base         = $DF0D   ; 2 B: track address (header at +0)
FMTB_READ_VEC     = $DF0F   ; 2 B: MAIN-image fmtb_read_ram (poked by
                            ; snd_irq_install; driver: `jmp (FMTB_READ_VEC)`)
;; $DF11: VM_CUTSCENE_OWNER_HI (vm_slot_helpers.s); $DF12: FREEZE_TEMP_HI (game_change_room.s)
snd_timer_acc     = $DF13   ; 3 B: VAR_MUSIC_TIMER accumulator (frac,lo,hi)
snd_timer_rate    = $DF16   ; 2 B: 8.8 ticks/frame (track header, §6.6)

;; ---- cross-image plumbing ------------------------------------------------
SND_FETCH_VEC     = $DF18   ; 2 B: MAIN-image snd_fetch_record helper addr
                            ; (poked by snd_irq_install; the driver reaches
                            ; RAM code via `jmp (SND_FETCH_VEC)`)

;; ---- buffers --------------------------------------------------------------
snd_sid_shadow    = $DF1A   ; 25 B: $DF1A-$DF32 — last value per SID register
snd_rec_buf       = $DF33   ; 16 B: $DF33-$DF42 — current SFX record.  SFX
                            ; minis write regs 0-6 only, so a record is at
                            ; most 1+2*7 = 15 B; the fetch helper turns any
                            ; larger count into END (snd_irq.s), so a bad
                            ; pointer can never overrun this buffer again.

;; ---- Format B per-voice state, 3 B each (V1,V2,V3): $DF43-$DF63 ----------
;; An iMUSE cart (FMTC) has two song slots and keeps them in fmtc_state.inc.
.ifdef FMTC
.include "fmtc_state.inc"
.else
fmtb_ptrl         = $DF43   ; stream pointer
fmtb_ptrh         = $DF46   ;   (hi = 0: voice stopped)
fmtb_retl         = $DF49   ; CALL return pointer
fmtb_reth         = $DF4C   ;   (hi = 0: not in a CALL)
fmtb_left         = $DF4F   ; CALL bytes left
fmtb_wait         = $DF52   ; frames until the next record
fmtb_inst         = $DF55   ; current instrument
fmtb_wf           = $DF58   ; waveform of the sounding note (for OFF)
fmtb_note         = $DF5B   ; sounding note (arpeggio head)
fmtb_arpa         = $DF5E   ; arpeggio note 2 ($FF = no arpeggio)
fmtb_arpb         = $DF61   ; arpeggio note 3 ($FF = two-note)
.endif

;; ---- elapsed-frame accounting ---------------------------------------------
;; CIA1 Timer B (free-running, cascaded off Timer A = one PAL frame) is the
;; ground-truth frame clock; the raster IRQ is only the *delivery* vehicle.
;; SEI'd ROM-call stretches routinely span >1 frame and the VIC latch holds
;; a single pending IRQ, so raster ticks alone lose ~20% of frames (measured
;; 41 Hz effective in the bar, M1).  snd_tick advances the stream by
;; (snd_frame_last - TB_lo) frames, capped per IRQ; the remainder carries.
snd_frame_last    = $DF64   ; TB low byte at the last stream advance
snd_line_next     = $DF65   ; raster alternation (M2-pre): 0 = arm line A
                            ; next, 1 = arm line B next (snd_irq_body)
SND_SKIP_COUNT    = $DF66   ; u8, wraps: musical frames DISCARDED by the
                            ; resync (tempo-slip diagnostic — ~0/s in
                            ; gameplay = tempo holds 50 Hz; jumps only
                            ; across SEI'd room loads, by design)
SND_PUMP_VEC      = $DF67   ; 2 B: MAIN-image snd_main_pump address (poked
                            ; by snd_irq_install; other link images pump
                            ; via a local `jmp (SND_PUMP_VEC)` thunk)
SND_PUMP_CTR      = $DF69   ; u8 countdown: vm_cache_opcode pumps every
                            ; SND_PUMP_PERIOD opcodes (see vm_fetch.s)
SND_PUMP_PERIOD   = 8       ; opcodes between VM-tick pumps (tuning knob)

;; ---- command-pump scratch (M2) ---------------------------------------------
;; snd_cmd_pump copies the mailbox entry here before dispatch; separate from
;; the driver ZP so start/stop bodies can't collide with the stream core's
;; snd_zp_* usage.
snd_cmd_id_lo     = $DF6A
snd_cmd_id_hi     = $DF6B
snd_cmd_tmp       = $DF6C

;; ---- generic stream cursor + SFX runtime (M3) -------------------------------
;; snd_fetch_record_ram (snd_irq.s) reads records through THIS cursor so the
;; one RAM helper serves both streams; the driver copies music/SFX cursor in
;; and out around each advance (snd_rom.s wrappers).
snd_str_ptr       = $DF6D   ; 2 B: active stream address for the fetch
snd_str_bank      = $DF6F   ; active stream bank
snd_sfx_ptr       = $DF70   ; 2 B: SFX mini-stream cursor
snd_sfx_bank      = $DF72
snd_sfx_idle      = $DF73   ; idle frames remaining (SFX)
snd_sfx_prio      = $DF74   ; active SFX priority (resource byte 0)
snd_sfx_loop      = $DF75   ; SFX table flags bit0
snd_sfx_org       = $DF76   ; 2 B: mini-stream start (loop target)
snd_sfx_org_bank  = $DF78
snd_steal_base    = $DF79   ; current track's PREFERRED steal reg base
                            ; (0/7/14; default 14 = V3).  snd_divert_base
                            ; ($DF09) is the ACTIVE diversion.

;; $DF7A-$DFAA: NOT OURS — the engine's PUTACT queue (count + 12 x 4 B) lives
;;              here (rom/romcall.h PUTACT_QUEUE_COUNT / PUTACT_Q_BASE).  It
;;              was moved into cart RAM because low RAM had no contiguous
;;              block left and because this page is immune to the RAM sweeps
;;              that had already forced two relocations.  Granted out of this
;;              reserve after checking M4 needs no new state block.
;; $DFAB-$DFAC: NOT OURS — PUTACT drain cursor (drain_putact.s)
;; $DFAD-$DFEF: reserved (67 B)

;; ---- diagnostics + mailbox ------------------------------------------------
;; Command ring (M2, §6.4): 4 × 3-byte entries (cmd, id_lo, id_hi) at
;; $DFF0-$DFFB.  Single writer (VM $1C handler / foreground) bumps HEAD only
;; after the entry bytes are in place; single reader (snd_cmd_pump, IRQ or
;; SEI'd pump context) owns TAIL — no locking needed.  Full ring (next head
;; == tail): the writer DROPS the command and increments SND_DIAG.  The ring
;; holds THREE commands per tick (SC_057's 3 startSounds).  A stopSound whose
;; id has a START still queued rewrites that entry in place instead of
;; pushing (vm/conv_sound.s; ScummVM Sound::stopSound clears _soundQue the
;; same way) — MI1's recipe blast was the fourth push of its tick.
SND_MBOX          = $DFF0   ; 12 B: $DFF0-$DFFB — 4 × (cmd, id_lo, id_hi)
SND_MBOX_HEAD     = $DFFC   ; writer-owned entry index (0-3)
SND_MBOX_TAIL     = $DFFD   ; reader-owned entry index (0-3)
SND_CMD_START     = 0       ; startSound(id)
SND_CMD_STOP      = 1       ; stopSound(id)
SND_CMD_STOPALL   = 2       ; stopAllSounds
;; iMUSE carts only: commands that write the SID or the player's song state.
SND_CMD_FADE      = 3       ; song id_lo, release nibble in id_hi
SND_CMD_SPEED     = 4       ; song id_lo, speed in id_hi
SND_CMD_HOOK      = 5       ; song id_lo, jump hook in id_hi
SND_CMD_JUMP      = 6       ; the jump in fc_jump
SND_TICK_COUNT    = $DFFE   ; u8: increments every IRQ tick (soak/diag)
SND_DIAG          = $DFFF   ; u8: mailbox-overflow / assert counter
