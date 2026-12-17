# Plan: reclaim `$E000–$FFFF` high RAM (bank KERNAL out during play)

**Status:** IMPLEMENTED. MAIN runs with `$01=$35`; HICODE/HITAIL live in the
`$E000` image (HITAIL capped at `$1A00`, 6.5 KB). Phase 3 (trampoline
`$37`→`$35`) was abandoned as impossible. §E's object table at `$E000` was
superseded by the object-model migration (`obj_state` lives in low RAM).

## Goal

Turn `$E000–$FFFF` (8 KB, currently shadowed by KERNAL ROM) into **always-visible
work RAM** by making `HIRAM=0` the steady-state `$01` mapping. This is a
**reusable ~8 KB win, independent of any object-model decision** — but its
motivating consumer is the **full native 1:1 object model** (a flat
owner/state table indexed by native SCUMM object id, ~775 B for MI1, larger for
MI2/Indy4), which needs a contiguous always-visible home that the fixed low-RAM
map cannot provide. See `docs/archive/plan_save_load_and_cart_handoff.md` §3c-SESSION
and the object-model discussion for why 1:1 is the general-engine end state.

**Scope note.** This plan is *only* the memory-map change. Actually moving
`obj_state` to `$E000` and widening ids to native `u16` is a separate follow-up
(the object-model migration) that becomes possible once this lands.

## The resource and why it's blocked today

In 16K EasyFlash mode the cart owns `$8000–$BFFF` (ROML + ROMH). It does **not**
claim `$E000–$FFFF` (that is Ultimax mode only). So `$E000–$FFFF` is plain C64
RAM whenever `HIRAM` (`$01` bit 1) is 0, and cc65 never allocates there (the
linker forbids anything above `$CFFF`).

The blocker is that SCUMM64 runs with **`HIRAM=1`** in both steady states, so
`$E000` is KERNAL ROM exactly when code runs:

| `$01` | LORAM | HIRAM | CHAREN | `$A000` | `$E000` | Used for |
|------|:-:|:-:|:-:|---|---|---|
| `$37` | 1 | 1 | 1 | cart ROMH¹ | KERNAL | ROM calls (cart on; LORAM=1 for ROML `$8000`) |
| `$36` | 0 | 1 | 1 | RAM (BSS) | KERNAL | MAIN play (cart off) |
| `$35` | 1 | 0 | 1 | cart ROMH¹ | **RAM** | blob installs (already used, brief) |
| `$34` | 0 | 0 | 1 | RAM (BSS) | **RAM** | ~~unused~~ — ALL-RAM mode, banks I/O out too (see CORRECTION; the "already used" claim was a misgrep) |

¹ during a ROM call the cart is on, so `$A000–$BFFF` is cart ROMH regardless of LORAM.

