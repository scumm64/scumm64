# EasyFlash Programming (Hard-Won Knowledge)

## Control Register ($DE02) Values
```
$04 = Cartridge ROM OFF  ← WRONG for 16K mode! Common mistake!
$05 = Ultimax Mode
$06 = 8KB cart mode (ROML only at $8000-$9FFF)
$07 = 16KB cart mode (ROML at $8000-$9FFF, ROMH at $A000-$BFFF) ← USE THIS
```

## Bank Register ($DE00)
- Write bank number 0-63 to select active bank
- Each bank has 8KB ROML + 8KB ROMH = 16KB total

## Startup Sequence (Ultimax Mode)
1. EasyFlash always starts in Ultimax mode
2. Reset vector at $FFFC in ROMH points to startup code at $FC00
3. Startup code runs from ROMH ($E000-$FFFF region in Ultimax)
4. **CRITICAL**: Must copy code to RAM before switching cart modes!

## RAM Code Execution Pattern
```asm
startup:
        sei
        ldx #$FF
        txs
        cld

        ; Disable CIA interrupts BEFORE mode switch
        lda #$7F
        sta $DC0D       ; Disable CIA1 (IRQ source)
        sta $DD0D       ; Disable CIA2 (NMI source!)
        lda $DC0D       ; Acknowledge pending
        lda $DD0D

        ; Copy code to RAM
        ldx #0
@copy:  lda ram_code, x
        sta $0200, x
        inx
        cpx #ram_code_end - ram_code
        bne @copy
        jmp $0200

ram_code:
        ; Now safe to switch modes
        lda #$07        ; 16K mode
        sta $DE02
        lda #$01        ; Bank 1
        sta $DE00
        ; ... rest of code ...
ram_code_end:
```

## Critical Gotchas

1. **RAM code size limit**: Simple copy loop uses CPX, so code must be < 256 bytes

2. **NO JSR/JMP to ROM after copy**: Addresses aren't relocated! Use only branches or inline code

3. **CIA2 controls NMI**: Even with SEI, NMI fires. Disable CIA2 with $7F to $DD0D

4. **Always acknowledge interrupts**: Read $DC0D and $DD0D after disabling

5. **Branch offset calculation in inline machine code**: When hand-assembling BNE/BEQ/etc in C byte arrays, the offset is calculated from the address AFTER the branch instruction (PC+2), not from the branch itself. Example:
   ```c
   // WRONG: -15 ($F1) for a 16-byte backward jump
   // RIGHT: -16 ($F0) for a 16-byte backward jump

   // If branch at offset $2A needs to jump to $1C:
   // After branch instruction: $2C
   // Offset = target - after = $1C - $2C = -16 = $F0

   0xD0, 0xF0,  // BNE -16 (jumps back 16 bytes from PC+2)
   ```
   Off-by-one errors here cause crashes that are extremely hard to debug - the CPU jumps to wrong addresses and executes garbage.

6. **Must set $01 = $37 for direct ROM access**: When accessing EasyFlash ROM directly from C code (not through the romcall trampoline), you must set the CPU port to `$01 = $37` (LORAM=1) for ROML to be visible at `$8000-$9FFF`. Without this, the cart control registers ($DE00/$DE02) will respond, but the ROM data won't be accessible - you'll read uninitialized RAM instead.
   ```c
   static const u8 rom_copier[] = {
       // REQUIRED: Save $01 and set LORAM=1
       0xA5, 0x01,             // LDA $01
       0x48,                   // PHA
       0xA9, 0x37,             // LDA #$37 (LORAM=1)
       0x85, 0x01,             // STA $01

       // Now enable cart and access ROM
       0xA9, 0x01,             // LDA #bank
       0x8D, 0x00, 0xDE,       // STA $DE00
       0xA9, 0x06,             // LDA #$06 (8K mode)
       0x8D, 0x02, 0xDE,       // STA $DE02
       // ... copy from ROM ($8000-$9FFF) ...

       // Disable cart and restore $01
       0xA9, 0x04,             // LDA #$04
       0x8D, 0x02, 0xDE,       // STA $DE02
       0x68,                   // PLA
       0x85, 0x01,             // STA $01
       0x60                    // RTS
   };
   ```
   The romcall trampoline at $0200 does this automatically, but any custom ROM access code must handle it manually.

7. **ROMH shadows $A000 in 16K mode**: In 16K cart mode ($DE02=0x07), ROMH appears at $A000-$BFFF and takes priority over BOTH BASIC ROM and RAM. Clearing bit 0 of $01 (to bank out BASIC) does NOT reveal RAM - you still see ROMH! To use $A000-$BFFF as RAM for buffers/decompression:
   ```c
   // Switch to 8K mode (ROML only, ROMH disabled)
   eflash.control = 0x06;
   // NOW bank out BASIC to reveal RAM
   POKE(0x01, PEEK(0x01) & 0xFE);
   // $A000-$BFFF is now RAM
   // ... do work ...
   // Restore
   POKE(0x01, old_memmap);
   eflash.control = 0x07;  // Back to 16K mode
   ```

## VIC-II Bitmap Mode Setup
```asm
; VIC bank 0 ($0000-$3FFF) - preserves CIA2 other bits
lda $DD00
and #$FC
ora #$03
sta $DD00

; Bitmap multicolor mode
lda #$3B        ; $D011: bitmap mode (bit 5), screen on, 25 rows
sta $D011
lda #$18        ; $D016: multicolor (bit 4), 40 columns
sta $D016
lda #$18        ; $D018: screen at $0400, bitmap at $2000
sta $D018
```

