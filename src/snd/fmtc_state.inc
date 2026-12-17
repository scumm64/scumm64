;; -------------------------------------------------------------------------
;; Format C player state: two song slots, voice ownership, command queue.
;; Must stay below $D000: the IRQ runs at $37 and reads under the KERNAL return
;; ROM.
;; -------------------------------------------------------------------------
FC_RAM          = $1C20

;; per voice [6]: X = 0-2 slot 0, X = 3-5 slot 1
fmtb_ptrl       = FC_RAM + 0
fmtb_ptrh       = FC_RAM + 6
fmtb_retl       = FC_RAM + 12
fmtb_reth       = FC_RAM + 18
fmtb_left       = FC_RAM + 24
fmtb_wait       = FC_RAM + 30
fmtb_inst       = FC_RAM + 36
fmtb_wf         = FC_RAM + 42
fmtb_note       = FC_RAM + 48
fmtb_arpa       = FC_RAM + 54
fmtb_arpb       = FC_RAM + 60
;; per slot [2]
fc_id           = FC_RAM + 66       ; sound id, 0 = free
fc_bank         = FC_RAM + 68
fc_basel        = FC_RAM + 70
fc_baseh        = FC_RAM + 72
fc_ctrll        = FC_RAM + 74
fc_ctrlh        = FC_RAM + 76
fc_cwait        = FC_RAM + 78
fc_hook0        = FC_RAM + 80
fc_hook1        = FC_RAM + 82
fc_tail         = FC_RAM + 84
fc_serial       = FC_RAM + 86
;; shared
fc_owner        = FC_RAM + 88       ; 3 B: slot writing each voice, $FF = none
fc_cur          = FC_RAM + 91
fc_i            = FC_RAM + 92
fc_xend         = FC_RAM + 93
fc_mine         = FC_RAM + 94       ; bit 7: this voice writes
fc_next_serial  = FC_RAM + 95
fc_run_serial   = FC_RAM + 96
fc_volume_set   = FC_RAM + 97
fc_t0           = FC_RAM + 98
fc_t1           = FC_RAM + 99
fc_t2           = FC_RAM + 100
fc_qhead        = FC_RAM + 101      ; byte offsets into fc_queue
fc_qtail        = FC_RAM + 102
fc_adding       = FC_RAM + 103      ; nonzero: the last trigger is still being filled
fc_add_id       = FC_RAM + 104
fc_add_mk       = FC_RAM + 105
fc_cmd          = FC_RAM + 106      ; 7 B: op, a, b, c, d, e, f
fc_queue        = FC_RAM + 113      ; FC_Q_ENTRIES x 6 B
FC_Q_ENTRIES    = 15                ; two doors before a marker queue up to 12
FC_Q_BYTES      = FC_Q_ENTRIES * 6
FC_RAM_END      = fc_queue + FC_Q_BYTES
;; Format B's per-voice state at $DF43-$DF63 is unused here, and the VM body can read it.
fc_speed        = $DF43             ; per slot [2]: 128 is normal, 0 holds the song
fc_acc          = $DF45             ; per slot [2]: song frames owed, in 1/128
fc_beat         = $DF47             ; per slot [2]: only with BEAT records in the song
fc_steps        = $DF49             ; song frames to run for this slot, this frame
fc_triggers     = $DF4A             ; iMUSE's trigger count: query_queue's answer
fc_jump         = $DF4B             ; 5 B: a direct jump waiting in the ring: id track beat tick
