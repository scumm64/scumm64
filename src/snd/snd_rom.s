;; -------------------------------------------------------------------------
;; SID music driver — bank 3 ROML module ($8100-$88FF)
;; (mailbox commands + sound table + VAR_MUSIC_TIMER accumulator.)
;;
;; Linked standalone via snd/sndrom.cfg; build_crt.py drops the binary into
;; bank 3 ROML at offset $0100 ($8000-$80FF is the chunk5 code-overflow
;; valve).  Called ONLY from the music raster IRQ / SEI'd foreground pumps
;; (snd_irq.s) with the cart mapped bank 3 / 16K — everything here runs
;; with I=1.  All state lives at fixed EasyFlash-RAM addresses
;; (snd_state.inc); the stream-advance core is the SAME file the M0 host
;; round-trip proved register-exact (src/snd/sid_stream_core.s).
;;
;; The driver is game-agnostic: which sound ids exist, where their streams
;; live and how they loop is DATA in the generated sound table
;; (snd_table.inc, from tools/audio/gen_snd_tracks.py + data/sid/tracks.json).
;; Track stream data itself lives OUTSIDE this module ($8900+ and other
;; cart regions; build_crt.py places it from snd_parts.json) — sndrom.cfg
;; caps this module at $88FF so the two can't collide.
;;
;; Cross-bank stream reads go through `jmp (SND_FETCH_VEC)` into the
;; MAIN-image RAM helper — reading a data bank unmaps THIS module, so the
;; copy loop must run from RAM the IRQ stub owns (rule 4 of efshadow.inc:
;; IRQ-internal bank flips bypass the shadows; the stub epilogue restores).
;;
;; JUMPTAB (fixed entry points, offsets from $8100):
;;   $8100  SND_TICK      advance music + SFX one frame (IRQ/pump, 50 Hz)
;;   $8103  SND_CMD_PUMP  drain the command mailbox (also run by SND_TICK)
;;   $8106  .word snd_table_idx — lets build_crt.py find the id table in
;;          this image and zero it on a cart built with "audio": false
;;          (no streams placed: every table address would point at that
;;          cart's room data, and the fetch would copy garbage records).
;; -------------------------------------------------------------------------

.include "snd_state.inc"

SND_DRIVER_BANK = 3

.segment "JUMPTAB"
        jmp     snd_tick            ; $8100
        jmp     snd_cmd_pump        ; $8103
        .word   snd_table_idx       ; $8106 — see header

.segment "CODE"

;; ---- snd_tick — ONE stream frame per IRQ delivery -------------------------
;; TEMPO MODEL (calibrated by ear, plan §14 M1 post-mortem):
;; advance AT MOST one musical frame per delivery, never more.  Catch-up
;; bursts replay register writes microseconds apart — note-on/off pairs
;; collapse and short notes vanish.  Missed frames are DISCARDED (resync),
;; counted in SND_SKIP_COUNT; delivery rate is the fix (M2-pre pumps).
;;
;; CIA1 Timer B (TA = one 50 Hz tick = a PAL frame's duration on PAL and
;; NTSC alike, cascaded, free-running; armed by
;; snd_irq_install) is the ground-truth frame clock: elapsed==0 guards
;; against >1 advance within a single frame when delivery exceeds 50 Hz.
CIA1_TB_LO = $DC06

snd_tick:
        inc     SND_TICK_COUNT      ; delivery heartbeat (diag, wraps)
.ifdef FMTC
        lda     snd_music_id_hi     ; zeroed at install, otherwise unused here:
        bne     :+                  ; clear the player's state on the first tick
        inc     snd_music_id_hi
        jsr     fc_reset
:
.endif
        jsr     snd_cmd_pump        ; commands first: ≤1 tick latency, and a
                                    ; START in this entry plays this frame
        lda     snd_sfx_run         ; anything to advance?  (paused music
        bne     @clock              ; doesn't count — but an SFX does)
        lda     snd_music_run
        beq     @resync             ; stopped: keep the clock pinned to "now"
        lda     snd_music_pause
        bne     @resync
@clock:
        lda     snd_frame_last
        sec                         ; TB counts DOWN: elapsed frames since
        sbc     CIA1_TB_LO          ; the last advance = (last - now) & $FF
        beq     @done               ; elapsed == 0 → same frame, no advance
        tax                         ; elapsed-1 frames are about to be
        dex                         ; DISCARDED — count them (tempo-slip
        beq     @adv                ; diagnostic): ~0/s in gameplay means
        txa                         ; the delivery pumps hold 50 Hz
        clc
        adc     SND_SKIP_COUNT
        sta     SND_SKIP_COUNT
@adv:
        lda     snd_music_run
        beq     @sfx
        lda     snd_music_pause
        bne     @sfx
        jsr     snd_music_frame     ; exactly one musical frame (+ timer)
@sfx:
        lda     snd_sfx_run
        beq     @resync
        jsr     snd_sfx_advance     ; exactly one SFX frame
@resync:
        lda     CIA1_TB_LO          ; discard any backlog — never burst
        sta     snd_frame_last
@done:
        rts

;; ---- snd_music_frame — one Format B frame + the music timer ---------------
.ifdef FMTC
snd_music_frame:
        jsr     fc_frame
        jmp     fc_run_flag

;; isSoundRunning and the pumps read snd_music_run.
fc_run_flag:
        lda     fc_id
        ora     fc_id+1
        sta     snd_music_run
        rts

;; A = sound id -> C clear, A = bank, X/Y = the song's address.  C set: no such song.
fc_lookup:
        ldx     #FC_SONGS
@next:  dex
        cpx     #$FF
        beq     @none
        cmp     fc_song_ids,x
        bne     @next
        ldy     fc_song_hi,x
        lda     fc_song_bank,x
        pha
        lda     fc_song_lo,x
        tax
        pla
        clc
        rts
@none:  sec
        rts

;; snd_cmd_id -> fc_cmd -> the player.  Ids above 255 name nothing on the cart.
snd_start_id:
        lda     #FC_START
        bne     fc_id_cmd
snd_stop_id:
        lda     #FC_STOP
fc_id_cmd:
        ldx     snd_cmd_id_hi
        bne     @out
        sta     fc_cmd
        lda     snd_cmd_id_lo
        sta     fc_cmd+1
        jsr     fc_command
        jmp     fc_run_flag
@out:   rts

;; A = a ring command the player runs: fade, speed, hook, jump.
snd_player_cmd:
        tax
        lda     snd_cmd_id_lo
        sta     fc_cmd+1
        lda     snd_cmd_id_hi
        sta     fc_cmd+2
        sta     fc_cmd+3            ; a hook's value, its class being 0
        cpx     #SND_CMD_JUMP
        beq     @jump
        cpx     #SND_CMD_HOOK
        beq     @hook
        cpx     #SND_CMD_SPEED
        beq     @speed
        cpx     #SND_CMD_FADE
        bne     @out
        lda     #FC_FADE
        bne     @run
@speed: lda     #FC_SPEED
        bne     @run
@hook:  lda     #0
        sta     fc_cmd+2
        lda     #FC_HOOK
        bne     @run
@jump:  ldx     #4
:       lda     fc_jump,x
        sta     fc_cmd+1,x
        dex
        bpl     :-
        lda     #FC_JUMP
@run:   sta     fc_cmd
        jsr     fc_command
        jmp     fc_run_flag
@out:   rts

snd_stop_music:
        lda     #FC_STOPALL
        sta     fc_cmd
        jsr     fc_command
        jmp     fc_run_flag
.else
snd_music_frame:
        jsr     fmtb_frame
        ;; VAR_MUSIC_TIMER accumulator (§6.6): acc(frac,lo,hi) += rate
        ;; (8.8, from the track header) once per ADVANCED musical frame.
        ;; main_loop.s copies acc's integer 16 bits into Var[14] every
        ;; game frame.
        lda     snd_timer_acc
        clc
        adc     snd_timer_rate
        sta     snd_timer_acc
        lda     snd_timer_acc+1
        adc     snd_timer_rate+1
        sta     snd_timer_acc+1
        bcc     :+
        inc     snd_timer_acc+2
:       rts
.endif

;; ---- snd_cmd_pump — drain the SND_MBOX command ring ------------------------
;; Ring protocol: see snd_state.inc.  Reader-owned tail; entries are copied
;; to snd_cmd_* scratch and the tail is bumped BEFORE dispatch, so a command
;; body can never re-read its own entry.
snd_cmd_pump:
        lda     SND_MBOX_TAIL
        cmp     SND_MBOX_HEAD
        beq     @done               ; ring empty
        tay                         ; Y = tail index (0-3)
        asl     a                   ; entry offset = tail*3
        adc     SND_MBOX_TAIL       ; (asl of 0-3 leaves carry clear)
        tax
        lda     SND_MBOX+1,x        ; id_lo
        sta     snd_cmd_id_lo
        lda     SND_MBOX+2,x        ; id_hi
        sta     snd_cmd_id_hi
        lda     SND_MBOX,x          ; cmd
        pha
        iny                         ; bump tail (consume)
        tya
        and     #3
        sta     SND_MBOX_TAIL
        pla
        cmp     #SND_CMD_START
        beq     @start
        cmp     #SND_CMD_STOP
        beq     @stop
        cmp     #SND_CMD_STOPALL
        beq     @stopall
.ifdef FMTC
        jsr     snd_player_cmd
        jmp     snd_cmd_pump
.else
        bne     snd_cmd_pump        ; unknown cmd: drop (always taken)
.endif
@start:
        jsr     snd_start_id
        jmp     snd_cmd_pump
@stop:
        jsr     snd_stop_id
        jmp     snd_cmd_pump
@stopall:
        jsr     snd_stop_music
        jsr     snd_sfx_stop        ; handback + clear (no-op if none)
        jmp     snd_cmd_pump
@done:
        rts

.ifndef FMTC
;; ---- snd_start_id — SND_START (id in snd_cmd_id_lo/hi) ---------------------
;; Sound-table dispatch (§6.4): music ids replace the current music
;; unconditionally (ScummVM Player_AD: new music stops the old); SFX ids
;; go to the single SFX slot with priority arbitration (§7.3).  Ids with
;; no table entry — jingles we don't ship, out-of-range — are IGNORED:
;; the current music keeps playing and isSoundRunning(id) stays false.
snd_start_id:
        lda     snd_cmd_id_hi
        beq     :+                  ; table indexes ids 0-127
        rts
:       lda     snd_cmd_id_lo
        bpl     :+
        rts
:       tax
        lda     snd_table_idx,x
        bne     :+                  ; id has no entry → ignore
        rts
:       cmp     #SND_SFX_IDX_BASE   ; idx partition: >= BASE → SFX slot
        bcc     :+
        jmp     snd_sfx_start       ; A = idx (BASE + slot)
:       tax                         ; X = music slot+1
        dex
        txa                         ; A = slot (0-based)
        asl     a
        asl     a
        asl     a                   ; A = slot*8 (SND_TABLE_SLOTS ≤ 16)
        sta     snd_cmd_tmp
        txa
        clc
        adc     snd_cmd_tmp
        tax                         ; X = slot*9 = header offset
        ;; steal-voice preference (header flags bits 4-5) — consumed at M3:
        ;; if an SFX is in flight, the diversion moves to the NEW track's
        ;; preferred voice right now (§7.3: the SFX keeps playing, its
        ;; writes are voice-relative; its old voice is re-cleared below)
        lda     snd_track_hdrs,x
        lsr     a
        lsr     a
        lsr     a
        lsr     a
        and     #$03                ; voice 0-2 (3 clamps to V3)
        tay
        lda     snd_steal_tbl,y
        sta     snd_steal_base
        ldy     snd_divert_base
        bmi     :+                  ; no SFX active → no diversion
        sta     snd_divert_base
:
        ;; silence + reset: shadow cleared to zero — sid2stream captures
        ;; every stream against a zero shadow (dev-start precedent).  The
        ;; clear goes through snd_sid_write so a diverted voice's chip
        ;; registers are left to the SFX that owns them.
        ldy     #24
@clr:
        lda     #0
        jsr     snd_sid_write
        dey
        bpl     @clr
        sta     snd_music_pause
        sta     snd_timer_acc       ; VAR_MUSIC_TIMER restarts with the track
        sta     snd_timer_acc+1
        sta     snd_timer_acc+2
        ;; table header: flags, bank, addr_lo, addr_hi, 3 unused, rate_frac,
        ;; rate_int.  The Format B track itself holds the loop flag and the
        ;; voice streams; fmtb_start reads it (through FMTB_READ_VEC).
        lda     snd_track_hdrs+1,x
        sta     fmtb_bank
        lda     snd_track_hdrs+2,x
        sta     fmtb_base
        lda     snd_track_hdrs+3,x
        sta     fmtb_base+1
        lda     snd_track_hdrs+7,x
        sta     snd_timer_rate
        lda     snd_track_hdrs+8,x
        sta     snd_timer_rate+1
        jsr     fmtb_start          ; voices, loop flag, volume, run = 1
        ;; engine-visible status (isSoundRunning reads these, no bank switch)
        lda     snd_cmd_id_lo
        sta     snd_music_id_lo
        lda     snd_cmd_id_hi
        sta     snd_music_id_hi
        lda     CIA1_TB_LO          ; pin the frame clock to "now"
        sta     snd_frame_last
        rts

;; ---- snd_stop_id / snd_stop_music -------------------------------------------
;; SND_STOP only silences the id it names (SCUMM stopSound semantics);
;; SND_STOPALL enters at snd_stop_music.  Gate-off (via the shadow) lets
;; the envelopes release naturally; the running flag drops immediately so
;; isSoundRunning goes false the same tick.
snd_stop_id:
        lda     snd_music_run
        beq     @try_sfx
        lda     snd_cmd_id_lo
        cmp     snd_music_id_lo
        bne     @try_sfx
        lda     snd_cmd_id_hi
        cmp     snd_music_id_hi
        bne     @try_sfx
        jmp     snd_stop_music
@try_sfx:
        lda     snd_sfx_run
        beq     @done
        lda     snd_cmd_id_lo
        cmp     snd_sfx_id_lo
        bne     @done
        lda     snd_cmd_id_hi
        cmp     snd_sfx_id_hi
        bne     @done
        jmp     snd_sfx_stop
@done:
        rts

snd_stop_music:
        lda     snd_music_run
        beq     @done
        lda     #0
        sta     snd_music_run
        jsr     snd_music_gate_off
@done:
        rts

.endif ; !FMTC

;; =========================================================================
;; SFX (M3, §7) — one slot, rides the voice snd_divert_base points at.
;; Mini-stream records are Format A with VOICE-RELATIVE reg indices 0-6;
;; writes go STRAIGHT to the chip at divert_base+reg — the music shadow is
;; never touched, so handback = replay 7 shadow bytes.  The mini's frame 0
;; writes all seven registers (render_sfx_stream.py guarantees it), so no
;; state survives from the previous owner.
;; =========================================================================

;; ---- snd_sfx_start — table idx in A (SND_SFX_IDX_BASE + slot) --------------
snd_sfx_start:
        sec
        sbc     #SND_SFX_IDX_BASE
        sta     snd_cmd_tmp         ; slot
        asl     a
        asl     a
        adc     snd_cmd_tmp         ; A = slot*5 (asl of ≤96 slots... slot ≤
        tax                         ; 50 keeps this in 8 bits: 50*5 = 250)
        ;; arbitration (§7.3, mirrors ScummVM allocateSfxSlot): a new SFX
        ;; plays iff its priority >= the active one's; else it is dropped
        lda     snd_sfx_run
        beq     @take
        lda     snd_sfx_hdrs,x      ; new priority
        cmp     snd_sfx_prio
        bcs     @take
        rts                         ; lower priority → dropped
@take:
        ;; header: prio, bank, addr_lo, addr_hi, flags
        lda     snd_sfx_hdrs,x
        sta     snd_sfx_prio
        lda     snd_sfx_hdrs+1,x
        sta     snd_sfx_bank
        sta     snd_sfx_org_bank
        lda     snd_sfx_hdrs+2,x
        sta     snd_sfx_ptr
        sta     snd_sfx_org
        lda     snd_sfx_hdrs+3,x
        sta     snd_sfx_ptr+1
        sta     snd_sfx_org+1
        lda     snd_sfx_hdrs+4,x
        and     #$01
        sta     snd_sfx_loop
        lda     #0
        sta     snd_sfx_idle
        ;; voice: keep the active diversion (preempt rides the same voice);
        ;; else steal the current track's preferred voice (default V3)
        lda     snd_divert_base
        bpl     @gate_off
        lda     snd_steal_base
        sta     snd_divert_base
@gate_off:
        ;; drop the music note on the stolen voice now — the mini's first
        ;; record may only arrive next frame if this tick already advanced
        clc
        adc     #4                  ; control register of that voice
        tay
        lda     snd_sid_shadow,y
        and     #$FE
        sta     SID_BASE,y
        ;; no music → nobody set the master volume since the last clear
        lda     snd_music_run
        bne     @vol_ok
        ldy     #24
        lda     #$0F
        jsr     snd_sid_write       ; via shadow: globals always hit the chip
@vol_ok:
        lda     snd_cmd_id_lo       ; engine-visible status (isSoundRunning)
        sta     snd_sfx_id_lo
        lda     snd_cmd_id_hi
        sta     snd_sfx_id_hi
        lda     #1
        sta     snd_sfx_run
        rts

;; ---- snd_sfx_stop — end of stream / stopSound / stopAllSounds --------------
;; Handback (§7.3): replay the diverted voice's 7 shadow bytes so it
;; rejoins the music with correct freq/wave/ADSR (or silence, if no music
;; runs — the shadow is zeroed at install and on every music start).
snd_sfx_stop:
        lda     snd_sfx_run
        beq     @done
        lda     #0
        sta     snd_sfx_run
        sta     snd_sfx_id_lo
        sta     snd_sfx_id_hi
        ldy     snd_divert_base
        lda     #$FF
        sta     snd_divert_base
        sty     snd_cmd_tmp
        ldx     #7
@replay:
        ldy     snd_cmd_tmp
        lda     snd_sid_shadow,y
        ;; The control register (X = 3: the 5th of the 7) of a voice whose
        ;; music note is NOT held (shadow gate off) goes back with no
        ;; waveform: the SFX's release is still dying out here, and the
        ;; music's waveform + pitch made that tail sound a faint beep at
        ;; an unrelated pitch -- for up to ~33 ms, the SID's stall when a
        ;; slow release is switched to a fast one (Loom's distaff notes).
        ;; The music's next note-on / OFF rewrites the whole
        ;; register (fmtb_core), and the shadow keeps the music's value.
        cpx     #3
        bne     @put
        lsr     a                   ; C = gate
        bcs     @held
        lda     #$00                ; no waveform, gate off: silent
        beq     @put                ; always
@held:  lda     snd_sid_shadow,y    ; a held music note: replay it as is
@put:
        sta     SID_BASE,y
        inc     snd_cmd_tmp
        dex
        bne     @replay
@done:
        rts

;; ---- snd_sfx_advance — one SFX frame (snd_tick, after the music) -----------
snd_sfx_advance:
        lda     snd_sfx_idle
        beq     @fetch_frame
        dec     snd_sfx_idle
        rts
@fetch_frame:
        lda     #0
        sta     snd_loop_guard      ; music's advance for this tick is done —
                                    ; safe to reuse its one-seek-per-frame guard
@fetch:
        lda     snd_sfx_ptr         ; SFX cursor → generic fetch cursor
        sta     snd_str_ptr
        lda     snd_sfx_ptr+1
        sta     snd_str_ptr+1
        lda     snd_sfx_bank
        sta     snd_str_bank
        jsr     snd_fetch_record
        lda     snd_str_ptr         ; …and back (fetch advanced it)
        sta     snd_sfx_ptr
        lda     snd_str_ptr+1
        sta     snd_sfx_ptr+1
        lda     snd_str_bank
        sta     snd_sfx_bank
        lda     snd_rec_buf
        cmp     #$FF
        beq     @end
        cmp     #$81
        bcs     @idle
        ;; write record: A = count; regs are voice-relative 0-6
        sta     snd_zp_tmp
        ldx     #1
@wloop:
        lda     snd_zp_tmp
        beq     @done
        dec     snd_zp_tmp
        lda     snd_rec_buf,x       ; reg index 0-6
        inx
        clc
        adc     snd_divert_base     ; + stolen voice's register base
        tay
        lda     snd_rec_buf,x       ; value
        inx
        sta     SID_BASE,y          ; chip only — the shadow is music's
        jmp     @wloop
@done:
        rts
@idle:
        and     #$7F
        sec
        sbc     #1
        sta     snd_sfx_idle
        rts
@end:
        lda     snd_sfx_loop
        beq     @stop
        lda     snd_loop_guard      ; an empty loop would spin the fetch
        bne     @stop
        inc     snd_loop_guard
        lda     snd_sfx_org         ; loop-to-start (frame 0 re-inits all
        sta     snd_sfx_ptr         ; seven regs, so the seam is clean)
        lda     snd_sfx_org+1
        sta     snd_sfx_ptr+1
        lda     snd_sfx_org_bank
        sta     snd_sfx_bank
        jmp     @fetch
@stop:
        jmp     snd_sfx_stop

;; ---- fetch/loop plumbing required by the core ----------------------------
;; The record fetch must execute from RAM (it maps the stream's data bank
;; over this ROM) — bounce through the vector snd_irq_install planted.
snd_fetch_record:
        jmp     (SND_FETCH_VEC)


;; Format B music bytes: RAM helper maps fmtb_bank (see snd_irq.s)
fmtb_read:
        jmp     (FMTB_READ_VEC)

;; ---- shared SID write/shadow routines + the Format B player ----------------
SND_NO_FORMAT_A_MUSIC = 1           ; music is Format B (fmtb_core.s)
.include "snd_mod.inc"              ; generated: SND_MOD = 1 when this cart's tracks use it
.include "sid_stream_core.s"
.ifdef FMTC
.include "fmtc_core.s"
.else
.include "fmtb_core.s"
.endif

;; ---- sound table (generated data, game knowledge lives here) ---------------
.segment "RODATA"
snd_steal_tbl:                      ; preferred-voice field 0-3 → reg base
        .byte   0, 7, 14, 14        ; (3 is reserved; clamps to V3)
.include "snd_table.inc"
