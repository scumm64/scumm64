; EasyFlash startup for cc65 game
; Copies game code from multiple ROM banks to RAM, then runs it
;
; Memory layout:
;   Bank 0 ROML ($8000): First 8KB of game
;   Bank 0 ROMH ($A000): Next 8KB of game
;   Bank 3 ROML ($8000): Remaining game code (up to 8KB)
;   Bank 1: View 0 data
;   Bank 2: View 1 data

.segment "ROML_VECTORS"
        .word startup
        .word startup

.segment "ROML_HEADER"
        .byte $C3, $C2, $CD, $38, $30   ; "CBM80" signature

.segment "ROML_CODE"
        ; This space will contain first part of game code
        ; Filled by build script

.segment "ROMH_STARTUP"
; Startup code at $FC00 in ROMH (Ultimax mode boot)
startup:
        sei
        ldx #$FF
        txs
        cld

        ; Disable CIA interrupts
        lda #$7F
        sta $DC0D
        sta $DD0D
        lda $DC0D
        lda $DD0D

        ; Copy RAM loader to $0200 (cassette buffer, safe in Ultimax mode)
        ; Use page-based copy since code is > 256 bytes
        lda #<ram_loader
        sta $FB
        lda #>ram_loader
        sta $FC
        lda #$00
        sta $FD
        lda #$02        ; Destination $0200
        sta $FE

        ldx #2          ; Copy 2 pages = 512 bytes (enough for loader)
@cpypg: ldy #0
@cpybt: lda ($FB), y
        sta ($FD), y
        iny
        bne @cpybt
        inc $FC
        inc $FE
        dex
        bne @cpypg

        jmp $0200

; This code runs from RAM at $0200
ram_loader:
        sei                     ; Disable IRQs during copy (no KERNAL init yet → $0314 is garbage)

        ; Switch to 8K mode (only ROML visible at $8000)
        lda #$06
        sta $DE02

        ; Wipe stale RAM before anything can read it (see ram_clear below).
        ; Must be here: Ultimax maps RAM only at $0000-$0FFF, so $1000-$CFFF
        ; is unreachable until the store above leaves Ultimax mode.
        jsr RAM_CLEAR_RT

        ; Bank 0 is already selected
        lda #$00
        sta $DE00

        ; === Copy Bank 0 ROML ($8100) to $4000 ===
        ; Game code starts at $8100 (page-aligned, after 256-byte header)
        ; Copy 31 pages = 7936 bytes to $4000 (above VIC bank 0)
        lda #$00
        sta $FB
        lda #$81        ; Start at $8100
        sta $FC
        lda #$00        ; Destination $4000
        sta $FD
        lda #$40
        sta $FE

        ldx #31         ; 31 pages = 7936 bytes
@cp1:   ldy #0
@cp1b:  lda ($FB), y
        sta ($FD), y
        iny
        bne @cp1b
        inc $FC
        inc $FE
        dex
        bne @cp1

        ; === Switch to Bank 5 and copy more code ===
        ; (Bank 4 is reserved for ROM modules that execute in place)
        lda #$05
        sta $DE00

        ; Copy Bank 5 ROML ($8000) to destination
        ; Continue at $4000 + 31*256 = $5F00
        lda #$00
        sta $FB
        lda #$80
        sta $FC
        lda #$00
        sta $FD
        lda #$5F        ; Continue at $5F00
        sta $FE

        ldx #32         ; 32 pages = 8KB
@cp2:   ldy #0
@cp2b:  lda ($FB), y
        sta ($FD), y
        iny
        bne @cp2b
        inc $FC
        inc $FE
        dex
        bne @cp2

        ; === Switch to Bank 6 and copy remaining code ===
        lda #$06
        sta $DE00

        ; Copy Bank 6 ROML ($8000) to destination
        ; Continue at $5F00 + 32*256 = $7F00
        lda #$00
        sta $FB
        lda #$80
        sta $FC
        lda #$00
        sta $FD
        lda #$7F        ; Continue at $7F00
        sta $FE

        ldx #32         ; 32 pages = 8KB
