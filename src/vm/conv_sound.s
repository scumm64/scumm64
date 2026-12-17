;; -------------------------------------------------------------------------
;; vm/conv_sound.s — Bank-18 bodies for the sound opcodes ($1C / $3F).
;; (Dispatch ABI per vm/conv_vmops.c header.)
;;
;; vm_rom.c only FETCHes the three operand bytes into SND_P1-P3 (Bank 17 is
;; byte-for-byte full) and trampolines here via $1D00 (the Bank-17→18 stub) with FUNC_ID $5A/$5B;
;; the var-form resolve happens HERE — for a plain global (the only form
;; the converter emits, idx <= 255) Var[idx] is a fixed-RAM read at
;; $CC20 + 2*idx.  Both bodies touch only fixed RAM + EasyFlash RAM
;; ($DFxx, visible in every cart mode) — no Bank-17 calls.  Written in asm
;; because Bank 18 is nearly full too (the C versions overflowed it 143 B).
;;
;; Command ring protocol (snd_state.inc): 4 x 3-byte entries at $DFF0;
;; single writer (here / boot) bumps HEAD only after the entry bytes are in
;; place, single reader (the driver's pump, IRQ/SEI'd context) owns TAIL.
;; -------------------------------------------------------------------------

.include "game_limits.inc"      ; GS_SOUND_RESULT_ADDR, GAME_AUDIO_IMUSE
.if GAME_AUDIO_IMUSE
FMTC = 1
.endif
.include "../snd/snd_state.inc"

.export _conv_vm_sound_cmd_impl
.export _conv_vm_sound_query_impl

;; staged operands (comm bytes, see conv_vmops.c census)
SND_P1           = $03B4        ; subop/flags byte
SND_P2           = $03B5        ; id_lo, or global var idx (bit 7 of P1)
SND_P3           = $03B6        ; id_hi (immediate form)

GLOBALS_BASE     = $CC20        ; Var[n] 16-bit lo/hi pairs
VM_GLOBAL_VAL_LO = $CF5B        ; query result out (caller eval-pushes)
VM_GLOBAL_VAL_HI = $CF5C
VAR14_LO         = $CC3C        ; VAR_MUSIC_TIMER = Var[14]
VAR14_HI         = $CC3D

.segment "CODE"

;; ---- conv_snd_resolve -------------------------------------------------
;; Normalize the id operand: if SND_P1 bit 7, SND_P2 is a global var index
;; — rewrite SND_P2/P3 with Var[idx] so both bodies read one place.
;; 2*idx spans two pages; asl's carry picks the page base.
conv_snd_resolve:
        lda     SND_P1
        bpl     @done               ; immediate: P2/P3 already the id
        lda     SND_P2
        asl     a
        tax
        bcs     @hi
        lda     GLOBALS_BASE,x
        sta     SND_P2
        lda     GLOBALS_BASE+1,x
        sta     SND_P3
        rts
@hi:
        lda     GLOBALS_BASE+256,x
        sta     SND_P2
        lda     GLOBALS_BASE+257,x
        sta     SND_P3
@done:
        rts

