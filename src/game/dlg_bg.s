; dlg_bg.s — fullscreen dialogue background: park / repaint / hand back.
;
; Hand ASM to save MAIN space.  These are four tiny
; flag-shuffling routines whose whole job is one comparison, and cc65 compiled
; that comparison — `dlg_bg_saved == (u8)(current_room + 1)` — as a SIXTEEN-BIT
; compare through the software stack:
;
;       lda $19A5 / jsr pusha0 / lda _current_room / clc / adc #$01
;       jsr tosicmp0 / beq ...
;
; i.e. two runtime calls and a stack round-trip, emitted three times.  Here it
; is `sbc #1 / cmp _current_room`, and dlg_bg_save + dlg_bg_repaint collapse
; into ONE entry (dlg_bg_take) because they differed only in which branch of
; that same test they took.
;
; See dialogue.h dlg_bg_saved.
;
; cc65 ABI: all void(void); A/X/Y are free.  The region calls take cy in A.

.export _dlg_bg_take
.export _dlg_bg_restore
.export _dlg_clear_area
.import _dlg_bg_save_region, _dlg_bg_restore_region
.import _current_room, _room_fullscreen
.import _wide_mask_slice_off, _mask_buf_valid, _bmptext_restored_flag
.import _ui_clear_area

; UI_SENTENCE_ROW (game/ui.h) — the top of the parked span.  Layout 1 of
; gfx/bmptext_save_region.s covers seven rows from here, 18-24.
DLG_BG_CY     = 18
; dialogue.h dlg_bg_saved — current_room+1 while parked, 0 otherwise.
DLG_BG_SAVED  = $19A5

.segment "CODE"

; ---------------------------------------------------------------------------
; void dlg_bg_take(void)
; Park rows 18-24 on the first call of a menu; on every later call repaint them
; from that copy, which is how a re-render erases the previous render's glyphs
; with the room image instead of a black fill.  One entry, because "is this
; room's artwork already parked?" is the same question either way.
; ---------------------------------------------------------------------------
_dlg_bg_take:
        lda     DLG_BG_SAVED
        beq     @park                   ; nothing parked
        sec
        sbc     #1                      ; parked room id
        cmp     _current_room
        bne     @park                   ; parked, but for a room we have left
        lda     #DLG_BG_CY              ; already ours -> repaint from the copy
        jmp     _dlg_bg_restore_region
@park:
        lda     _current_room
        clc
        adc     #1
        sta     DLG_BG_SAVED
        ; Same bookkeeping bmptext_save() has always done: the copy about to be
        ; taken lands on top of the z-mask that shares $C000.
        lda     #$FF
        sta     _wide_mask_slice_off
        lda     #0
        sta     _mask_buf_valid
        lda     #DLG_BG_CY
        jmp     _dlg_bg_save_region

; ---------------------------------------------------------------------------
; void dlg_bg_restore(void)
; Hand the artwork back and give the buffer up.  Leaves $C000 holding neither a
; text background nor the z-mask — the caller decides who reloads it.
; ---------------------------------------------------------------------------
_dlg_bg_restore:
        lda     DLG_BG_SAVED
        beq     @out
        ldx     #0
        stx     DLG_BG_SAVED
        sec
        sbc     #1
        cmp     _current_room
        bne     @out                    ; room changed under an open menu: the
                                        ; view is already replaced, so drop the
                                        ; parked rows rather than spray them
        lda     #DLG_BG_CY
        jmp     _dlg_bg_restore_region
@out:
        rts

; ---------------------------------------------------------------------------
; void dlg_clear_area(void)
; Dialogue teardown.  A fullscreen room has no UI strip to blank — blanking
; there would erase the bottom quarter of the artwork with no way back.
; ---------------------------------------------------------------------------
_dlg_clear_area:
        lda     _room_fullscreen
        bne     @fs
        ; A room with a verb strip never parks a background, so anything left in
        ; the flag belongs to a room we have left.  Drop it (A is 0 here).
        sta     DLG_BG_SAVED
        jmp     _ui_clear_area
@fs:
        lda     DLG_BG_SAVED
        beq     @out
        jsr     _dlg_bg_restore
        ; Borrow bmptext's signal so the main loop reloads the z-mask we
        ; displaced.  bmptext_save()'s own interlock deliberately does NOT come
        ; through here: it is about to overwrite $C000 itself, and an
        ; intervening mask reload would land on top of its save.
        lda     #1
        sta     _bmptext_restored_flag
@out:
        rts
