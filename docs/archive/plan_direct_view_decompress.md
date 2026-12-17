# Direct-from-ROM view decompression for non-fullscreen rooms

**Status:** IMPLEMENTED (`roomload_rom.c` `install_view_loader`; `build_crt.py`
slices `view_loader_blob` from `fullscreen_loader`, placed at `$AB00`, not the
`$A500` proposed below; the music-IRQ window and the
`engine_state_save`/`restore` around it are gone). Optional leftover: the
`$0B40-$1C3F` sweep protections that §5.3 calls no longer load-bearing, and
comments that still cite the "rom_copier sweep". Written 2026-09-04 after the
room-18 (crack) hang.

## 1. The problem

The non-fullscreen room loader stages the **compressed** view through a fixed
window at `$0B40-$1C3F` before decompressing it. The window is 17 pages =
**4352 bytes**, and the count is hardcoded in the `rom_copier` blob itself —
byte `$22` of the blob is `A2 11`, `LDX #$11`:

```
$0322: A2 11       LDX #$11        ; 17 pages  <-- the limit
$0324: A0 00       LDY #$00
$0326: B1 FB       LDA ($FB),Y     ; src = (base+voh):0000, cart mapped
$0328: 91 FD       STA ($FD),Y     ; dst = $0B40
```

A longer compressed view is silently **truncated**. zx0 then runs off the end
of valid data, its dst pointer runs wild, and the decompress floods RAM from
`$2000` upward over MAIN's code. The machine dies on room entry.

Affected rooms on cart 2 (masked, non-fullscreen, view > 4352 B):

| room | view.zx2 | |
|---|---|---|
| 21 Gen Jungl | 5610 | not yet reached in play |
| 18 Crack | 5185 | confirmed hang |
| 80 Fort | 4841 | not yet reached in play |

`build_crt.py` now warns about these at build time (`VIEW_STAGING_LIMIT`), but
warning is not fixing.

**This is a separate defect from the (fixed) mask weld bug, and that
fix is a prerequisite for this one.** The weld bug corrupted the view bytes in
ROM; reading them directly would run wild just the same. Both are needed.

## 2. Why the staging exists at all

Not for buffering — for **banking**. `zx0_decompress_raw` lives in Bank 18
(the room-load module). To read a compressed view out of the view's own cart
bank, that bank must be mapped — which unmaps Bank 18 and with it the
decompressor's own instruction stream. A cart bank cannot read another cart
bank.

So the non-fullscreen path does it in two steps: a tiny RAM blob copies
ROM → RAM with the view bank mapped, then Bank-18 code decompresses RAM → RAM.
The 17-page window is the size of that hand-off buffer.

## 3. The fullscreen path already solves this

Fullscreen rooms carry much larger views (room 4: 7198 B, room 3: 6473 B) and
load fine, because they use a different blob that **carries its own copy of
zx0** and therefore decompresses straight from the cart:

```
$0300  SEI / save $01 / $01=$37
$0308  LDA $CFF0 / STA $DE00      ; select the view's bank
$030E  LDA #$06 / STA $DE02       ; 8K   ($030F patched to $07 for ROMH)
$0313  zx0_src = $8000            ; $0318 patched to base+voh
$031B  zx0_dst = $2000
$0323  JSR $0376                  ; <-- zx0, INSIDE the blob, reading ROM
$0326  zx0_dst = $C000
$032E  JSR $0376                  ; second stream: screen+colour
$0331  cart off, page-copy $C000->$0400 and $C3E8->$D800
$0364  RTS
$0365  page-copy subroutine
$0376  zx0_decompress_raw (131 bytes)
```

`install_fullscreen_loader()` copies 249 bytes from `$A100` to `$0300`.
The technique is proven in shipping code; only the non-fullscreen path was
left on the staging hand-off.

## 4. Design

Give the non-fullscreen path its own direct blob. It is **simpler** than the
fullscreen one, because the non-fullscreen output is a single stream that fits
below `$4000`:

```
bitmap 5760 ($2000-$367F) + screen 720 ($3680-$394F)
       + colour 720 ($3950-$3C1F) + bgcolor 1 ($3C20)  = 7201 bytes
```

(The fullscreen path needs two streams only because its 8000-byte bitmap
leaves no room for screen+colour under `$4000`, so those go to `$C000`.)

So the new blob is: prologue → one zx0 call to `$2000` → cart off → return.
The existing `screen_mover` / `color_mover` blobs and the `bg = PEEK($3C20)`
read then run exactly as they do today.

### 4.1 Derive it, do not hand-assemble it

The blobs are hand-typed byte arrays. zx0's internal `JSR $0376`, `JSR $03E6`,
`JSR $03F5` are **absolute addresses baked into those bytes**, so the zx0
portion must land at exactly `$0376` again. Hand-typing a new blob risks
silent drift from the fullscreen one.

Build it in `build_crt.py` by slicing the known-good blob, so the two can never
diverge:

```python
_EARLY_EXIT = bytes([0xA9,0x04,0x8D,0x02,0xDE,   # cart off
                     0x68,0x85,0x01,             # restore $01
                     0xEA,0x60])                 # NOP (was CLI), RTS
view_loader_blob = (fullscreen_loader_blob[:0x26]          # prologue + 1st zx0 call
                    + _EARLY_EXIT
                    + b'\xEA' * (0x76 - 0x26 - len(_EARLY_EXIT))
                    + fullscreen_loader_blob[0x76:])       # zx0, still at $0376
assert len(view_loader_blob) == 249
```