;; ---- $1C body: push (cmd, id) into the SID driver's command ring --------
;; The driver pump consumes within one tick; ids the sound table doesn't
;; know are ignored driver-side (SFX stay inert until M3) — the engine
;; never names a sound id.  startSound additionally resets VAR_MUSIC_TIMER
;; (ScummVM o5_startSound; SC_149 relies on this between intro phases).
;; Ring full: drop + count (spinning is forbidden — the VM runs under SEI,
;; the IRQ can't drain).  The 4-entry ring holds THREE commands per tick.
;;
;; stopSound(id) with a startSound(id) still waiting in the ring rewrites
;; that entry into the stop IN PLACE instead of pushing: ScummVM's
;; Sound::stopSound clears the id from _soundQue too, so a start that is
;; stopped before the pump ever sees it plays nothing — and the slot is
;; not spent.  Found with MI1's last recipe ingredient: the pot handler's
;; startSound(31) is followed, nested in the same tick, by SC_105's
;; stopSound(66); stopSound(31); startSound(28) — four pushes, and the
;; explosion (the fourth) was the one dropped.
_conv_vm_sound_cmd_impl:
        jsr     conv_snd_resolve
        lda     SND_P1
        and     #$07
        cmp     #SND_CMD_STOP
        bne     @push
        ldy     SND_MBOX_TAIL       ; Y = entry index, X = 3*Y
        tya
        asl     a
        adc     SND_MBOX_TAIL       ; (asl of 0-3 leaves carry clear)
        tax
@cancel_scan:
        cpy     SND_MBOX_HEAD
        beq     @push               ; no pending start of this id
        lda     SND_MBOX,x
        bne     @cancel_next        ; not a START (SND_CMD_START = 0)
        lda     SND_MBOX+1,x
        cmp     SND_P2
        bne     @cancel_next
        lda     SND_MBOX+2,x
        cmp     SND_P3
        bne     @cancel_next
        lda     #SND_CMD_STOP
        sta     SND_MBOX,x          ; start -> stop, same id, same slot
        rts                         ; a stop never touches Var[14]
@cancel_next:
        iny
        tya
        and     #3
        tay
        inx
        inx
        inx
        cpx     #12
        bne     @cancel_scan
        ldx     #0
        beq     @cancel_scan        ; always
@push:
        lda     SND_MBOX_HEAD
        clc
        adc     #1
        and     #3
        cmp     SND_MBOX_TAIL
        beq     @full
        pha                         ; next head, published below
        lda     SND_MBOX_HEAD
        asl     a
        adc     SND_MBOX_HEAD       ; 3*head (asl of 0-3 leaves carry clear)
        tax
        lda     SND_P1
        and     #$07
        sta     SND_MBOX,x
        lda     SND_P2
        sta     SND_MBOX+1,x
        lda     SND_P3
        sta     SND_MBOX+2,x
        pla
        sta     SND_MBOX_HEAD       ; entry bytes in place -> publish
        jmp     @timer
@full:
        inc     SND_DIAG
@timer:
        lda     SND_P1
        and     #$07
        bne     @done               ; only startSound (cmd 0) resets Var[14]
        lda     #0
        sta     VAR14_LO
        sta     VAR14_HI
@done:
        rts

;; ---- $3F body: isSoundRunning(id) -> VM_GLOBAL_VAL (0/1) ----------------
;; Checks the driver's engine-facing status block AND pending SND_STARTs
;; still in the ring, so startSound(X); while (isSoundRunning(X)) breakHere
;; can never fall through in the <=1-tick window before the pump drains the
;; mailbox (ScummVM: queued sounds report as running).  The caller pushes
;; VM_GLOBAL_VAL to the eval stack.
_conv_vm_sound_query_impl:
        jsr     conv_snd_resolve
.if GAME_AUDIO_IMUSE
        lda     SND_P3
        bne     @try_sfx            ; ids on an iMUSE cart are bytes
        lda     SND_P2
        beq     @try_sfx            ; 0 is a free slot, never a song
        cmp     fc_id
        beq     @yes
        cmp     fc_id+1
        beq     @yes
.else
        lda     snd_music_run
        beq     @try_sfx
        lda     snd_music_id_lo
        cmp     SND_P2
        bne     @try_sfx
        lda     snd_music_id_hi
        cmp     SND_P3
        beq     @yes
.endif
@try_sfx:
        lda     snd_sfx_run
        beq     @scan
        lda     snd_sfx_id_lo
        cmp     SND_P2
        bne     @scan
        lda     snd_sfx_id_hi
        cmp     SND_P3
        beq     @yes
@scan:
        ldy     SND_MBOX_TAIL       ; walk tail..head for a pending START
@sloop:
        cpy     SND_MBOX_HEAD
        beq     @no
        ldx     mbx3,y
        lda     SND_MBOX,x
        bne     @snext              ; cmd != SND_CMD_START
        lda     SND_MBOX+1,x
        cmp     SND_P2
        bne     @snext
        lda     SND_MBOX+2,x
        cmp     SND_P3
        beq     @yes
@snext:
        iny
        tya
        and     #3
        tay
        jmp     @sloop
@no:
        lda     #0
        beq     @store              ; always (A = 0)
@yes:
        lda     #1
@store:
        sta     VM_GLOBAL_VAL_LO
        lda     #0
        sta     VM_GLOBAL_VAL_HI
        rts

.segment "RODATA"
mbx3:   .byte   0, 3, 6, 9          ; ring index -> entry byte offset

;; ---- $BB body: soundKludge stub -----------------------------------------
;; [args] OP_SOUND_KLUDGE n.  Pops the
;; n args and answers the iMUSE queries in VAR_SOUNDRESULT:
;;     [13, id]      get_sound_status -> same answer as isSoundRunning
;;     [256, ..]     get_param        -> 0
;;     [279, ..]     query_queue      -> 0
;; Every other command, the [-1] flush included, is popped and ignored until
;; the real driver takes over this body.  ScummVM stores the result at the
;; flush; storing it here needs no pending byte, and scripts only read it
;; after the flush.  No game ids: 13/256/279 are iMUSE's own command numbers.
;;
;; On an iMUSE cart the body also takes the commands the Format C player knows.  Their
;; opcodes in fc_cmd are the low bytes of iMUSE's numbers: 263 jump -> 7, 268 set hook
;; -> 12, 269 fade -> 13, 270 trigger -> 14, 271 enqueue -> 15, 272 clear -> 16, 262 speed
;; -> 6.  What touches the SID or a song's state goes through the ring, as a stop does; the
;; queue is the VM's until the IRQ runs.  The converter has already made a fade's time a
;; release nibble ([269, id, nibble]).  8, 9 and 11 are OP_SOUND_CMD.
.if GS_SOUND_RESULT_ADDR
.segment "CODE"
.export _conv_vm_sound_kludge_impl

STACK_PTR        = $CF30
EVAL_STACK_BASE  = $40AC        ; args[0] is the deepest of the n

_conv_vm_sound_kludge_impl:
        lda     STACK_PTR
        sec
        sbc     SND_P1
        bcs     @popped
        lda     #0              ; underflow: same contract as vm_eval_pop
@popped:
        sta     STACK_PTR
        asl     a
        tax
        lda     EVAL_STACK_BASE,x
        ldy     EVAL_STACK_BASE+1,x
        beq     @param0
        dey
        bne     @ignored        ; command page above 1
        tay
.if GAME_AUDIO_IMUSE
        beq     @get_param      ; 256
        cpy     #23
        beq     @query_queue    ; 279
        jmp     fc_vm_command   ; X = args[0]'s offset, A = its low byte
.else
        beq     @zero           ; 256 get_param
        cpy     #23
        beq     @zero           ; 279 query_queue
.endif
@ignored:
        rts
@param0:
        cmp     #13
        bne     @ignored
        lda     EVAL_STACK_BASE+2,x
        sta     SND_P2
        lda     EVAL_STACK_BASE+3,x
        sta     SND_P3
        lda     #0
        sta     SND_P1          ; id is an immediate here
        jsr     _conv_vm_sound_query_impl
        lda     VM_GLOBAL_VAL_LO
        ldx     VM_GLOBAL_VAL_HI
        jmp     @store
@zero:
        lda     #0
        tax
@store:
        sta     GS_SOUND_RESULT_ADDR
        stx     GS_SOUND_RESULT_ADDR+1
        rts
.if GAME_AUDIO_IMUSE
@query_queue:
        lda     fc_triggers
        ldx     #0
        jmp     @store
;; [256, id, param]: the beat, or -1 if the song is not playing, which the scripts that
;; wait on a beat take as "go on"; the jump hook; anything else 0.
@get_param:
        lda     EVAL_STACK_BASE+4,x
        ldy     EVAL_STACK_BASE+2,x
        ldx     #1
        cpy     fc_id+1
        beq     :+
        dex
        cpy     fc_id
        beq     :+
        ldx     #$FF            ; not playing
:       cmp     #18
        beq     @hook
        cmp     #7
        bne     @zero
        txa
        bmi     @no_song
        lda     fc_beat,x
        ldx     #0
        jmp     @store
@no_song:
        lda     #$FF
        tax
        jmp     @store
@hook:  txa
        bmi     @zero
        lda     fc_hook0,x
        ldx     #0
        jmp     @store
;; A = the command's page-1 number, X = args[0]'s offset.  The args' low bytes become
;; fc_cmd, and the last one's high byte follows, for a jump's tick.
fc_vm_command:
        lda     SND_P1
        cmp     #7
        bcs     @out            ; more than a queued jump needs
        ldy     #0
@copy:  lda     EVAL_STACK_BASE,x
        sta     fc_cmd,y
        lda     EVAL_STACK_BASE+1,x
        inx
        inx
        iny
        cpy     SND_P1
        bcc     @copy
        sta     fc_cmd,y
        lda     fc_cmd
        cmp     #FC_ENQUEUE
        bne     :+
        lda     fc_cmd+1
        cmp     #$FF            ; [271, -1]
        beq     fc_c_close
        jmp     fc_c_enqueue
:       cmp     #FC_CLEAR
        beq     fc_c_clear
        cmp     #14             ; trigger
        bne     :+
        jmp     fc_c_trigger
:       ldx     fc_cmd+1
        stx     SND_P2
        ldx     fc_cmd+2
        cmp     #13             ; fade: [13, id, nibble]
        bne     :+
        lda     #SND_CMD_FADE
        bne     @ring
:       cmp     #6              ; speed: [6, id, speed]
        bne     :+
        lda     #SND_CMD_SPEED
        bne     @ring
:       cmp     #12             ; jump hook: [12, id, 0, value]
        bne     :+
        ldx     fc_cmd+3
        lda     #SND_CMD_HOOK
        bne     @ring
:       cmp     #7              ; jump: [7, id, track, beat, tick lo, tick hi]
        bne     @out
        ldy     #4
:       lda     fc_cmd+1,y
        sta     fc_jump,y
        dey
        bpl     :-
        lda     #SND_CMD_JUMP
@ring:  stx     SND_P3
        sta     SND_P1
        jmp     _conv_vm_sound_cmd_impl
@out:   rts

FC_TRIGGER = 14
.include "../snd/fmtc_queue.s"
.endif
.endif
