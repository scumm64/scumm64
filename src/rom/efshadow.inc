;; -------------------------------------------------------------------------
;; EasyFlash bank-shadow discipline
;;
;; $DE00 (bank) and $DE02 (mode) are WRITE-ONLY.  The SID music IRQ can fire
;; in windows where the cart is mapped, and its exit stub restores the
;; interrupted banking state from these two soft shadows.  They live in the
;; EasyFlash cartridge's own 256-byte RAM at $DF00 — always visible
;; regardless of $DE00/$DE02 banking and any $01 state that maps I/O
;; (every IRQ-enabled window does), untouched by the rom_copier sweep, the
;; mask copier, and every RAM save/restore path.
;;
;; THE RULES:
;;  1. Any code that writes $DE00/$DE02 while IRQs are (or may become)
;;     enabled must write the shadow FIRST, then the hardware register.
;;  2. Any CLI executed while the cart is mapped must be preceded by shadow
;;     writes describing the exact live state.
;;  3. SEI-covered blocks that end cart-off before their CLI are
;;     self-consistent and exempt (shadow already says mode=$04; bank is
;;     don't-care while the cart is off).
;;  4. Code running INSIDE the music IRQ (the LOWCODE stub + the bank-3
;;     driver's stream fetch) is exempt: it never updates the shadows, and
;;     its epilogue restores the hardware FROM them.
;;
;; Enforced by tools/checks/check_bank_shadow.py (site inventory; make runs it
;; before every cart build and fails on an unaudited writer); soak-tested by
;; the M1 assert-IRQ.  See also the "$DF00 EasyFlash RAM census" block in
;; rom/romcall.h.
;; -------------------------------------------------------------------------

EF_BANK_SHADOW = $DF00      ; last value written to $DE00
EF_MODE_SHADOW = $DF01      ; last value written to $DE02 ($04/$06/$07)
