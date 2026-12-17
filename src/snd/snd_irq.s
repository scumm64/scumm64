;; -------------------------------------------------------------------------
;; SID music raster IRQ — MAIN-image side
;;
;; LOWCODE (always-visible RAM, $4000-$7FFF): the IRQ can interrupt code
;; running under any $01/cart mapping, so the stub must not live in the
;; cart-shadow window or under a ROM.
;;
;; Dual entry paths:
;;   KERNAL mapped:  hw $FFFE → $FF48 (KERNAL saves A/X/Y) → jmp ($0314) →
;;                   snd_irq_kernal_entry → body → jmp $EA81 (pull, RTI).
;;   KERNAL out:     hw $FFFE reads RAM → snd_irq_ram_entry (saves its own
;;                   regs) → body → RTI.  Since the high-RAM reclaim
;;                   (docs/archive/plan_highram_reclaim.md) MAIN play runs $01=$35,
;;                   so this is the PRIMARY delivery path during gameplay
;;                   (the KERNAL path still serves ROM-call windows, $37).
;;                   RAM $FFFA (NMI) parks on an RTI so RESTORE is a no-op
;;                   with KERNAL out.
;;
;; The body maps the driver bank WITHOUT touching the EF shadows (rule 4 of
;; rom/efshadow.inc) and restores the interrupted mapping FROM them.
;; Interrupted-context requirements (audited at M1a): every IRQ-enabled
;; window has I/O mapped ($01 = $35/$36/$37), so SID/EF-RAM stores work.
;;
;; ZP $1C-$1F belong to the driver exclusively (romcall.h) — the foreground
;; never touches them, so the IRQ needs no ZP save/restore.
;; -------------------------------------------------------------------------

.include "snd_state.inc"
.include "../rom/efshadow.inc"

.export _snd_irq_install
.export _snd_main_pump
.import _cursor_tick