The object-state table needs **always-visible RAM** — visible in the ROM-call
state (`$37`, where the VM reads `obj_state`) *and* the MAIN state (`$36`).
Today the only always-visible RAM is `$0000–$7FFF` (below the cart) and
`$C000–$CFFF`; both are ~full and fragmented (see
`tools/checks/check_mem_collisions.py` — the one large low hole, `$C634–$C81C` 488 B,
is inside the mask buffer's span, not free).

**The transformation: converge BOTH steady states on `$35`.** `$37→$35`,
`$36→$35`. Then `$E000–$FFFF` is always-visible RAM in every steady state,
I/O stays mapped, and BASIC can never appear (BASIC needs LORAM *and* HIRAM).

### ⚠️ CORRECTION 2026-07-25 (supersedes "$36→$34" in the first draft)

The first draft prescribed `$36→$34` for MAIN play. **`$34` is unusable as a
steady state**: with LORAM=0 *and* HIRAM=0 the C64 PLA ignores CHAREN and maps
**RAM at `$D000–$DFFF` too** (modes 0/4 are the all-RAM configurations). No
VIC/SID/CIA/`$DE00` EasyFlash-register access works at `$34` — MAIN play
touches all of those constantly, and EF RAM (`$DFxx`, incl. the snd mailbox)
vanishes as well. There is NO `$01` value with KERNAL out + I/O in + LORAM=0;
I/O with HIRAM=0 requires LORAM=1, i.e. `$35`.

The draft's supporting evidence for `$34` was also a misgrep — **no `$01=$34`
write exists anywhere in-tree**:
- `vm_slot_helpers.s` L1974/2040 `lda #$34` is address arithmetic
  (`SCRIPT_BASE = $0334 - VM_PC`), not a `$01` store.
- `saveload.s` L352/L498 `$36`/`$34` are the ASCII bytes of the `"MI64"`
  save-file magic. saveload actually runs in the gameplay steady state
  (`$01=$36` today — its own precondition header, L43-45).

**New constraint bought by `$35` in MAIN play**: LORAM=1 means that if an
EasyFlash mode (`$DE02` = 8K/16K) were ever left ON while the CPU executes
MAIN-image code in `$8000–$9FFF`, ROML would shadow that code. Today's
`$36` (LORAM=0) masked such a stale-mode bug; after the flip it becomes an
instant crash. The documented invariant is that MAIN play runs cart-off, but
the audit must now *prove* it: enumerate every `$DE02` writer and every
`EF_MODE_SHADOW` restore path (`check_bank_shadow.py` covers movers) and
confirm each returns mode=off before control re-enters MAIN code. LOWCODE
(`$4000–$7FFF`) is unaffected either way.
*(Voided by CORRECTION 2: at `$35` the cart is invisible regardless of
`$DE02`, so a stale EF mode cannot shadow anything in MAIN play.)*

### ⚠️ CORRECTION 2 — 2026-07-25 (supersedes "converge BOTH states on $35")

**`$35` unmaps the cart ROM entirely — the trampoline flip `$37→$35` is
impossible.** Verified against the PLA truth table in VICE's
`src/c64/c64meminit.c` (this project's ground-truth emulator; real-HW PLA
equations agree — ROML CS requires `LORAM & HIRAM`, ROMH-at-`$A000` CS
requires `HIRAM`):

| config | `$01` low bits, 16K cart | `$8000` | `$A000` | `$E000` |
|---|---|---|---|---|
| 31 | `$x7` (`$37`) | **ROML** | **ROMH** | KERNAL |
| 30 | `$x6` (`$36`) | RAM | **ROMH** | KERNAL |
| 29 | `$x5` (`$35`) | RAM | RAM | **RAM** |
| 27 | `$33` | ROML | ROMH | KERNAL |

ROML is visible only in configs 11/15/27/31 — **every one of which maps
KERNAL**. There is NO `$01` value with cart ROM in and KERNAL out
(Ultimax mode maps cart at `$E000` and unmaps `$1000–$7FFF`/`$A000` —
unusable). The first draft's table row claiming `$35` = "cart ROMH¹,
already used by blob installs" was the third misgrep-class error in this
plan: the blob installers DO run at `$35`, but they only copy
LOWCODE→low-RAM — they never read cart ROM in that state. (Sections B's
trampoline flip and C's `$37→$35` audit are therefore CANCELLED — every
`$37` window keeps `$37`.)

**What survives, and what shipped 2026-07-25:**

- **MAIN play flipped `$36→$35`** (game.c `main()`, right after
  `snd_irq_install()` seeds the raw `$FFFE/$FFFA` RAM vectors). During all
  MAIN-image/LOWCODE execution, `$E000–$FFFF` is plain RAM.
- **ROM calls stay `$37`** (trampoline untouched). During a ROM call,
  reads of `$E000–$FFFF` return KERNAL bytes — but **writes always reach
  the RAM underneath** (ROM never intercepts stores). So high RAM is:
  read/write from MAIN state, write-only from ROM-call state.
- **Saveload got its explicit KERNAL window** (section D, also shipped):
  `guard_on` sets `$36`, `guard_off` restores `$35`.
- The IRQ/NMI RAM-vector path (`snd_irq_ram_entry` / `snd_nmi_rti`) is now
  the **primary** delivery path during play; the KERNAL entry still serves
  ROM-call windows. Phase-1 audit result: the ONLY writer in
  `$E000–$FFFF` is `snd_irq_install` itself; loader blobs occupy
  `$0300–$03F8` and no copy destination reaches `$E000` — so the one-time
  boot seeding needs no per-room re-apply (documented in
  `roomload_rom.c::call_blob_and_restore_vectors`).
- Side effect (diagnosability, accepted): a wild BRK during MAIN play now
  vectors through RAM `$FFFE` → music-IRQ body → RTI (continues execution)
  instead of halting in the KERNAL BRK handler. ROM-call context ($37)
  keeps the deterministic `$FE66` halt.

**Consequence for the object-model consumer (section E / the migration):**
"always-visible" is unachievable for anything the ROM-side VM must *read*
inline. The table at `$E000` is instead governed by an access contract:

1. **Writes** (SETSTATE/SETOWN/pickup): direct stores from ANY context —
   they punch through KERNAL and cart shadows alike. No window needed.
2. **Reads from MAIN/LOWCODE code**: direct loads. No window needed.
3. **Reads from ROM-call context** (VM bank 17 / bank 18 code): must go
   through a small **low-RAM accessor stub** (LOWCODE or the `$0200`-page
   family) that does `sei-save-$01 / $01=$35 / read / restore / rts` —
   ~25 cycles overhead per access. The cart is unmapped during the read,
   so the stub (not the ROM caller) must hold the instruction stream —
   same discipline as every existing blob trampoline.
   Alternative for hot paths: mirror the hot subset into a low-RAM cache
   refreshed on room change (the current-room object table already works
   like this).

The reclaim is still an ~8 KB win — but plan any consumer around this
read contract, not around "always-visible".

## Why this is far less risky than it first looks

Two facts, both verified in-tree:

1. **`HIRAM=1` is held for exactly ONE reason: RESTORE-key NMI safety.**
   `src/util/ef_startup_cc65.s` (~L240): with KERNAL mapped, a RESTORE press
   vectors `$FFFA → $FE43 → JMP ($0318)`, and boot points `$0318` at a bare
   KERNAL RTI (`$EA86`). There are **no KERNAL calls and no char-ROM reads
   during play** (keyboard is direct matrix scan; IEC is non-vectored and only
   during save/load; bmptext uses its own font). Confirmed by grep.

2. **The KERNAL-out vector path is ALREADY BUILT by the sound IRQ.**
   `src/snd/snd_irq.s` `_snd_irq_install` (L46–62) writes, at boot, the raw
   hardware vectors in the RAM under KERNAL:
   - `$FFFE/$FFFF → snd_irq_ram_entry` (IRQ works with KERNAL out),
   - `$FFFA/$FFFB → snd_nmi_rti` (an RTI — RESTORE is a harmless no-op with
     KERNAL out),
   - *and* the KERNAL `$0314/$0315` for the KERNAL-mapped case.
   Its own comment (L8–15): "KERNAL out: hw `$FFFE` reads RAM → snd_irq_ram_entry
   … RAM `$FFFA` (NMI) parks on an RTI … All current KERNAL-out windows are
   SEI'd; this path is the cheap insurance the plan asks for." The music raster
   IRQ (`$D01A=$01`, L133) is **live during play** (the old "IRQs disabled" note
   was the boot state only).

So the vector-relocation prerequisite is essentially done. This plan **promotes
the existing `snd_irq_ram_entry` / `snd_nmi_rti` path from insurance to the
primary path** and flips the `$01` bit — it does not invent new interrupt
plumbing.

## The change (make HIRAM=0 the steady state)

### A. Boot vector setup — verify, don't rebuild
`_snd_irq_install` already installs `$FFFE`/`$FFFA` RAM vectors. Ensure:
- it runs (and seeds the RAM vectors) **before** the first `HIRAM=0` steady
  window;
- `$FFFE`/`$FFFA` are **preserved across room loads** — `roomload_rom.c`
  currently re-applies only the KERNAL `$0314/$0315` (from `SND_IRQ_VEC`) and
  `$0318=$EA86`. Add `$FFFE/$FFFA` to whatever gets re-applied, OR confirm no
  loader blob (all land in `$0300`-ish) ever touches `$FFFA–$FFFF`. This is the
  single most important correctness check.
- The `$0318=$EA86` KERNAL-NMI band-aid becomes dead once HIRAM=0 (the NMI now
  vectors through RAM `$FFFA→snd_nmi_rti`). Leave it (harmless when KERNAL is
  briefly mapped) or remove with the rest.

### B. Flip the two steady-state `$01` values
- **MAIN play:** `ef_startup_cc65.s` L209 `lda #$36` → `#$35` (NOT `$34` —
  see CORRECTION). (Also audit any other site that restores MAIN to `$36`.)
- **ROM-call trampoline:** `rom/romcall_asm.s` `trampoline_data` byte
  `$A9,$37` → `$A9,$35` (keeps LORAM=1 for ROML; drops HIRAM). One byte.
  Note the 31-byte template size limit and the EF-shadow discipline around it.

### C. Audit + flip the self-`$37`-setting ROM routines
Every routine that sets `$01=$37` itself does so for **LORAM=1 (ROML/cart
visibility)** — none is known to need KERNAL. Change each `$37→$35` after
confirming it makes no KERNAL/char-ROM access. Enumerated sites (grep
`sta $01` / `#$37`):
- `game/sprite_rom.s` (L72/118/210/399 …) — costume/sprite ROM reads
- `game/obj_class.s` (L155/270 — comments literally say "LORAM=1 required")
- `gfx/objimg_draw.s` (L268)
- `game/bundle_copier.s` (L65 template)
- `game/roomload_rom.c` (L92/128 — these `#$37` are `sta $22/$FC` pointer
  bytes, NOT `$01`; exclude)
- `snd/snd_irq.s` (L194/309) + `snd/snd_rom.s` — the IRQ body maps the driver
  bank; it needs LORAM=1, not KERNAL. Its RAM entry path already assumes this.
- `vm/vm_slot_helpers.s` L1974/2040 — NOT `$01` writes (address arithmetic,
  `$0334`); nothing to change there. (First draft misread these.)

Mechanical rule for the audit: **`$37→$35` and `$36→$35`; never touch
CHAREN.** Anything that genuinely needs KERNAL must instead explicitly set
`$36/$37` for its window and restore `$35` — see D.

### D. Save/load keeps its KERNAL window
`game/saveload.s` uses KERNAL's non-vectored IEC primitives — it **needs
`HIRAM=1`** for the disk transfer. Today it simply relies on the gameplay
steady state being `$36` (its precondition header, L43-45; the L352/L498
`$36/$34` bytes are the `"MI64"` file magic, not `$01` values — see
CORRECTION). Adjust so:
1. it sets `$36` (KERNAL in) explicitly around the IEC calls,
2. restores to `$35` (KERNAL out) afterward,
3. **orders object-state access after the KERNAL-out restore**: on load, read
   the file into a low-RAM staging buffer with KERNAL in, then switch to `$35`
   and copy staging → `obj_state` (which will live at `$E000`). On save,
   snapshot `obj_state` → low-RAM buffer with KERNAL out, then map KERNAL in
   and write the buffer to disk. `obj_state` is never touched while KERNAL
   shadows `$E000`.

### E. (Follow-up, not this plan) place the table
Add an `$E000` linker region + segment for the object table; free the
`OBJ_CORE` (`$1DF4`), `OBJ_EXT` (`$CB44`), and `ext_state` (`$1E6C`) low-RAM
regions (~275 B back). Update the hardcoded bases in the many hand-synced asm
files (`vm_tick_phase1.s OBJ_STATE_OWNER=$1DF5`, `obj_get_at.s`,
`obj_state_val.s`, `conv_set_state.s`, `objimg_dirty.s`, `vm_queries.s`,
`resolve_getdist_pos.s`) — this is the object-model migration, tracked
separately.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| RESTORE-key NMI during a KERNAL-out window crashes | Already handled: `$FFFA→snd_nmi_rti` (RTI). Verify it's set before the first flip and re-applied after room loads. |
| Music IRQ fires KERNAL-out and misbehaves as the *primary* path | `snd_irq_ram_entry` already exists and saves its own regs; today it's tested only as insurance. **Soak music continuity** with HIRAM=0 steady (this is the top test). |
| ~~Trampoline `$37→$35` re-triggers the foyer-door crash class~~ | CANCELLED (CORRECTION 2: the trampoline never flips — `$35` unmaps cart ROM). |
| A `$37` site secretly needs KERNAL | Moot: all `$37` sites KEEP `$37` (and with it KERNAL) — CORRECTION 2. |
| `$FFFE/$FFFA` clobbered by a loader blob | Audited 2026-07-25: only `snd_irq_install` writes `$E000–$FFFF`; blobs live at `$0300–$03F8`, no copy destination reaches `$E000`. Re-audit if a new blob/copy target appears. |
| Cold-boot reset vector | `$FFFC` is cart-controlled at power-on (EF boot bank), unaffected by steady-state HIRAM. |
| `$D000–$DFFF` still needed as I/O | `$35` keeps I/O via LORAM=1 + CHAREN=1. `$34` must never become a steady state (all-RAM mode: CHAREN is ignored when LORAM=HIRAM=0, so I/O and EF RAM disappear — see CORRECTION). |
| ~~Stale EF mode while MAIN code runs at `$8000–$9FFF` with LORAM=1~~ | Voided by CORRECTION 2: at `$35` the cart is invisible regardless of `$DE02` — a stale mode cannot shadow MAIN code. |
| Wild BRK during MAIN play no longer halts (RAM `$FFFE` → IRQ body → RTI, execution continues) | Accepted diagnosability loss; ROM-call context ($37) keeps the KERNAL `$FE66` halt. If a hang investigation needs it, temporarily boot with the flip commented out. |

## Test points

1. **Music soak** — long play with HIRAM=0 steady; confirm no drift/dropouts
   (the ram_entry IRQ path is now primary).
2. **RESTORE spam** — hammer RESTORE (VICE PgUp) during play, room loads, and
   the save/load window; must be a no-op.
3. **Save/load round-trip** — save, mutate, load; obj-state byte-exact
   (`tools/emulator/test_saveload_e2e.py`), across the KERNAL-in/out transition.
4. **Foyer "Open door"** gag (the historical trampoline-crash canary).
5. **Room-load sweep** — enter every cart room; verify `$FFFE/$FFFA` survive
   loader blobs (watchpoint on `$FFFE` across a room change).
6. **Collision check** — `tools/checks/check_mem_collisions.py` after adding the
   `$E000` region; add the region to the checker's map.

## Phasing (each step independently testable)

*(Amended by CORRECTION 2 — step 3 is impossible; steps 1, 2 and the
saveload half of 4 shipped 2026-07-25.)*

1. **Vector-preservation hardening** — DONE as an audit: `$FFFE/$FFFA` are
   seeded once at boot by `snd_irq_install`; grep proved no other writer
   in `$E000–$FFFF`, so no per-room re-apply is needed (note in
   `roomload_rom.c`).
2. **Flip MAIN only** (`$36→$35`, NOT `$34`), leave ROM calls at `$37` —
   DONE (game.c `main()` after `snd_irq_install`). `$E000` is RAM during
   MAIN, KERNAL-shadowed (reads only — writes reach RAM) during ROM calls.
   This is now the END state, not an intermediate.
3. ~~Flip the trampoline + audited ROM routines (`$37→$35`)~~ —
   **CANCELLED** (CORRECTION 2: `$35` unmaps cart ROM; no `$01` value has
   cart-in + KERNAL-out).
4. **Saveload KERNAL window** (D) — DONE (`guard_on`/`guard_off`).
   **Object-model migration** (E) — still separate; must follow the
   CORRECTION-2 access contract (direct writes everywhere, direct reads
   from MAIN only, low-RAM stub windows for ROM-side reads).

## Consumer step 1 SHIPPED 2026-07-26: cc65 BSS → $E000

First $E000 tenant, per the relocation census: the floating cc65 BSS
(251 B) moved from `$1ED1-$1FCB` to the new `HIRAM` region (`$E000-$FFF8`,
c64_4000.cfg).  The freed low range is RESERVED for the native object-id
table — contiguous with the retiring `OBJ_CORE`/`EXT_STATE` block, 472 B
sweep-safe always-visible total (+320 B more via the COL-table chain,
+102 B `OBJ_EXT`/`persist_val`, when the migration lands).

Two boot-order landmines found the hard way (both now guarded by
comments at the sites):

1. **ef_startup's ram_loader must END below `$0314`** — the blob is
   copied to `$0200` and its own KERNAL RESTOR call rewrites
   `$0314-$0333` *inside the live copy*.  Growing the loader tail past
   `$0313` executes the KERNAL vector table as code (JAM at `$031D`).
   The NMI/IRQ vector park therefore lives in `util/boot0.s` (BOOT0
   segment at `$4000`, falls through into the crt0), not in the loader.
2. **cc65's crt0 forces `$01=$36` for its init and needs it** — it calls
   KERNAL (`LDA #$0E / JSR $FFD2` charset switch).  Do NOT patch its
   memory-config force to `$35`.  Safe anyway: the `$36` window only
   WRITES BSS (zerobss — stores punch through) and
   `__CONSTRUCTOR_COUNT__` is 0, so the `POKE(0x01,0x35)` as main()'s
   FIRST statement precedes every BSS read.
   *(2026-10-19: the stock crt0 is gone — `src/util/crt0.s` sets sp and
   runs zerobss at the `$36` ef_startup left, with no KERNAL call; the
   charset switch was dead, the engine writes `$D018` itself.)*

Tooling: `tools/emulator/vice_drive.py` `_select_bank_for` now uses `bank ram`
for `$E000-$FFFF` (monitor reads of BSS symbols would otherwise return
KERNAL bytes when halted mid-ROM-call).

## Consumer step 2 SHIPPED 2026-07-26: RODATA+DATA → $E000 (MAIN-wall relief)

`RODATA` (559 B) + `DATA` (144 B) moved to the file-backed `HITAIL`
region (`$E000-$E3FF`); cc65 BSS shifted up to `$E400`.  **MAIN CODE
headroom went 204 B → 814 B.**  Delivery chain: c64_4000.cfg pads MAIN
(`fill=yes`) so the PRG tail past offset `$8002` is the HITAIL image;
`build_crt.py` injects it into **Bank 0 ROMH offset 0** (the boot bank's
unused head — never packer-managed, asserted still-`$FF` before the
claim); `util/boot0.s` copies 4 pages `ROMH($A000) → $E000` at boot
(at `$01=$36`: HIRAM alone maps 16K-mode ROMH — PLA config 30 — and the
`$E000` stores punch through the mapped KERNAL).  Grow the region only
in lockstep across cfg size / BOOT0 page count / build_crt assert.

KERNAL-window readers found by the audit and fixed:
- `saveload.s` region tables + `sav_name` → moved to LOWCODE (read
  inside the `$36` guard window).
- The save-header ego fields (`_current_room`/`_actor_x`/`_actor_y`,
  now `$E000` DATA) are staged into scratch `$C9F0-$C9F3` by
  `_save_write` BEFORE `guard_on`; `do_write` streams the copies.
  Verified byte-exact on disk (room/x/y matched the live dump).
- Precedent note: `obj_class.s` already keeps a LOWCODE `seed_bits`
  copy of its RODATA `bit_masks` for exactly this class of window.

Any future data read while `$01≠$35` (KERNAL windows, `$37` cart
windows) must live in LOWCODE/low RAM or be staged there first — grep
for `sta $01` writers when adding such reads.

## Consumer step 3 SHIPPED 2026-07-26: DLG_DYN_TEXT → $F000 + relocation chain

Census correction first: the COL tables' old home (`$1B20-$1C5F`) is mostly
INSIDE the rom_copier sweep, so vacating it yields only 32 sweep-safe
bytes — the earlier "+320 B sweep-safe" claim was wrong.  The shipped
chain therefore extends one link (BFS) to produce real table-grade bytes:

- `DLG_DYN_TEXT[6][64]` → **$F000-$F17F**, the new fixed-address high
  zone ($F000-$FFF8; cfg caps the BSS region at $EFFF so growth-collision
  is a link error).  All readers/writers verified MAIN-context (the
  Bank-18 hover recolor is Color-RAM-only).  Bonus: escapes the sweep,
  killing the "insult fights must not change rooms" caveat.
- `COL_BANK/COL_SLOT` tables → freed `$172E/$17CE` (still in-sweep;
  rebuilt after every sweep by the expander, same as before).
- `BFS_VISITED/BFS_PARENT` + aliases (`bfs_temp_path`, `cmf_*`,
  `div_rem`) → freed `$1B20/$1B50` (in-sweep; transient per
  pathfind/walk-step, nothing paths during a load).
- **Freed sweep-safe: `$1C40-$1CBF` (128 B), RESERVED for the object-id
  table** (checker entry).  In-sweep transient scratch freed:
  `$186E-$18AD` (64 B) + `$1B80-$1C3F` (192 B).

Object-table budget after step 3 (honest numbers): `$1DF4-$1FCB` 472 B
+ `$1C40-$1CBF` 128 B + `OBJ_EXT` 54 B + `persist_val` 48 B +
str29-slack 34 B = **736 B in 5 chunks** — ~40 B short of a flat 775.
Step 4 closes the gap by trimming table size (id-range analysis), adding
a small engine_state_save window, or taking `WS_PATH` ($1CE0, 32 B —
verify walk-reset-on-room-change first).

Tooling note: `tools/checks/mem_alias_baseline.txt` entry for the deliberate
BFS/cmf same-address alias moved `1C60:` → `1B20:`.

VICE-verified: e2e PASS; village (room 34) wide-scroll walk across the
full room through the archway (COL + BFS + cmf live); SCUMM-bar dialogue
tree open → choice commit → utterance render.  Not covered live: the
insult-fight dynamic-text path (DLG_DYN at $F000) — MAIN-only C sites
behind one #define; spot-check during the next insult-fight playthrough.

## Consumer step 4 SHIPPED 2026-08-04: HICODE — cold MAIN *code* → $E000

Step 2 exported MAIN's read-only *data*; step 4 does the same for cold
*code*.  `HITAIL` doubled to 2 KB (`$E000-$E7FF`, BOOT0 now copies 8
pages, `build_crt.py` cap `$800`, cfg `HIRAM` start pushed `$E400 →
$E800` so BSS doesn't overlap — BSS is only ~250 B so `$E800-$EFFF`
is still ample).  A new `HICODE` segment loads there after RODATA+DATA
and hosts `game/pause_menu.c` + `game/pause_f5.s` (762 B).
**MAIN CODE headroom went 27 B → 789 B.**

Why executing at `$E000` is safe: `$01=$35` is the MAIN steady state,
and every excursion to KERNAL-mapped configs is confined inside a
routine that restores `$35` before its own `RTS` — the `$0200` ROM-call
trampoline (`ef_romcall_exit` pulls the saved `$01`) and `saveload.s`
`guard_on`/`guard_off` (all three entry points bracket symmetrically,
including error paths).  So a HICODE caller never observes the KERNAL
over its own code.

**HICODE eligibility (enforced by review, not by the linker):**
1. never called from ROM-side code (bank 17/18) or from an IRQ/NMI
   handler — those can run with KERNAL mapped in; and
2. cold — the boot copy is free, but a hot routine gains nothing over
   staying in MAIN.

Next candidates if MAIN tightens again: `saveload.s` (1,067 B CODE —
but its LOWCODE half and the KERNAL-window tables must stay put), and
the remaining `~580 B` of unused HITAIL slack can absorb them without
another region growth.

VICE-verified 2026-08-04 (`build/mi1-ega/cart1.crt`): boot + intro OK;
breakpoint at `$E467` (`pause_menu_frame`) hits every frame and returns
cleanly; menu opens and renders in room 39; save to slot 2 → "Game
saved." with `MI64.SAV2` on the D64; load slot 2 → menu closes, room +
verb/inventory UI rebuild.  That covers HICODE→MAIN, HICODE→ROM-call
and HICODE→KERNAL-window→HICODE round trips.

### 2026-08-13: HITAIL grown 2 KB → 3.25 KB, three new tenants

MAIN overflowed again (`ONCE` 2 B past `$BFFF`).  Same knob, same four
coupled edits — `c64_4000.cfg` (HITAIL `$0800 → $0D00`, `HIRAM` start
`$E800 → $ED00` / size `$0300`), `util/boot0.s` (`ldx #8 → #13` pages),
`build_crt.py` (assert `0x800 → 0xD00`), `tools/checks/check_mem_collisions.py`
(the two HITAIL/HIRAM rows — **bump both**, they describe one split).
New HICODE tenants: `load_room_bundle` (room change), `npc_snap_slot1/2`
+ `actor_ignores_boxes` (NPC spawn), and the dialogue-option render
cluster in `ui_core.c`.  MAIN CODE now ends `$BB74` (1,163 B free);
HITAIL is 3,252 / 3,328 B — **~76 B of slack, so the next eviction needs
another growth first.**

Cheap live proof that HICODE really executes, no breakpoint needed: a
room on screen at all.  `load_room_bundle` lives there now, so any
loaded room means the CPU ran at `$E000` (`m e24c` = `_current_room`).

## Relationship to the object model / 3c

- This unlocks **full native 1:1** (the ScummVM-faithful `owner[]/state[]`
  tables by native id) — which *eliminates* the compact-id remap, `ext_state`,
  the per-cart id layer, and 3c's cross-cart save incompatibility entirely
  (both carts share the native id space → saves portable).
- It is **not required** for the cheaper *whole-game unified compaction* path
  (which is ~RAM-neutral and also kills 3c) — so treat this plan as the enabler
  for the *general multi-title* end state (MI2/Indy4, whose stateful sets exceed
  the 8-bit compact range), schedulable on its own merits as an 8 KB reserve.
- Best sequenced so the trampoline/`$01` change is done **once** and several
  high-RAM consumers (object table + any future RAM relief) share it.

---

## Step 5 SHIPPED 2026-09-12: HITAIL 3.5 KB → 4.5 KB, +950 B MAIN

MAIN hit **0 bytes free** (`ONCE` ended at `$BFFF` exactly). HITAIL had 16 B
left, so the "evict cold code to HICODE" knob from step 4 was spent. Both
ceilings turned out to be *hardcoded addresses the linker cannot see*, and
both were movable.

### What moved

| | Before | After |
|---|---|---|
| HITAIL region | `$E000-$EDFF` (3.5 KB) | `$E000-$F1FF` (4.5 KB) |
| cc65 BSS (HIRAM) | `$EE00-$EFFF` | `$F800-$FDFF` |
| `DLG_DYN_TEXT` | `$F000-$F17F` | `$FE00-$FF7F` |
| MAIN free | 0 B | **950 B** |

1. **BSS off `$EE00` → `$F800`.** BSS had been ratcheted upward five times
   (`$E000`→`$E400`→`$E800`→`$EC00`→`$ED00`→`$EE00`) every time HITAIL grew.
   Moving it clear of HITAIL entirely retires the ratchet: +512 B.
2. **`DLG_DYN_TEXT` off `$F000` → `$FE00`.** `DLG_DYN_TEXT_BASE` is defined
   once (`rom/romcall.h`) and used in three places, all MAIN-context C via the
   macro — a one-line change. Hands HITAIL that page *plus* the 128 B hole at
   `$F180-$F1FF`: +512 B more.
3. **Spent as four cold HICODE evictions**, 950 B: `obj_init` (299),
   `setup_sprites` (128), `load_view` (195), `mask_load_view` (328).
   `load_wide_mask` (249 B) was deliberately left in MAIN — its `game.c`
   call site is in the coarse-scroll path, which is hot.

### The trap this nearly walked into

The first version of this plan put BSS at **`$F180`**, because `c64_4000.cfg`
said `$F180-$FFF8` was "free for future MAIN-only fixed-address data". It is
not: the **VMTRACE opcode-trace ring occupies `$F200-$F7FF`** (`vm/vmtrace.inc`,
landed 2026-09-03, after that comment was written). BSS at `$F180` spans
`$F180-$F2B9` — a **186-byte overlap**.

It would have been invisible three ways over:

- `tools/checks/check_mem_collisions.py` had **no row for `$F180-$FFF8` at all**, and
  reported the whole thing as one 3,705-byte gap.
- The ring is written from **Bank 17**, and writes to `$E000-$FFFF` land in RAM
  whatever `$01` says — so the corruption is silent, no JAM.
- It only happens under `make VMTRACE=1`, i.e. **only in the build you reach
  for when hunting a different bug**, with the tracer as the corrupting agent.

`VMTRACE_INDEX` at `$DFEF` was unregistered too — and `vmtrace.inc`'s own
comment says it took that byte *because the checker reported it free*. The
checker then kept reporting it as "the one free byte in the EF page".

**Both are now registered unconditionally** (not under `.ifdef VMTRACE`): a
row that exists only in debug builds lets a release build allocate on top of
it. Lesson is the CONTRIBUTING.md one, restated: a "FREE" verdict from the checker
is a hypothesis, and the cfg's prose comments age. Grep the zone.

### Ordering invariant (do not break)

`DLG_DYN_TEXT` must stay **above** the BSS region, and HIRAM's size must cap
BSS immediately below it (`$FDFF`). The 2026-07-26 note relied on the opposite
arrangement ("HIRAM ends `$EFFF` exactly so BSS growth can never collide"); the
property is preserved, just inverted — BSS growing into `$FE00` is now a **link
error** instead of a silent overwrite of dialogue text. Do not raise that cap.

### The five-edit lockstep set (six now)

`c64_4000.cfg` (HITAIL size + HIRAM start/size) · `util/boot0.s` (page count,
now 18) · `build_crt.py` (`HITAIL_WINDOW`) · `rom/romcall.h`
(`DLG_DYN_TEXT_BASE`) · `tools/checks/check_mem_collisions.py` (zone rows) ·
`docs/architecture.md` (live map).

`build_crt.py`'s bank-0-ROMH free-space assert now covers the **whole**
`HITAIL_WINDOW`, not `len(hitail)`: `boot0` copies a fixed *page count*, so it
reads every byte of the window regardless of payload length. Those two numbers
were 18 B apart before this change and would have been 530 B apart after.

### Ceiling now

**SUPERSEDED 2026-10-02/10-05 — the figures in this subsection are stale. See
"MAIN C cost audit 2026-10-05" at the end of this file for the live numbers and
the next step.** Kept because the *reasoning* still holds, only the addresses
moved: on 2026-10-02 the ring shrank 192 -> 128 records and HITAIL grew to
`$1400`, so the ring now sits at `$F400-$F7FF` and the ceiling is `$F3FF`, not
`$F1FF`. `HITAIL_WINDOW` is `0x1400` (5,120 B) and `boot0.s` copies 20 pages.

As written at the time: `$F1FF`, set by the VMTRACE ring at `$F200`. Growing
HITAIL further needs the ring to move first. Bank 0 ROMH is not the constraint
— it is free from offset 0 to `$1C00` (ef_startup), so the window still has
room to spare (2,048 B as of 2026-10-05, measured: bank-0 ROMH is `$FF` from
offset `$1378` to `$1C00`).

### Verification

Both `make` and `make VMTRACE=1` link clean — the latter is what proves BSS and
the ring no longer overlap. Cart bytes checked end-to-end (bank-0 ROMH offset 0
== HITAIL image, tail is `$FF`, ef_startup intact). `DLG_DYN_TEXT` relocation
confirmed in *emitted code*: writer and both readers emit `lda #$FE`. Collision
checker byte-identical to baseline. Save vector untouched (all four regions are
low RAM). Dialogue verified working in VICE.

---

## MAIN C cost audit 2026-10-05 — where the next HICODE tenants are

**STATUS: SUPERSEDED (historical).** Designed 2026-10-05 and never built as
written: HITAIL grew to 6.5 KB another way (see the 2026-10-28 and 2026-10-30
sections below), and `ui_draw_option` deliberately stays in MAIN. Kept for the
audit's result.

The audit that produced it IS done, and its result is a null result — see
below — so the value here is (a) not re-running that audit and (b) a verified
tenant list ready for the day HITAIL grows.

### What it would buy

| | MAIN free | HITAIL free |
|---|---|---|
| today | **193** | 136 |
| after the ring/BSS swap (+1,024 B of HITAIL) | 193 | 1,160 |
| after moving the 698 B of tenants | **891** | 462 |

It is a **1:1 conversion, not free money**: the 698 B of MAIN relief costs
698 B of HITAIL. The trade is worth making only because HITAIL's next KB is
cheap while MAIN's ceiling at `$BFFF` is absolute — `ef_startup_cc65.s` copies
exactly `$4000-$BFFF` (31+32+32+32 pages from banks 0,5,6,7 plus one page from
bank 3 at `$BF00`) and `$C000` is the mask buffer.

### Step 1 — grow HITAIL by swapping the ring with BSS

The blocker is not the ring's existence, it is its **position**: at
`$F400-$F7FF` it sits between HITAIL and BSS's slack, so HITAIL cannot reach
it. BSS uses only **327 of its 1,536 bytes**. Swap them and the ring keeps all
128 records — it only moves:

```
today                            after
$E000  HITAIL   5120             $E000  HITAIL   6144   (+1024)
$F400  ring     1024             $F800  ring     1024   (same size, moved)
$F800  BSS      1536             $FC00  BSS       512   (uses 327)
$FE00  DLG_DYN_TEXT ...          $FE00  DLG_DYN_TEXT ... (unchanged)
```

Writes to `$F800` punch through to RAM from Bank 17 exactly as `$F400` does, so
the relocation is semantically identical. The ring base is one constant in each
of two files: `VMTRACE_RING_HI` (`vm/vmtrace.inc:69`) and
`ORPHANTRACE_RING_HI` (`vm/orphantrace.inc:67`); the `$DFEF` index pointer does
not move. Use the **six-edit lockstep set** documented earlier in this file
(`c64_4000.cfg` HITAIL size + HIRAM start/size · `util/boot0.s` page count,
20 -> 24 · `build_crt.py` `HITAIL_WINDOW` · `rom/romcall.h` · the checker's
zone rows · `docs/architecture.md`), plus the two ring constants.

Proof obligation: **both** `make` and `make VMTRACE=1` must link clean. The
second is the one that demonstrates the ring and BSS no longer overlap — a
debug-only tenant that collides with a release-layout neighbour corrupts it
silently, in exactly the build you reach for to hunt a bug.

Residual risk: BSS capped at 512 B with 327 used leaves 185 B of margin.
Overflow is a **link error**, not silent corruption, so it is safe — but if
that margin feels thin, the alternative is BSS 1,024 B at `$FA00` and the ring
shrunk to 512 B (64 records) at `$F800`. Same +1,024 for HITAIL either way.

### Step 2 — move the tenants

Only after step 1: neither function fits in today's 136 B.

### Why the tenants had to be audited first

HITAIL growth relieves MAIN only if there is **eligible cold code to put in
it**, and HICODE's binding rule is that a routine may live there only if it is
never entered from ROM-side code (bank 17/18/8/4) or an IRQ handler, since
those can run with the KERNAL mapped over `$E000`.

Measured with `tools/perf/code_cost.py` (per-C-line byte attribution via
`cc65 -g` + `ca65 -g -l`; every file's total matches its linked `.o` in
`game.map` exactly).

### The headline is a NULL RESULT: MAIN's C has no duplication-shaped fat

MAIN has only nine C files — most of the large `.o`s are hand-written asm.
`game.c` is 78% of the C (12,176 B of code), and inside it `main()` is 4,341 B
and `handle_input()` 1,505 B. But the cost is **diffuse**: no line in `main()`
exceeds 66 B and the average is ~3 B/line over ~1,455 lines, which is near
cc65's floor for the work. There is nothing here like Bank 17's six
near-identical 250 B comparison arms. **Do not go looking again without a new
reason.**

The one real duplication found — the NPC0/NPC1 walk-start blocks in `main()`
(`game.c:4164-4184` and `4185-4209`) — is **351 B total**, so a merge saves
~170 B at best, and merging requires indexing `npc1_x`/`npc2_x` as arrays,
which in cc65 tends to cost more than the unrolled form (indexing a
fixed-address array off a stack parameter re-derives the index on every
store). Not worth it.

`game.c`'s HICODE harvest is also already mined: the cold room-load family
(`load_view`, `mask_load_view`, `load_room_bundle`) moved on 2026-09-12, and
what remains in CODE is per-frame by construction — `main`, `handle_input`,
`update_actor`, `anim_tick`, `vm_msg_and_tick`, `apply_actor_mask_ex`,
`npc_walk_update`, `update_npcs`. `load_wide_mask` (249 B) *looks* cold but
`game.c:1193` already records that it deliberately did not move: it is on the
coarse-scroll path, which is hot. `vm_bank18_stub_heal` must stay in MAIN.

### Verified tenants: ~698 B, both outside game.c

| function | bytes | why it is eligible |
|---|---|---|
| `ui_core.c:ui_draw_option` | **360** | Its **only** caller is `ui_core.c:450`, inside `ui_draw_dialogue_options`, which is **already HICODE**. So no ROM-side or IRQ path can reach it, by construction. It sits immediately before the `#pragma code-name(push, "HICODE")` at `ui_core.c:342` — moving that pragma a few lines earlier is the whole change. Almost certainly an oversight when its caller moved. |
| `ui_pers.c:ui_draw_inventory` | **338** | Event-driven, not per-frame: called on `inv_add`/`inv_remove` and when `vm_inv_dirty` is set (`game.c:4040`, `game.c:4059`, `ui_pers.c:298`, `ui_pers.c:338`). |

Both were checked against the HICODE rule and are clean: `grep` over `vm/`,
`gfx/bmptext_rom.c`, `gfx/bmptext_dispatch.s`, `rom/rom_dispatch.s`,
`gfx/scroll_rom.s`, `gfx/scroll_dispatch.s`, `snd/`, `game/roomload_rom.c` and
`game/conv_rom.c` finds **no ROM-side or IRQ reference to either**, and neither
appears in any romcall/maincall dispatch table. The single hit in
`rom/romcall_asm.s:131` is a *comment*: `ui_draw_option` was hit #1 of the
old `$1A00`-stub CPU-JAM family (the insult-swordfight "graphics explosion"),
i.e. it was the **victim** of deep C chains overwriting a trampoline that has
since moved to `$1D00`. That tells you the function sits at the bottom of a
deep call chain, which is worth knowing but does not bear on HICODE
eligibility — segment placement does not change stack depth.

698 B is a verified **floor, not a ceiling**. It is what was traced to a
conclusion; `game.c` itself is exhausted, but `ui_core.c`, `ui_pers.c`,
`bmptext.c` and `objects.c` were not audited as exhaustively as `game.c`, and
the parked candidates below are worth another pass if more is needed.

### Beyond this round: one more KB, then the wall

Bank-0 ROMH is `$FF` from offset `$1378` to `$1C00` (`ef_startup`), so HITAIL's
hard ceiling is **7,168 B — i.e. +2,048 from today's 5,120**. The swap above
takes the first 1,024 cheaply. The second 1,024 has to come out of the ring,
and the clean mechanism is a debug-build overlay rather than sacrificeable
data: `game/pause_menu.c` + `game/pause_f5.s` are **752 B of HICODE + 155 B
RODATA ~= 910 B** with exactly one entry point (`pause_menu_frame()`, called
from `game.c:3619`), and you do not need the F5 save/load menu while you are
opcode-tracing. An `#ifdef VMTRACE` stub returning 0 frees almost exactly the
ring's footprint. That is symmetric: the trace build gives up the thing tracing
does not use.

Not recommended: `fs_hover_label` (304 B) runs per frame while the cursor
hovers in a fullscreen room; `obj_get_name` (122 B) and `bmptext_save`/
`bmptext_restore` (279 B together) are on message paths and were not traced to
a conclusion — check for ROM-side callers before touching them.

## 2026-10-28: HITAIL 5 KB -> 6 KB, the ring halved

Release HITAIL now spans `$E000-$F7FF` (`__HITAIL_CAP__ = $1800`, the
DEBUG_STEP size since 2026-10-15). The VMTRACE / ORPHANTRACE ring shrank to 64
records at `$F600-$F7FF`, and a trace build links HITAIL at 5.5 KB. First
tenant: `game/lc_draw.s` (the limb compositor's per-frame driver, 515 B, called
only from the main loop), which took MAIN from 163 to 678 B free for the solid
object-cell work (~150-175 B of LOWCODE).
Budgets after the move: release HITAIL 5,443 / 6,144 B; the DEBUG_STEP build
5,838 / 6,144 (its step gate adds ~0.4 KB of HICODE, so release must leave
that much). A trace build has 5,632: release plus the trace's MAIN-side code
must fit there.

## 2026-10-30: HITAIL 6 KB -> 6.5 KB, loaded from two banks

Release HITAIL now spans `$E000-$F9FF` (`__HITAIL_CAP__ = $1A00`); the
per-actor block moved `$F800 -> $FA00` and HIRAM (BSS) starts at `$FA50`.
Two findings corrected what this file said above:

- **The "hard ceiling 7,168 B" was wrong.**  Bank 0 ROMH can feed only
  **6 KB**: `$1800-$1AFF` is the EasyFlash EAPI slot, and VICE
  (`easyflash.c`, on attach) and EasyProg (on flashing) write their own EAPI
  there over whatever the `.crt` holds.  `boot0.s` therefore copies a fixed
  24 pages, and the rest of the image (`$F800+`, 2 pages today) is parked in
  the top 512 B of bank 4 ROML (`build_crt.py` `HITAIL_TAIL_*`) and copied
  by `util/hitail_tail.s` from `main()` right after the `$01=$35` flip.  See
  `docs/easyflash.md`, "EAPI lives at bank 0 ROMH $1800-$1AFF".
- **The "HIRAM slack" was the DEBUG_STEP build's BSS** (`dbg_cpath` ring
  128x5 + step-gate state, ~655 B).  It now lives in a `DBGBSS` segment in
  MAIN (`c64_4000.cfg`, DEBUG_STEP builds only, not zerobss-cleared: the PRG
  fill zeros reach it through ef_startup's whole-image copy), so HIRAM is
  sized for the release BSS.  Measure every high-zone budget on the debug
  build, which is the tighter one in both MAIN and HITAIL.

New HICODE tenants: `boot_init()` (the former boot section of `main()`),
`handle_room_change`, `ui_init`.  Budgets after the move: release MAIN 710
free (1,172 after the walk-starter merge the same day), HITAIL 423; the
DEBUG_STEP build MAIN ~500, HITAIL 27.  Trace builds keep `HITAIL_CAP`
`$1800` and no tail.