## View Data Format (from converter)
```
Offset 0:      bitmap  - 5760 bytes (40x18 chars × 8 bytes/char)
Offset 5760:   screen  - 720 bytes  (color pairs per cell)
Offset 6480:   color   - 720 bytes  (color RAM values)
Offset 7200:   bgcolor - 1 byte
Total: 7201 bytes per view
```

## Building EasyFlash CRT
```bash
# 1. Assemble (creates ef_roml.bin and ef_romh.bin per linker config)
ca65 -o program.o program.s
ld65 -C ef_fc00.cfg -o program.bin program.o

# 2. Create 1MB binary with bank layout
dd if=/dev/zero bs=1 count=1048576 of=cart.bin
dd if=ef_roml.bin of=cart.bin conv=notrunc                    # Bank 0 ROML @ 0
dd if=ef_romh.bin of=cart.bin bs=1 seek=8192 conv=notrunc     # Bank 0 ROMH @ 8192
dd if=data.bin of=cart.bin bs=1 seek=16384 conv=notrunc       # Bank 1 ROML @ 16384

# 3. Convert to CRT
cartconv -t easy -i cart.bin -o program.crt
```

## Linker Config (ef_fc00.cfg)
```
MEMORY {
    ROML: file = "ef_roml.bin", start = $8000, size = $2000, fill = yes, fillval = $FF;
    ROMH: file = "ef_romh.bin", start = $E000, size = $2000, fill = yes, fillval = $FF;
}
SEGMENTS {
    ROML_VECTORS: load = ROML, type = ro, start = $8000;
    ROML_HEADER:  load = ROML, type = ro, start = $8004;
    ROML_CODE:    load = ROML, type = ro, start = $8009;
    ROMH_STARTUP: load = ROMH, type = ro, start = $FC00;
    ROMH_VECTORS: load = ROMH, type = ro, start = $FFFA;
}
```

## Bank Layout for SCUMM64
```
Bank 0 ROML: Cart header + first ~8KB of game code
Bank 0 ROMH: Startup code at $FC00
Bank 1-3:   Unused (legacy layout removed)
Bank 4 ROML: ROM code module (actor system, masking)
Bank 5-7:   Game code overflow
Bank 8:     Scroll ROM module
Bank 9-11:  Room 59 wide view + bundle + mask
Bank 12-16: Room 34 wide view + bundle + mask
Bank 17:    VM ROM module
Bank 18:    Bmptext ROM module
Bank 19-23: Room 33 wide view + bundle + mask
Bank 24:    Room 38 view/mask + bundle
Bank 25:    Name/message bank
Bank 26-28: Room 32 wide view + bundle + mask
Bank 29:    Room 41 view/mask + bundle
Bank 30-32: Room 28 wide view + bundle + mask
Bank 33:    Room 96 view + bundle
Bank 34+:   Global scripts (if present)
```

Game code is copied from ROM banks to RAM at $0801 during startup.

## C64 Keyboard Scanning (Without KERNAL)
```asm
; Setup: Port A = output (columns), Port B = input (rows)
lda #$FF
sta $DC02       ; CIA1 DDRA = all outputs
lda #$00
sta $DC03       ; CIA1 DDRB = all inputs
sta $DC00       ; Select ALL columns (active low = $00)

; Wait for key release (debounce)
wait_release:
    lda $DC01   ; Read rows
    cmp #$FF    ; $FF = no keys pressed
    bne wait_release

; Wait for any keypress
wait_press:
    lda $DC01
    cmp #$FF
    beq wait_press
    ; Key detected!
```

**Key points:**
- Port A ($DC00) = columns, active LOW, must be OUTPUT
- Port B ($DC01) = rows, active LOW, must be INPUT
- Write $00 to Port A to select ALL columns (any key detection)
- Write $FE/$FD/$FB etc. to select specific column
- $FF in Port B = no keys, any bit LOW = key pressed in that row

## Testing Notes
- **VICE 3.3** has EasyFlash quirks; physical hardware (Ultimate II+) is more reliable
- Test CRTs on real hardware or Ultimate II+ for accurate behavior
- Debug with border colors - each step sets different color to find crash point

## EAPI lives at bank 0 ROMH $1800-$1AFF — and the emulator puts it there for you

The EasyFlash convention reserves bank 0 ROMH `$1800-$1AFF` (`$B800-$BAFF`
in 16K mode) for the EAPI flash driver.  **VICE installs its own 768-byte
EAPI there on every attach** (`src/c64/cart/easyflash.c`: "install our own
driver either way"), and EasyProg does the same when flashing — so whatever
`build_crt.py` writes into that window is silently replaced at run time.
SCUMM64 does not use EAPI, but it cannot use that window either.

How this was found: when the HITAIL image (`$E000+`, copied from bank 0 ROMH offset
0 by `util/boot0.s`) was grown to 6.5 KB, the last 89 B of HICODE came up as
EAPI code in VICE and `lc_npc_tick`'s tail executed `sta $FFFF`, killing the
IRQ vector.  So boot0 copies exactly 6 KB from bank 0 and the rest of
HITAIL is parked in the top 512 B of bank 4 ROML (`$9E00+`) and copied by `util/hitail_tail.s`
(`build_crt.py` `HITAIL_HEAD` / `HITAIL_TAIL_*`).