SND_DRIVER_BANK  = 3
SND_TICK_ENTRY   = $8100
SND_IRQ_VEC_LO   = $1D1E        ; canonical holder (romcall.h); roomload's
SND_IRQ_VEC_HI   = $1D1F        ; vector restore copies $0314/15 from here
;; PAL/NTSC (docs/archive/plan_pal_ntsc_support.md): ONE build serves both, so every
;; VIC raster compare constant must be < 256.  PAL has 312 lines (0..311),
;; NTSC 263 (6567R8) or 262 (6567R56A); a compare >= 256 exists only on PAL
;; and never matches on NTSC — the old line B = 276 killed this IRQ after its
;; first fire on NTSC hardware (music stalled, then sprinted on catch-up).
;; Below 256 the compare needs no $D011 bit 8, so the handler never touches
;; $D011 at all.  Do not raise either line past 255 without detecting the
;; video standard first (snd_set_tick_latch below knows how).
;;
;; Placement: clear of the main-loop raster polls — wait_raster(50) and
;; wait_raster_250 are EXACT compares an IRQ in progress can make them miss,
;; so neither line may sit just before 50 or 250.  B = 252 fires after both
;; (main_loop.s's `< 251` wait ends at 251).  Separation is 132/131 lines on
;; NTSC and 132/180 on PAL: roughly half a frame either way, which is all the
;; alternation needs.
RASTER_LINE_A    = 120
RASTER_LINE_B    = 252
.assert RASTER_LINE_A < 256 && RASTER_LINE_B < 256, error, "raster compare >= 256 is PAL-only (plan_pal_ntsc_support.md)"

;; CIA1 Timer A latch = one tick of the 50 Hz engine clock, minus 1.  The tick
;; is a PAL frame's DURATION (312 x 63 = 19656 cycles at 985248 Hz = 19.950 ms),
;; not "a video frame": the music streams and every wall-clock timer are
;; authored in it.  NTSC keeps the same duration at its own phi2 (1022727 Hz):
;; 19.9503 ms x 1022727 = 20403.6 cycles.  NOT the NTSC frame (17095) — that
;; would run everything 20% fast.  PAL-N (Drean, 312 lines, 1023440 Hz)
;; detects as PAL and runs ~3.9% fast; accepted (plan §7).
TICK_LATCH_PAL   = 19655
TICK_LATCH_NTSC  = 20403

;; ---- input latch -------------------------------------------------------------
;; Two bytes below VM_SCRIPT_WINDOW, registered in
;; tools/checks/check_mem_collisions.py.  They MUST be below $D000: this IRQ can
;; fire while $01 = $37 (any ROM-bank call — VM tick, blitter, bmptext), and
;; in that context $E000+ READS return KERNAL ROM while writes go to RAM, so
;; MAIN's own DATA/BSS cannot hold state the IRQ read-modify-writes.  That
;; trap already invalidated one probe (a read-modify-write that read KERNAL ROM).
INPUT_CLICK_PENDING = $1BE2     ; sticky: a fire edge happened; handle_input
                                ; consumes it (writes 0) once per pass
INPUT_FIRE_PREV     = $1BE3     ; last fire level SEEN BY THE IRQ (1 = down)

.segment "LOWCODE"

;; ---- void snd_irq_install(void) -------------------------------------------
;; Point all vectors at the handler, arm the VIC raster IRQ.  Call once at
;; boot AFTER the EF shadows are seeded (main() does both, in order).
_snd_irq_install:
        sei
        lda     #<snd_irq_kernal_entry
        sta     SND_IRQ_VEC_LO
        sta     $0314
        lda     #>snd_irq_kernal_entry
        sta     SND_IRQ_VEC_HI
        sta     $0315
        ;; RAM vectors under the KERNAL ROM (writes always reach RAM)
        lda     #<snd_irq_ram_entry
        sta     $FFFE
        lda     #>snd_irq_ram_entry
        sta     $FFFF
        lda     #<snd_nmi_rti
        sta     $FFFA
        lda     #>snd_nmi_rti
        sta     $FFFB
        ;; cross-image fetch vector for the bank-3 driver
        lda     #<snd_fetch_record_ram
        sta     SND_FETCH_VEC
        lda     #>snd_fetch_record_ram
        sta     SND_FETCH_VEC+1
        lda     #<fmtb_read_ram     ; Format B music byte reader
        sta     FMTB_READ_VEC
        lda     #>fmtb_read_ram
        sta     FMTB_READ_VEC+1
        ;; cross-image pump vector (VM image pumps mid-tick, vm_fetch.s)
        lda     #<_snd_main_pump
        sta     SND_PUMP_VEC
        lda     #>_snd_main_pump
        sta     SND_PUMP_VEC+1
        lda     #SND_PUMP_PERIOD
        sta     SND_PUMP_CTR
        ;; state defaults
        lda     #0
        sta     snd_music_run
        sta     snd_music_pause
        sta     SND_TICK_COUNT
        sta     SND_SKIP_COUNT
        sta     SND_DIAG
        sta     SND_MBOX_HEAD       ; command ring empty (M2, §6.4)
        sta     SND_MBOX_TAIL
        sta     snd_timer_acc       ; Var[14] reads 0 until music starts —
        sta     snd_timer_acc+1     ; EF RAM powers up as garbage and
        sta     snd_timer_acc+2     ; music_timer_tick copies unconditionally
        sta     snd_music_id_lo     ; ids/flags too: isSoundRunning compares
        sta     snd_music_id_hi     ; against these before any sound starts
        sta     snd_sfx_id_lo       ; (observed $FF garbage in snd_sfx_run
        sta     snd_sfx_id_hi       ; on a cold VICE boot)
        sta     snd_sfx_run
        ;; SID shadow: EF RAM powers up as garbage, and the M3 SFX
        ;; handback REPLAYS the shadow — it must never replay junk.
        ldy     #24
:       sta     snd_sid_shadow,y
        dey
        bpl     :-
        lda     #$FF
        sta     snd_divert_base
        lda     #14                 ; default SFX steal voice = V3 (§7.3)
        sta     snd_steal_base
        lda     #1                  ; line A armed below → arm B on 1st fire
        sta     snd_line_next
        ;; Frame clock: CIA1 Timer A free-runs at one 50 Hz tick (a PAL
        ;; frame's duration on either standard — snd_set_tick_latch picks
        ;; the latch), Timer B counts TA underflows down from $FFFF — a hardware frame counter snd_tick
        ;; reads to advance by ELAPSED frames (SEI stretches spanning >1
        ;; frame collapse into one latched raster IRQ; measured 41 Hz
        ;; effective without this).  CIA IRQs stay masked (cia_init's $7F) —
        ;; the timers are a clock, not an interrupt source.  cia_init left
        ;; CRA/CRB = $08 (one-shot, stopped); keyboard/joystick use only
        ;; PRA/DDRA, so the timers are ours.
        jsr     snd_set_tick_latch  ; TA latch lo/hi (HICODE, below)
        lda     #$FF
        sta     $DC06               ; TB latch lo
        sta     $DC07               ; TB latch hi
        lda     #$11                ; TA: force-load + start, continuous
        sta     $DC0E
        lda     #$51                ; TB: count TA underflows, load + start
        sta     $DC0F
        ;; arm: raster line A first, source enabled.  Compare bit 8 is
        ;; cleared once here and never set again (both lines < 256).
        lda     #RASTER_LINE_A
        sta     $D012
        lda     $D011
        and     #$7F                ; raster compare bit 8 = 0
        sta     $D011
        lda     #$FF
        sta     $D019               ; ack anything latched
        lda     #$01
        sta     $D01A               ; enable raster IRQ
        cli
        rts

;; ---- entries ---------------------------------------------------------------
snd_irq_kernal_entry:               ; KERNAL $FF48 already saved A/X/Y
        jsr     snd_irq_body
        jmp     $EA81               ; KERNAL tail: pull Y/X/A, RTI

snd_irq_ram_entry:                  ; raw hw vector (KERNAL banked out)
        pha
        txa
        pha
        tya
        pha
        jsr     snd_irq_body
        pla
        tay
        pla
        tax
        pla
snd_nmi_rti:
        rti

;; ---- common body -----------------------------------------------------------
snd_irq_body:
        lda     $D019
        sta     $D019               ; ack the raster source
        ;; Alternate the compare between RASTER_LINE_A and _B (M2-pre, plan
        ;; §14): two delivery opportunities per frame, about half a frame
        ;; apart.  The elapsed==0 guard in snd_tick makes the surplus
        ;; delivery free; a SEI stretch costs a tick only if it spans BOTH
        ;; crossings (measured 41 Hz effective with a single line).  Both
        ;; lines are < 256, so this never touches $D011 — no race with
        ;; switch_to_bitmap's `#$3B → $D011`, and nothing PAL-only.
        ldx     snd_line_next       ; 1 = arm B next, 0 = arm A next
        lda     snd_raster_lines,x
        sta     $D012
        txa
        eor     #1
        sta     snd_line_next

        ;; ---- latch the joystick fire edge ---------------------------------
        ;; The main loop samples $DC00 once per PASS, and a pass in a
        ;; script-heavy room is 200-330 ms.  The port has no latch, so a
        ;; click shorter than a pass can fall entirely between two polls and
        ;; never be seen: roughly 3 of 5 clicks were measured lost in the
        ;; SCUMM bar.  Sampling here instead makes the detection rate a
        ;; property of the FRAME rate (2x per frame, ~100 Hz), which no amount
        ;; of script load can slow down.
        ;;
        ;; Sticky by design: set here, cleared only by handle_input's consume.
        ;; One bit, not a counter — two presses inside one pass registering as
        ;; one is almost certainly what the player wanted (plan §4 Phase 1).
        ;; Costs ~15 cycles on a handler that already runs twice a frame.
        lda     $DC00
        and     #$10                ; bit 4 = fire, ACTIVE LOW
        bne     @fire_up
        lda     INPUT_FIRE_PREV
        bne     @input_done         ; still held — not an edge
        lda     #1
        sta     INPUT_FIRE_PREV
        sta     INPUT_CLICK_PENDING
        bne     @input_done         ; always (A = 1)
@fire_up:
        lda     #0
        sta     INPUT_FIRE_PREV
@input_done:

        ;; Step the cursor at frame rate (Phase 2).  cursor_tick self-gates on
        ;; CIA1 TB so the two callers (here and the pump below) cannot double
        ;; step within one frame.
        jsr     _cursor_tick

        ;; Cart ROML at $8000 is only visible when LORAM=1 AND HIRAM=1 —
        ;; the main loop runs $01=$35 (HIRAM=0), so mapping bank 3 without
        ;; forcing $01 executes RAM garbage at $8100 (the M1 first-boot
        ;; crash: BRK → KERNAL RESTOR unhooked the vectors).  Same reason
        ;; the $0200 trampoline sets $01=$37 for every ROM call.  $37 (not
        ;; $35!) is mandatory here: $35 unmaps the cart entirely — see
        ;; docs/archive/plan_highram_reclaim.md CORRECTION 2.
        lda     $01
        pha
        lda     #$37
        sta     $01
        lda     #SND_DRIVER_BANK    ; map the driver — shadows untouched
        sta     $DE00               ; (efshadow.inc rule 4)
        lda     #$07
        sta     $DE02
        jsr     SND_TICK_ENTRY
        lda     EF_BANK_SHADOW      ; restore the interrupted mapping
        sta     $DE00
        lda     EF_MODE_SHADOW
        sta     $DE02
        pla
        sta     $01
        rts

;; Indexed by snd_line_next.  LOWCODE like the handler (the IRQ can fire
;; under any mapping, so it must not read HITAIL).
snd_raster_lines:
        .byte   RASTER_LINE_A, RASTER_LINE_B

;; ---- snd_fetch_record (cart implementation) --------------------------------
;; Reached from the bank-3 driver via `jmp (SND_FETCH_VEC)`.  Copies the
;; next Format-A record from the stream's data bank into snd_rec_buf and
;; advances the cursor; handles the $80 JUMP record (bank, page).  Runs
;; from RAM because mapping the data bank unmaps the driver ROM; restores
;; the driver bank before RTS (the return address is driver ROML).
;; IRQ-context or SEI'd pump context only — the $DE00 flips bypass the
;; shadows (rule 4); both callers restore the hardware FROM them on exit.
;; Mirrors the host implementation in tools/audio/sid/streamplayer.s — the M0
;; round-trip proves the shared record semantics; keep them in lockstep.
;;
;; M3: operates on the GENERIC cursor (snd_str_ptr/snd_str_bank) so the
;; one helper serves the music stream AND the SFX mini-stream — the
;; driver-side wrappers (snd_rom.s) copy the right cursor in and out.
snd_fetch_record_ram:
        lda     snd_str_ptr
        sta     snd_zp_ptr
        lda     snd_str_ptr+1
        sta     snd_zp_ptr+1
        lda     snd_str_bank
        sta     $DE00               ; map the data bank
        ldy     #0
        lda     (snd_zp_ptr),y
        ;; Only SFX minis come through here (music is Format B since
        ;; 2026-10-13, read by fmtb_read_ram).  A mini record writes at most
        ;; 7 registers and snd_rec_buf is 16 B, so any count of 8..$80
        ;; (garbage, or the retired $80 JUMP record) becomes END: a bad
        ;; pointer must stop the sound, never overrun the buffer (the cart-2
        ;; $76-length hang copied 237 B into $E000).
        cmp     #$08
        bcc     @notbank
        cmp     #$81
        bcs     @notbank
        lda     #$FF
@notbank:
        sta     snd_rec_buf
        cmp     #$81
        bcs     @len1               ; idle / $FF: 1-byte record
        asl     a                   ; write record: length = 1 + 2n
        clc
        adc     #1
        sta     snd_zp_tmp
        ldy     #1
@cp:
        cpy     snd_zp_tmp
        bcs     @adv
        lda     (snd_zp_ptr),y
        sta     snd_rec_buf,y
        iny
        bne     @cp
@len1:
        lda     #1
        sta     snd_zp_tmp
@adv:
        lda     snd_zp_tmp
        clc
        adc     snd_str_ptr
        sta     snd_str_ptr
        bcc     :+
        inc     snd_str_ptr+1
:
        lda     #SND_DRIVER_BANK
        sta     $DE00               ; back to the driver for the RTS
        rts

;; ---- fmtb_read_ram ---------------------------------------------------------
;; Reached from the bank-3 Format B core via `jmp (FMTB_READ_VEC)`:
;; A = byte at (snd_zp_ptr),Y in bank fmtb_bank.  Preserves X, Y and C (the
;; core's 16-bit adds rely on C across it).  Same context rules as
;; snd_fetch_record_ram: IRQ or SEI'd pump, 16K mode, $01=$37; the $DE00
;; flip bypasses the shadows (rule 4) and is undone before the RTS, whose
;; return address is driver ROML.
fmtb_read_ram:
        lda     fmtb_bank
        sta     $DE00
        lda     (snd_zp_ptr),y
        pha
        lda     #SND_DRIVER_BANK
        sta     $DE00
        pla
        rts

;; ---- void snd_main_pump(void) ----------------------------------------------
;; Foreground delivery point (M2-pre, plan §14).  Two callers:
;;   1. main_loop.s, once per iteration at the wait_raster top;
;;   2. the VM opcode fetch (vm_fetch.s), every SND_PUMP_PERIOD opcodes via
;;      `jmp (SND_PUMP_VEC)` — the VM tick is the long (often >1 frame)
;;      SEI'd stretch where the 1-deep VIC latch loses whole frames.
;; Caller contract: live banking state == the EF shadows (true in the main
;; loop, cart off; true at trampoline level inside ROM calls — the $0200
;; template stamps the shadows; NOT true inside inner rule-3 bank flips, so
;; never pump from those).  The elapsed==0 guard in snd_tick makes surplus
;; calls free.  SEI-bracketed throughout: the IRQ epilogue restores banking
;; FROM the shadows, so it must never interrupt this rule-4-style flip (the
;; shadows deliberately do not track it); the exit restores the shadowed
;; state, so the block is self-consistent per efshadow.inc.  Driver ZP
;; $1C-$1F is safe here for the same reason (SEI'd; the foreground never
;; touches it otherwise).
_snd_main_pump:
        ;; Cursor first, and BEFORE the music early-out: the pointer has to
        ;; keep moving whether or not anything is playing.  This is the call
        ;; that matters — the VM tick holds SEI for longer than a frame, so
        ;; the raster IRQ above simply does not fire during it, and a
        ;; cursor stepped only from the IRQ would stall for the whole tick.
        ;; The VM's fetch loop calls here every SND_PUMP_PERIOD opcodes
        ;; (vm/vm_fetch.s), which is the existing answer to exactly this
        ;; problem for the music.
        jsr     _cursor_tick
        lda     snd_music_run       ; cheap out; EF RAM visible ($01=$35 has
        ora     snd_sfx_run         ; I/O mapped, same as every caller here)
        beq     @skip
        php                         ; preserve caller's I flag
        sei
        lda     $01
        pha
        lda     #$37                ; ROML needs LORAM=1 (see snd_irq_body)
        sta     $01
        lda     #SND_DRIVER_BANK
        sta     $DE00
        lda     #$07
        sta     $DE02
        jsr     SND_TICK_ENTRY
        lda     EF_BANK_SHADOW      ; restore the foreground mapping
        sta     $DE00
        lda     EF_MODE_SHADOW
        sta     $DE02
        pla
        sta     $01
        plp
@skip:
        rts

;; (The M1 boot-autoplay dev hook is gone: music now starts from the
;;  converted bytecode via the $1C sound opcode → command mailbox.  The
;;  driver keeps zero game knowledge — ids live in scripts + the generated
;;  sound table only.)

;; ---- snd_set_tick_latch (boot only) ----------------------------------------
;; Detect PAL vs NTSC and load CIA1 TA's latch with the matching 50 Hz tick
;; (TICK_LATCH_PAL/_NTSC above).  HICODE: called once, from snd_irq_install
;; at boot — main() has $01=$35 and IRQs are SEI'd there, and nothing on the
;; ROM side or in an IRQ ever enters it (c64_4000.cfg HITAIL rules).
;;
;; Discriminator: while raster bit 8 ($D011 bit 7) is set, PAL's $D012 runs
;; 0..55 (lines 256..311), NTSC's never exceeds 6 (256..262).  Wait for the
;; bit-8 stretch, then watch it to its end; any low byte >= 16 means PAL.
;; Reading $D012 before re-testing bit 8 means a wrap to line 0 in between
;; reads as a small value and exits — it can only err toward "still
;; looking", never misclassify.  Costs at most ~1.2 frames, once.
.segment "HICODE"
snd_set_tick_latch:
@wait:  bit     $D011
        bpl     @wait               ; until raster bit 8 = 1
@scan:  lda     $D012
        cmp     #16
        bcs     @pal
        bit     $D011
        bmi     @scan               ; stretch ended without reaching 16
        ldx     #<TICK_LATCH_NTSC
        ldy     #>TICK_LATCH_NTSC
        bne     @set                ; always (hi byte $4F)
@pal:   ldx     #<TICK_LATCH_PAL
        ldy     #>TICK_LATCH_PAL
@set:   stx     $DC04               ; TA latch lo
        sty     $DC05               ; TA latch hi
        rts