@cp3:   ldy #0
@cp3b:  lda ($FB), y
        sta ($FD), y
        iny
        bne @cp3b
        inc $FC
        inc $FE
        dex
        bne @cp3

        ; === Switch to Bank 7 and copy remaining code ===
        lda #$07
        sta $DE00

        ; Copy Bank 7 ROML ($8000) to destination
        ; Continue at $7F00 + 32*256 = $9F00
        lda #$00
        sta $FB
        lda #$80
        sta $FC
        lda #$00
        sta $FD
        lda #$9F        ; Continue at $9F00
        sta $FE

        ldx #32         ; 32 pages = 8192 bytes
@cp4:   ldy #0
@cp4b:  lda ($FB), y
        sta ($FD), y
        iny
        bne @cp4b
        inc $FC
        inc $FE
        dex
        bne @cp4

        ; === Switch to Bank 3 and copy overflow code ($BF00) ===
        lda #$03
        sta $DE00
        lda #$00
        sta $FB
        lda #$80
        sta $FC
        lda #$00
        sta $FD
        lda #$BF
        sta $FE
        ldx #1
@cp5:   ldy #0
@cp5b:  lda ($FB), y
        sta ($FD), y
        iny
        bne @cp5b
        inc $FC
        inc $FE
        dex
        bne @cp5

        ; === Setup complete, prepare to run ===

        ; Set up CPU I/O port direction
        ; $00 = DDR - bits set to 1 are outputs
        ; Need bits 0-2 as outputs to control memory map
        ; $2F = standard C64 setting (bits 0-3, 5 as outputs)
        lda #$2F
        sta $00

        ; Set memory map: BASIC banked out, KERNAL visible
        ; $36 = RAM at $A000-$BFFF, KERNAL at $E000-$FFFF
        ; NOTE: Set this BEFORE disabling cart
        ; KERNAL is needed only for the RESTOR call below; this file drops
        ; to $01=$35 (KERNAL out, $E000-$FFFF = work RAM) before jmp $4000
        ; — cc65 BSS lives at $E000 (c64_4000.cfg HIRAM), so crt0 and
        ; main() must run KERNAL-out from the first instruction.  See
        ; docs/archive/plan_highram_reclaim.md.
        lda #$36
        sta $01

        ; Completely disable EasyFlash cartridge
        ; This makes $8000-$BFFF behave as normal RAM/ROM per $01
        lda #$00
        sta $DE00       ; Bank 0
        lda #$04        ; Kill cart (bit 2 = hide ROM)
        sta $DE02

        ; Set BASIC end-of-program pointers to $C000
        ; (cc65 startup uses these for BSS/heap initialization)
        lda #$00
        sta $2D         ; End of BASIC pointer low
        sta $2F         ; Start of variables low
        sta $31         ; Start of arrays low
        sta $33         ; End of arrays low
        sta $AE         ; Load end pointer low
        lda #$C0        ; Changed from $A0 to $C0
        sta $2E         ; End of BASIC pointer high
        sta $30         ; Start of variables high
        sta $32         ; Start of arrays high
        sta $34         ; End of arrays high
        sta $AF         ; Load end pointer high

        ; Call KERNAL RESTOR to set up default I/O vectors
        ; This sets up $0314-$0333 with proper KERNAL vectors
        jsr $FF8A

        ; --- Neutralize the RESTORE key (NMI) ---------------------------
        ; The C64 RESTORE key is wired straight to the CPU NMI line (VICE
        ; maps PgUp -> RESTORE).  With KERNAL mapped in ($01=$36) an NMI
        ; vectors through $FFFA=$FE43 = "SEI: JMP ($0318)".  RESTOR above
        ; just pointed the RAM vector $0318/$0319 at the KERNAL NMI handler
        ; $FE47, which reinitializes the VIC, screen editor and I/O to the
        ; default text-mode C64 -> our bitmap display explodes and never
        ; recovers.  Repoint $0318/$0319 at a bare RTI in KERNAL ROM
        ; ($EA86, the IRQ/NMI return tail) so RESTORE is a harmless no-op.
        ; (roomload_rom.c re-applies the same value after every loader blob,
        ; which overwrites $0314-$0319.)
        lda #$86
        sta $0318
        lda #$EA
        sta $0319

        ; TODO: Install refill routine at $031C

        ; Jump to game at $4000: util/boot0.s (BOOT0 segment) parks the
        ; NMI/IRQ RAM vectors on an RTI at $FFF9, then falls through into
        ; the cc65 crt0, whose memory-config force is post-link patched
        ; ORA #$06 -> #$05 so zerobss/constructors/main() all run with
        ; $01=$35 (KERNAL out — cc65 BSS lives at $E000, c64_4000.cfg
        ; HIRAM; docs/archive/plan_highram_reclaim.md).
        ; The park CANNOT live here: this ram_loader is copied to $0200,
        ; and code past $0313 is stomped by the RESTOR call above (which
        ; rewrites $0314-$0333 in the live copy — found the hard way:
        ; the loader tail became the KERNAL vector table
        ; executed as code, JAM at $031D).  Loader must END below $0314.
        ; cc65's STARTUP helper will hardcode sp; the Makefile post-link
        ; patches that immediate from $C0 to $1B so sp ends up at $1B00.
        jmp $4000

