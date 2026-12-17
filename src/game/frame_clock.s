; frame_clock.s — pacing clock: wall-clock for TEXT, nominal tick for SCRIPTS
;
; Every duration timer in the engine used
; to count MAIN-LOOP PASSES while its constants were written as if those
; passes were 60 fps frames.  The loop is raster-gated (one pass >= one video
; frame) but a pass spans 4-16 frames in practice — measured 2026-09-16:
; 11.5 passes/s idle in room 33, 9.4 while walking, 3.1 while scrolling,
; 2-4.5 in the SCUMM bar.  So a "2 second" message held for 10-33 s.
;
; This module publishes TWO different steps per pass, because the original
; engine treats the two kinds of timer differently and so must we:
;
;   _frame_elapsed   MEASURED ticks since the previous pass, [1..CAP].  A
;                    tick is 20 ms (a PAL frame's duration) on PAL AND NTSC.
;                    Drives message/dismiss timers via frame_dec.  WALL CLOCK.
;
;   SCRIPT_DELAY_STEP ($CF90)  min(_frame_elapsed, clamp(Var[19], 1, 15)).
;                    Drives the VM `delay` countdown in vm_tick_phase1.s.
;                    NOMINAL TICK, exactly as the original engine does it.
;
; ---- why scripts are NOT wall-clock -----------------------------------------
; ScummVM (engines/scumm/scumm.cpp, the v4/v5 main loop) does:
;
;       delta = VAR(VAR_TIMER_NEXT);        // MI1's SC_001 sets 6; LF_010's
;       if (delta < 1) delta = 1;           // LS_204 sets 5 — live in SCUMM64
;       if (delta > 15) delta = 15;         // as Var[19], verified at runtime
;       decreaseScriptDelay(delta);         // script.cpp:1628
;       _talkDelay -= delta;
;
; i.e. script delays advance by a FIXED NOMINAL TICK per loop pass, never by
; measured time.  The original then SLEEPS so the pass really lasts delta/60 s;
; on a machine too slow to hit that rate the whole world just runs slow, and —
; crucially — the per-pass VM workload stays bounded.
;
; SCUMM64 cannot hit the nominal rate in script-heavy rooms, so advancing script
; delays by MEASURED time (which this file did on its first cut)
; makes every delayed script "always ready": it runs on EVERY pass instead of
; every Nth, the per-pass workload rises without limit, and the loop rate — and
; with it the cursor and the walker, which step once per pass — collapses.
; Measured in the SCUMM bar: 4.5 passes/s before, 2.1 after, with the pointer
; visibly dragging.  The nominal tick restores the original's degradation
; model: animation cadence degrades gracefully instead of eating input latency.
;
; TEXT deliberately diverges and stays wall-clock.  The original uses delta
; there too, but only because its loop really does hit the nominal rate — a
; line is meant to be readable for N seconds, not for N engine ticks.  That is
; a readability property, not a simulation one, and it is the whole point of
; the plan.  Relative pacing between scripts and actor movement, which is what
; "feel" depends on, is what the nominal tick protects.
;
; The min() against measured elapsed matters at the fast end: without it, a
; room running near 50 passes/s would advance scripts ~4x faster than real
; time.  So: never faster than wall clock, never faster than the nominal tick.
;
; ---- the clock --------------------------------------------------------------
; CIA1 Timer B, already armed unconditionally at boot by snd_irq_install
; (snd/snd_irq.s): TA free-runs at one PAL-frame-equivalent tick (19.95 ms;
; snd_set_tick_latch detects the video standard at boot and loads 19655 on
; PAL, 20403 on NTSC — the same DURATION, not the NTSC frame) and TB counts TA underflows DOWN from $FFFF.  CIA IRQs
; stay masked — the timers are a clock, not an IRQ source.  We only READ $DC06;
; the standing "never touch CIA1 $DC04-0F" invariant is about writes/config and
; is respected.  The SID driver keeps its OWN snapshot (snd_frame_last, $DF64)
; — never touch that one.
;
; Reading TB's low byte alone is enough: it wraps every 256 frames (5.12 s) and
; (last - now) & $FF is correct for any gap below that.  A LONGER gap aliases to
; an arbitrary value — harmless precisely because of FRAME_ELAPSED_CAP, so no
; re-seed after room loads / save / pause is needed.
;
; CAP SIZING (deviates from the plan's 8): the cap must exceed the slowest
; LEGITIMATE pass, or it silently re-imposes the slowdown this is fixing.
; Measured 2026-09-16: a scrolling walk runs 3.1 passes/s = 16 frames per pass,
; and the SCUMM bar dips to 1.1 = 46 frames.  The plan's 8, and a first cut at
; 24, both clamped ordinary gameplay passes.  50 = exactly one second: "no
; single pass ever counts as more than a second".  Everything slower is a stall
; (room load, save/load, F5 pause), where the cap is the whole defense — and a
; room change cancels active text anyway.
;
; ---- addresses --------------------------------------------------------------
; The plan called for $DF7A/$DF7B in EF cart RAM, but that page is FULL (the
; PUTACT queue took $DF7A-$DFAA on 2026-08-16 and $DFEF belongs to VMTRACE /
; ORPHANTRACE).  Only the SCRIPT step needs a shared address, because it is the
; one value bank-17 VM code reads; $CF90 (freed with the dead
; TEST_SCRIPT_BASE shadow) is plain low RAM and reads identically from the MAIN
; image, from bank 17 and from any ROM bank.  The measured value and the TB
; snapshot are MAIN-only and live in DATA, costing no fixed-address budget.

.include "game_limits.inc"      ; GAME_SCRIPT_TIMER_* (plan M3.3)

.export _frame_clock_init
.export _frame_clock_tick
.export _frame_dec
.export _frame_elapsed
.export _frame_last             ; DEBUG_STEP's park re-seeds it (dbg_step.s dbg_step_frame)

; Same names as rom/romcall.h — the collision checker treats a renamed
; equate at the same address as an alias.
SCRIPT_DELAY_STEP = $CF90       ; u8: VM `delay` step, [1..15]
FRAME_ELAPSED_CAP = 50          ; 1.0 s — see CAP SIZING in the header

; SCUMM Var[19] = VAR_TIMER_NEXT (ScummVM engines/scumm/vars.cpp, v4/v5).  A
; RESERVED ENGINE global, not game knowledge: every v4/v5 title sets it, and a
; script that retunes the tempo (MI1 uses 1, 5, 6, 10 and 12 in different
; scenes) retunes SCUMM64 with it, exactly as in the original.  Var[] base is
; $CC20 with 2 bytes per entry, so Var[19] is at $CC20 + 38.
VAR_TIMER_NEXT_LO = $CC46
VAR_TIMER_NEXT_HI = $CC47
DELTA_MAX         = 15          ; ScummVM: `if (delta > 15) delta = 15`

CIA1_TB_LO        = $DC06

.segment "DATA"                 ; MAIN-only; readable at the $01=$35 steady
                                ; state.  Explicitly seeded by frame_clock_init,
                                ; so the init values are not load-bearing.
_frame_elapsed: .byte 1         ; measured 50 Hz ticks since the previous pass
_frame_last:     .byte 0         ; $DC06 snapshot at the previous pass

.segment "CODE"

; ----------------------------------------------------------------------------
; void frame_clock_init(void)
; Seed the clock before the main loop runs.  Called from main() right after
; snd_irq_install() has armed TA/TB — until then $DC06 is not yet a frame
; counter.
; ----------------------------------------------------------------------------
_frame_clock_init:
        lda CIA1_TB_LO
        sta _frame_last
        lda #1
        sta _frame_elapsed
        sta SCRIPT_DELAY_STEP
        rts

; ----------------------------------------------------------------------------
; void frame_clock_tick(void)
; One call per main-loop pass, at the top, BEFORE the blank-screen branch so
; both branches are paced by the same clock.
; ----------------------------------------------------------------------------
_frame_clock_tick:
        ; ---- measured elapsed (wall clock) -> _frame_elapsed ----
        lda CIA1_TB_LO          ; "now" — TB counts DOWN
        tax                     ; stash it for the new snapshot
        eor #$FF                ; A = _frame_last - now (mod 256):
        sec                     ;   (~now) + _frame_last + 1
        adc _frame_last
        stx _frame_last
        bne @nonzero
        lda #1                  ; two passes inside one frame (wait_raster is
        bne @have               ; an equality poll, so normally impossible) —
                                ; degrade to per-pass rather than stalling
                                ; every timer.  Always taken.
@nonzero:
        cmp #FRAME_ELAPSED_CAP+1
        bcc @have
        lda #FRAME_ELAPSED_CAP  ; slower than any real pass = a stall;
                                ; clamp, don't expire the message
@have:
        sta _frame_elapsed

        ; ---- nominal script tick -> SCRIPT_DELAY_STEP ----
        ; step = min(measured, clamp(Var[19], 1, DELTA_MAX)).  A stays measured.
        ldx VAR_TIMER_NEXT_HI
        bne @measured           ; >255: nonsense value, fall back to measured
        ldx VAR_TIMER_NEXT_LO
        beq @one                ; 0 -> 1, as ScummVM clamps it
        cpx #DELTA_MAX+1
        bcc @min
        ldx #DELTA_MAX
@min:
        stx SCRIPT_DELAY_STEP
        cmp SCRIPT_DELAY_STEP   ; measured - delta
        bcs @done               ; measured >= delta -> keep the nominal tick
@measured:
        sta SCRIPT_DELAY_STEP   ; measured < delta -> never outrun wall clock
@done:
.if GAME_SCRIPT_TIMER_COUNT
        ; ---- VAR_TMR_1..3 += step (ScummVM scummLoop, v3+) ----
        ; Same nominal tick as the script delays, so a script that waits
        ; "until TMR_1 >= 180" waits as long as delay(180) would.  16-bit.
        ldx #(GAME_SCRIPT_TIMER_COUNT-1)*2
@tmr:   clc
        lda GAME_SCRIPT_TIMER_ADDR,x
        adc SCRIPT_DELAY_STEP
        sta GAME_SCRIPT_TIMER_ADDR,x
        bcc :+
        inc GAME_SCRIPT_TIMER_ADDR+1,x
:       dex
        dex
        bpl @tmr
.endif
        rts
@one:
        ldx #1
        bne @min                ; always (X = 1)

; ----------------------------------------------------------------------------
; u8 __fastcall__ frame_dec(u8 timer)
; Saturating "advance a duration timer by one loop pass": returns
; max(timer - _frame_elapsed, 0), preserving each call site's existing
; "reached 0 => fire" semantics.  Message timers only — script delays use
; SCRIPT_DELAY_STEP, see the header.  A call, not inlined C, because cc65
; spends ~30 bytes of MAIN per inlined site.
; ----------------------------------------------------------------------------
_frame_dec:
        sec
        sbc _frame_elapsed
        bcs @done
        lda #0                  ; borrow — clamp, never wrap
@done:
        ldx #0                  ; cc65 u8 return: high byte must be 0
        rts
