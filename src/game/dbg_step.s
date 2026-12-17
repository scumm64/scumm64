; dbg_step.s — the replay step-gate, DEBUG_STEP builds only (linked by the
; Makefile when DEBUG_STEP=1).
; See docs/debugging.md "Replay step-gate"; tools/emulator/replay_play.py and
; replay_record.py resolve every exported name below from game.lbl.
;
; void dbg_step_frame(void) — once per main-loop pass:
;   1. cursor path: when the cursor moved since the last pass, append
;      {pass lo, pass hi, x lo, x hi, y} to the 128-entry ring dbg_cpath and
;      bump dbg_cpath_count (the recorder diffs it).
;   2. gate: 3 = arm fresh (reload the debounce, then armed); 1 = armed:
;        mode 1 (frame-indexed): park once (s16)(perf_loop_count - target) >= 0
;        mode 0 (settle): any outstanding work reloads dbg_step_count from
;          dbg_step_grace; park after that many consecutive settled passes.
;   3. dbg_step_park_tb = CIA1 TB every pass; parked (2): spin until the
;      replayer pokes the gate, then re-seed frame_last so the pacing clock
;      does not count the park.
; settled (from the C, with its history in git):
;   no message on screen -> VM_MSG_TYPE cleared (a stale mailbox);
;   a populated dialogue menu IS awaiting input -> settled;
;   ego walking / queued walk / actor speech up (type 2, actor < $80) -> not;
;   a queued sentence / room change / sentence-start ($19C1) -> not;
;   NOT gated on cutscenes (parking in a cutscene's gaps is required).
;
; Main loop only (never ROM-side, never an IRQ).  Code in CODE (MAIN): the
; debug build's HITAIL is the tighter region.

.export _dbg_step_frame
.export _dbg_step_gate, _dbg_step_grace, _dbg_step_count, _dbg_step_target
.export _dbg_step_mode, _dbg_step_park_tb, _dbg_room_loads
.export _dbg_cpath_count, _dbg_cpath, _dbg_cpath_end
.import _perf_loop_count, _frame_last, _walking
.importzp ptr1

CURSOR_X_ADDR     = $1BE4       ; int
CURSOR_Y_ADDR     = $1BE6       ; int (only the lo byte is recorded)
VM_MSG_TYPE       = $CF6B
VM_MSG_ACTOR      = $02D5
VM_PENDING_WALK   = $CF65
VM_PENDING_ROOM   = $CF60
VM_PENDING_SENTENCE = $CFE7
VM_SENTENCE_START_CMD = $19C1
SCUMM_VAR3        = $CC26       ; VAR_HAVE_MSG
DLG_MODE          = $02DA
DLG_COUNT         = $02DB
.include "game_limits.inc"
DBG_CPATH_N       = GAME_DBG_CPATH_N ; game.json limits.debug_cpath_n (default 64;
                                ; power of two, masked).  The replay tools read it
                                ; back from game.lbl: (_dbg_cpath_end - _dbg_cpath) / 5.
                                ; 128 until 2026-11-13; MI2 32 since 2026-12-05.
.if GAME_DBG_HIRAM
.segment "BSS"                  ; game.json limits.debug_bss_in_hiram (zerobss
.else                           ;   clears it, as the gate needs)
.segment "DBGBSS"
.endif
_dbg_step_gate:    .res 1       ; 0 free, 1 armed, 2 parked, 3 arm fresh
_dbg_step_grace:   .res 1       ; debounce LENGTH (replayer writes)
_dbg_step_count:   .res 1       ; the countdown
_dbg_step_target:  .res 2       ; frame-indexed park: perf_loop_count to stop at
_dbg_step_mode:    .res 1       ; 0 settle, 1 frame-indexed
_dbg_step_park_tb: .res 2       ; CIA1 TB lo/hi on the parking pass
_dbg_room_loads:   .res 1       ; bumped by game.c handle_room_change
_dbg_cpath_count:  .res 2
_dbg_cpath:        .res DBG_CPATH_N * 5
_dbg_cpath_end:                  ; ring end (label only: sizes the ring for the tools)
cpath_xy:          .res 4       ; last recorded cursor x, y

.segment "CODE"

_dbg_step_frame:
        ; ---- 1. cursor path ({x lo, x hi, y lo, y hi} contiguous at $1BE4)
        ldx #3
@cmp:   lda CURSOR_X_ADDR,x
        cmp cpath_xy,x
        bne @moved
        dex
        bpl @cmp
        bmi @gate               ; always
@moved: lda _dbg_cpath_count    ; ptr1 = dbg_cpath + (count & (N-1)) * 5
        and #DBG_CPATH_N-1
        sta ptr1
        ldy #0
        sty ptr1+1
        asl a
        rol ptr1+1
        asl a
        rol ptr1+1
        adc ptr1                ; C = 0: the last rol shifted out hi bit 7 (0)
        bcc :+
        inc ptr1+1
:       clc
        adc #<_dbg_cpath
        sta ptr1
        lda ptr1+1
        adc #>_dbg_cpath
        sta ptr1+1
        lda _perf_loop_count    ; Y = 0
        sta (ptr1),y
        iny
        lda _perf_loop_count+1
        sta (ptr1),y
        ldx #0
@rec:   lda CURSOR_X_ADDR,x     ; x lo, x hi, y lo (the record) + y hi (latch)
        sta cpath_xy,x
        iny
        cpy #5
        bcs :+
        sta (ptr1),y
:       inx
        cpx #4
        bne @rec
        inc _dbg_cpath_count
        bne @gate
        inc _dbg_cpath_count+1

@gate:  ; ---- 2. the gate
        lda _dbg_step_gate
        cmp #3
        bne :+
        lda _dbg_step_grace
        sta _dbg_step_count
        lda #1
        sta _dbg_step_gate
:       lda _dbg_step_gate
        cmp #1
        bne @tb
        lda _dbg_step_mode
        beq @settle
        sec                     ; frame-indexed: (s16)(loop - target) >= 0
        lda _perf_loop_count
        sbc _dbg_step_target
        lda _perf_loop_count+1
        sbc _dbg_step_target+1
        bpl @park
        jmp park
@settle:
        jsr settled
        bne @quiet
        lda _dbg_step_grace     ; work outstanding: reload the debounce
        sta _dbg_step_count
        jmp park
@quiet: lda _dbg_step_count
        beq @park
        dec _dbg_step_count
        jmp park
@park:  lda #2
        sta _dbg_step_gate
@tb:    jmp park

; The park and the settle test live in HICODE: the debug build's MAIN is the
; tighter region once DBGBSS (~0.35 KB) is in it.  Main loop only -> eligible.
; game.json limits.debug_gate_in_main keeps them in CODE instead, for a game
; whose debug state is in HIRAM and whose HITAIL is the tighter region (MI2).
.if GAME_DBG_GATE_MAIN
.segment "CODE"
.else
.segment "HICODE"
.endif

park:   ; ---- 3. TB latch every pass; park = spin, nothing else runs
        lda $DC06
        sta _dbg_step_park_tb
        lda $DC07
        sta _dbg_step_park_tb+1
        lda _dbg_step_gate
        cmp #2
        bne @out
        lda _frame_last         ; e = elapsed-so-far this pass
        sec
        sbc _dbg_step_park_tb
        tax
@spin:  lda _dbg_step_gate
        cmp #2
        beq @spin
        txa                     ; re-seed: the park is not pass time
        clc
        adc $DC06
        sta _frame_last
@out:   rts

; A != 0 (Z clear) = settled
settled:
        lda SCUMM_VAR3          ; no message up: the type byte says nothing
        bne :+
        sta VM_MSG_TYPE
:       lda DLG_MODE            ; a populated menu is awaiting input
        beq :+
        lda DLG_COUNT
        bne @yes
:       lda _walking
        ora VM_PENDING_WALK
        bne @no
        lda SCUMM_VAR3          ; actor speech (not a narrator, not $E0|c)
        beq :+
        lda VM_MSG_TYPE
        cmp #2
        bne :+
        lda VM_MSG_ACTOR
        bpl @no
:       lda VM_PENDING_SENTENCE ; accepted work not yet carried out
        ora VM_PENDING_ROOM
        ora VM_SENTENCE_START_CMD
        bne @no
@yes:   lda #1
        rts
@no:    lda #0
        rts