Patch points are unchanged from the fullscreen blob: offset `15` = bank mode,
offset `24` = `base + voh`, and `$CFF0` = bank.

### 4.2 Placement: do NOT append before obj_table

`sprite_rom.s` hardcodes `OBJ_TABLE_ROMH = $A27D`, which is exactly
`$A100 + 249 + 62 + 35 + 35`. Nothing asserts this. Appending a blob before
the object table shifts it and breaks every object lookup **silently**.

Bank 3 ROMH layout and the free gap:

```
$A100  fullscreen_loader 249      $A27D  obj_table (544 B)
$A1F9  rom_copier         62      $A49D  ---- FREE 1891 B ----
$A237  screen_mover       35      $AC00  ego costume frames
$A25A  color_mover        35
```

Put the new blob at a fixed page-aligned address in that gap — **`$A500`** —
and add the missing `assert obj_table_offset == 0x27D` while we are here.

### 4.3 Engine change (`roomload_rom.c`, Bank 18)

In the non-fullscreen branch, replace `install_rom_copier()` + blob call +
`zx0_decompress_raw` with `install_view_loader()` + blob call. Everything
downstream (movers, bgcolor, UI clear) is untouched.

## 5. Consequences to get right

1. **Interrupts / music.** Today the path does `cli` before the decompress so
   music keeps playing through it. The blob runs under its own `SEI`, so music
   will stall for the decompress (~7 KB of output). Fullscreen rooms already
   behave exactly this way, so it is consistent, but it *is* a behaviour
   change. The `cli` + EF-shadow stamp before the decompress must be **removed**,
   not merely bypassed: the blob maps the view's bank *without* updating the
   EF shadows, so an IRQ landing inside it would find the shadows describing
   the wrong mapping (`rom/efshadow.inc` rule 2). This is the `$80BB`-JAM class.

2. **`engine_state_save`/`restore` and the cc65-stack save become dead.** They
   exist solely because the copier stomped `$0B40-$1C3F`. With no copier,
   nothing is clobbered. **Keep them in the first cut** — they become harmless
   no-ops — and remove them in a separate follow-up commit, so a regression can
   be bisected to one change or the other.

3. **`$0B40-$1C3F` stops being clobbered on room load.** That is a real
   secondary win: the cc65-stack overlap, the verb_table window, and the
   `$1D00` stub heal all stop being load-bearing. Do not delete those
   protections in the same commit.

4. **Blob footprint at `$0300`.** 249 bytes reaches `$03F8`, clobbering the
   refill stub (`$031C`, re-stamped every tick), walkbox/BFS scratch
   (`$0340-$036F`, transient) and `BMPTEXT_STR_BUF` (`$037C`). The fullscreen
   path already does exactly this, so the exposure is not new.

   **This section was wrong, and it cost a JAM at `$0362`.** The exposure IS
   new for non-fullscreen rooms, because `$0340-$037B` also holds the **bundle
   copier**, and `game_change_room`'s post-`load_view` re-copy does:

   ```asm
   lda $0340+22      ; read the copier's OWN already-patched src_hi
   ...
   jsr $0340         ; and call it — without ever reinstalling it
   ```

   The old 62-byte `rom_copier` stopped at `$033D` and left it intact; 249
   bytes do not. Fullscreen rooms are exempt only because they branch to
   `@fs_reinstall` and never call `$0340` again.

   The fix is to **save and restore the 60 bytes at `$0340-$037B`** around the
   blob call (stash `$C640-$C67B`, free space in the same mask-buffer save area
   as Windows 1-3). Restoring the *bytes* is required rather than reinstalling
   from ROM: the re-copy reads back the bank/src_hi patches that a fresh
   install would drop.

   Lesson for the next blob: anything installed at `$0300` that is longer than
   ~62 bytes lands on the bundle copier, and the caller expects it to survive.

5. **All non-fullscreen rooms move to the new path**, not just the oversized
   three. Branching on size would leave two paths and keep the bug latent in
   one of them. The cost is a wider regression surface, which the test plan
   below covers.

## 6. Verification plan

**Offline, before touching the emulator:**

- Decompress every non-fullscreen `view.zx2` with a host zx0 and assert the
  output is exactly 7201 bytes. Any room that is not 18-row would break the
  fixed `$3680`/`$3950` mover offsets, and that must be known up front.
- Assert `obj_table_offset == 0x27D` still holds after the blob is added.
- Diff the derived `view_loader_blob` against `fullscreen_loader_blob` and
  confirm the only differences are in `$0326-$0375`.

**In the emulator** — a non-fullscreen room that already worked must still
work, or the change has regressed the common case:

| room | view | why |
|---|---|---|
| 1 Beach | 3616 | the common small case |
| 7 Sh Captain | 3682 | masked, small |
| 18 Crack | 5185 | the bug |
| 21 Gen Jungl | 5610 | over even the theoretical staging max |
| 80 Fort | 4841 | just over the old limit |
| 2 / 3 Monkey | 4894 / 6473 | fullscreen — must be untouched |

Check for each: correct bitmap, correct background colour (the `$3C20` byte),
correct z-masking, and MAIN intact — diff `$4000-$5FFF` against
`game_cc65.prg`, which is how both floods were caught.

## 7. Why this is worth doing rather than raising the limit

The window cannot be grown past `$1FFF`: zx0's destination is the bitmap at
`$2000`, so a larger staging buffer would be overwritten by its own output.
That caps staging at 5312 B — enough for room 18, **not** for room 21 (5610).
Raising the limit is a fix that already has a known counter-example in the
shipped data. Removing the hand-off removes the class.