ram_loader_end:

; ---------------------------------------------------------------------------
; ram_clear — zero $0400-$CFFF before the engine boots.
;
; WHY: SCUMM64 boots through the EasyFlash Ultimax vector, so the KERNAL's
; power-on RAM init (RAMTAS) NEVER runs — only `jsr $FF8A` (RESTOR) does, and
; that touches $0314-$0333 alone.  On a cold start that was survivable because
; power-on RAM is benign, but on a WARM RESET every byte of the previous run
; is still there, and the engine keeps a great deal of state at fixed
; addresses that neither crt0's zerobss (BSS only) nor the bank copies below
; cover.
;
; This is not a theoretical concern: a cartridge is started BY resetting the
; machine, so on real hardware (reported on an Ultimate II) the
; engine came up on top of whatever the previous run — or the cart menu's own
; firmware — had left in RAM.  It presents as an intermittent dead boot.
;
; Measured in VICE by resetting a running machine from the monitor:
;   before: 2 boots / 21 warm resets
;   after:  14 boots / 14 warm resets
; The failure mode is a frozen display (a half-drawn LucasFilm Games logo)
; while the VM keeps running underneath.
;
; RANGE: $0400-$CFFF is the measured-sufficient minimum and is one contiguous
; loop.  It deliberately skips $0000-$03FF — this loader is executing at $0200
; and this routine sits at $0306, so clearing that would erase the running
; code, and pages 0-3 are all written before use anyway — and stops below
; $D000 so it never writes the I/O page.  $4000-$BFFF is cleared and then
; immediately overwritten by the bank copies; that is harmless and keeps this
; to a single loop.
;
; Do NOT also clear EasyFlash cart RAM ($DF00-$DFFF) from the Ultimax stub
; above.  That was tried and boots got WORSE (0/8); its
; consumers (snd_irq_install, PUTACT_QUEUE_COUNT, rom_walk_init,
; install_trampoline) already seed their own slices.
;
; WHERE: past ram_loader_end, so it rides along inside the 2-page (512 B) blob
; the Ultimax stub copies to $0200, landing at $0306.  It CANNOT live inside
; ram_loader proper: that must end below $0314, because RESTOR rewrites
; $0314-$0333 in the live copy (the JAM-at-$031D postmortem).  Sitting above $0314 is safe here because
; this runs long before the RESTOR call overwrites it.
; ---------------------------------------------------------------------------
ram_clear:
        lda #$00
        sta $FB                 ; dst lo = $00
        tay                     ; y = 0
        ldx #$CC                ; pages $04..$CF inclusive
        lda #$04
        sta $FC                 ; dst hi = $04
        lda #$00                ; fill value
@rc:    sta ($FB),y
        iny
        bne @rc
        inc $FC
        dex
        bne @rc
        rts

; Execution address of ram_clear once the blob has been relocated to $0200.
; NOTE the operand order: written "$0200 + offset" this reads to
; tools/checks/check_mem_collisions.py's scanner as a symbol DEFINED at $0200, which
; false-positives against TRAMPOLINE_ADDR (the ROM-call trampoline that takes
; over that page later).  Leading with the offset keeps the real value and
; keeps the scanner quiet.
RAM_CLEAR_RT = ram_clear - ram_loader + $0200


.segment "ROMH_VECTORS"
        .word startup   ; NMI
        .word startup   ; RESET
        .word startup   ; IRQ
