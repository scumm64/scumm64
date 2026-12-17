// SCUMM64 Room-load ROM Module (Bank 18 ROML, shared with bmptext)
//
// Hosts:
//   - load_view() body
//   - install_*_loader inline-asm helpers
//   - verb_table save/restore around the non-fullscreen rom_copier path,
//     fixing the bug where the 17-page copy at $0B40-$1C3F clobbers
//     verb_table at $1460-$1538.
//
// cc65 ROM execution constraints (CRITICAL!) — same as gfx/bmptext_rom.c:
//   - NO MULTIPLICATION (generates runtime calls that fail in ROM)
//   - NO COMPLEX EXPRESSIONS
//   - The cc65 software stack lives at $19C8-$1AFF (312 B, post-2026-06-12
//     growth; it was 240 B at
//     $1A10-$1AFF before, and that budget overflowed in deep game state).
//     That's RAM in all cart modes, so simple C locals here ARE safe.
//
// ABI: parameters arrive at $CF00 (ROM_PARAM_*) and results at $CF08.
// See romcall_asm.s wrappers for the staging conventions.

#include "mi64_types.h"
#include "compat.h"
#include "romcall.h"

// ROM param block — must match romcall_asm.s + romcall.h layout
#define ROM_PARAM_BANK (*(volatile u8*)0xCF04)   // PARAM_A
#define ROM_PARAM_FLG  (*(volatile u8*)0xCF05)   // PARAM_B
#define ROM_PARAM_VOH  (*(volatile u8*)0xCF06)   // PARAM_C (view_offset_hi)
#define ROM_PARAM_FS   (*(volatile u8*)0xCF0A)   // PARAM_E (fullscreen flag)
#define ROM_RESULT     (*(volatile u8*)0xCF08)

// Match what load_view used in MAIN (kept literal-identical so the bug-fix
// move is by-construction byte-faithful in the cross-checked branches).
#define FULLSCREEN_BANK_ADDR_P  ((volatile u8*)0xCFF0)
#define ROOM_FLAG_VIEW_IN_ROMH  0x20

// Bank 18 has its own copy of zx0_decompress (util/dzx0.s is linked into
// this ROM image as well as MAIN). The MAIN copy is removed once Phase B
// lands; this is the only caller.
extern void __fastcall__ zx0_decompress(const u8* src, u8* dst);
// Raw entry: caller sets zx0_src ($51/$52) and zx0_dst ($53/$54) in ZP and
// JSRs here.  Does NOT touch the cc65 software stack — required for the
// large-view decompress path below (see comment at the call site).
extern void zx0_decompress_raw(void);

// Two LOWCODE trampolines installed at boot by install_trampoline
// (see romcall_asm.s: rom_blob_keep_cart_data at $0292, and
// rom_blob_call_restore_data at $02AB). We can't reach them via C symbols
// because they live in low RAM, not in this build's link unit — and we
// can't host the equivalent inside Bank 18 either (any cart bank switch
// would unmap our own instruction stream).
//
// $0292: install_rom_blob_keep_cart — used by install_*_loader to copy a
//        machine-code blob from Bank 3 ROMH into $0300 while keeping cart
//        on Bank 18.
//
// $02AB: rom_blob_call_restore — wraps `jsr $0300`. The rom_copier and
//        fullscreen_loader blobs end with `STA $DE02 = $04` (cart off),
//        which would leave Bank 18 unmapped on return. This wrapper saves
//        the caller's bank, JSRs the blob, then re-enables cart on
//        Bank 18 in 16K mode before RTSing.
#define ROM_BLOB_KEEP_CART_ADDR    0x0292
#define ROM_BLOB_CALL_RESTORE_ADDR 0x02AB

// ============================================================================
// Inline machine-code blob installers
// Replicas of MAIN's install_*_loader, but they call install_rom_blob_keep_cart
// instead of install_rom_blob — so the cart stays mapped to Bank 18 across the
// copy (otherwise the RTS would land in unmapped RAM at $8xxx).
// ============================================================================
#pragma optimize(push, off)
static void install_fullscreen_loader(void) {
    __asm__("lda #$00\n sta $22\n lda #$A1\n sta $23\n"
            "lda #249\n jsr $0292");
}
// view_loader: 249 B at $AB00 (build_crt.py places it in the gap AFTER the
// object table, because sprite_rom.s hardcodes OBJ_TABLE_ROMH = $A27D, and as
// high in that gap as it fits so the object table — which grows with every
// packed room — owns the rest.  Keep in lockstep with VIEW_LOADER_OFF).
// Same shape as fullscreen_loader — carries its own zx0 and reads the
// compressed view straight out of the cart — but stops after one stream.
static void install_view_loader(void) {
    __asm__("lda #$00\n sta $22\n lda #$AB\n sta $23\n"
            "lda #249\n jsr $0292");
}
static void install_screen_mover(void) {
    __asm__("lda #$37\n sta $22\n lda #$A2\n sta $23\n"
            "lda #35\n jsr $0292");
}
static void install_color_mover(void) {
    __asm__("lda #$5A\n sta $22\n lda #$A2\n sta $23\n"
            "lda #35\n jsr $0292");
}
#pragma optimize(pop)

// ============================================================================
// Tiny inline helpers — bring in just what we need; the corresponding
// MAIN functions (wait_raster, memset) live in cart-shadowed addresses
// and are unreachable from Bank 18.
// ============================================================================

// Wait for the raster to reach line 250 ($FA). load_view does this twice
// to keep the EasyFlash bank switch out of the visible area. Open-coded
// to avoid a cross-bank call.
#pragma optimize(push, off)
static void wait_raster_250(void) {
    __asm__("@wr: lda $D012\n cmp #$FA\n bne @wr");
}
#pragma optimize(pop)

// Clear 2240 bytes of bitmap UI area ($3680-$3F3F).
// Open-coded inline asm so cc65 doesn't emit a memset() runtime call that
// would live in cart-shadowed MAIN code. CAUTION: do NOT over-fill past
// $3F3F — $3F80-$3F9A holds ROOM_INFO_RESULT and bundle-load patch bytes.
#pragma optimize(push, off)
static void clear_ui_bitmap(void) {
    __asm__(
        "lda #$00\n"
        // Phase 1: $3680-$36FF (128 bytes), Y from $7F down to 0
        "ldy #$7F\n"
        "@p1: sta $3680,y\n dey\n bpl @p1\n"
        // Phase 2: $3700-$3EFF (8 full pages via ($FB),Y)
        "lda #$00\n sta $FB\n lda #$37\n sta $FC\n"
        "ldx #$08\n ldy #$00\n lda #$00\n"
        "@p2: sta ($FB),y\n iny\n bne @p2\n"
        "inc $FC\n dex\n bne @p2\n"
        // Phase 3: $3F00-$3F3F (64 bytes), Y from $3F down to 0
        "ldy #$3F\n"
        "@p3: sta $3F00,y\n dey\n bpl @p3");
}
// Clear 280 bytes of screen RAM UI area ($06D0-$07E7).
static void clear_ui_screen(void) {
    __asm__(
        "lda #$00\n"
        // $06D0-$06FF (48 bytes), Y from $2F down to 0
        "ldy #$2F\n"
        "@a: sta $06D0,y\n dey\n bpl @a\n"
        // $0700-$07E7 (232 bytes), Y from $E7 down to 0
        "ldy #$E7\n"
        "@b: sta $0700,y\n dey\n bpl @b");
}
// Set 280 bytes of color RAM UI area ($DAD0-$DBE7) to UI_DEFAULT_COLOR (5).
static void clear_ui_color(void) {
    __asm__(
        "lda #$05\n"               // UI_DEFAULT_COLOR
        // $DAD0-$DAFF (48 bytes)
        "ldy #$2F\n"
        "@a: sta $DAD0,y\n dey\n bpl @a\n"
        // $DB00-$DBE7 (232 bytes)
        "ldy #$E7\n"
        "@b: sta $DB00,y\n dey\n bpl @b");
}

#if GAME_UI_STRIP_SCRIPT
// Script-owned strip (Loom; plan_loom_ega_v3.md M5.8): the strip is the
// scripts' drawing — image verbs AND print()ed glyphs (the distaff's note
// letters and thread pieces) — and ScummVM keeps it on a verb screen no room
// load touches.  SCUMM64 has one bitmap, so keep what the regular path below
// overwrites instead of clearing it: the decompressed 18-row stream runs to
// $3C20 (bitmap rows 18-21), and the screen/colour movers copy 3 full pages,
// 48 bytes past the 720-byte view into row 18 of screen and colour RAM.
// Re-blitting the ON image verbs instead (the old verbimg_redraw_all) could
// not bring the prints back and put Loom's glow frames 9-48 — which SC_031
// switches on and never off — back over the distaff.
//
// Stash: the mask buffer, dead until mask_load_view runs after we return.
// Bitmap $3680-$3C7F -> $C000-$C5FF; screen $06D0-$06FF -> $C680; colour
// $DAD0-$DAFF -> $C6B0 (clear of the bundle-copier stash at $C640-$C67B).
// $22-$25 as pointers: the trampoline at $02AB owns $FB.
#pragma optimize(push, off)
static void save_ui_strip(void) {
    __asm__(
        "lda #$80\n sta $22\n lda #$36\n sta $23\n"
        "lda #$00\n sta $24\n lda #$C0\n sta $25\n"
        "ldx #6\n ldy #0\n"
        "@s1: lda ($22),y\n sta ($24),y\n iny\n bne @s1\n"
        "inc $23\n inc $25\n dex\n bne @s1\n"
        "ldy #$2F\n"
        "@s2: lda $06D0,y\n sta $C680,y\n lda $DAD0,y\n sta $C6B0,y\n"
        "dey\n bpl @s2");
}
static void restore_ui_strip(void) {
    __asm__(
        "lda #$00\n sta $22\n lda #$C0\n sta $23\n"
        "lda #$80\n sta $24\n lda #$36\n sta $25\n"
        "ldx #6\n ldy #0\n"
        "@r1: lda ($22),y\n sta ($24),y\n iny\n bne @r1\n"
        "inc $23\n inc $25\n dex\n bne @r1\n"
        "ldy #$2F\n"
        "@r2: lda $C680,y\n sta $06D0,y\n lda $C6B0,y\n sta $DAD0,y\n"
        "dey\n bpl @r2");
}
#pragma optimize(pop)
#endif
#pragma optimize(pop)

// ============================================================================
// HISTORICAL: engine-state save/restore around the non-fullscreen rom_copier.
//
// GONE as of the direct-decompress change (docs/archive/plan_direct_view_decompress.md).
// The non-fullscreen view no longer stages through $0B40-$1C3F at all, so
// nothing on this path clobbers the windows below and the three snapshot
// copies plus the tight cc65-stack save have been deleted.
//
// The address map is kept because it is the only place that records what lives
// in $1460-$1B1F, and because ANY future blob that sweeps low RAM has to know:
//
// The rom_copier wrote 17 pages from $8000+ into $0B40-$1C3F.  Under Half A/B
// that range holds two live VM/engine windows:
//
// Window 1 — $1460-$172D (717 B): verb_table, slot 8-15 metadata, ...
//   $1460-$1538  verb_table (5 fields × 43 slots + 2 colour bytes = $D9 = 217 B)
//   $1539        VM_SETSCREEN_REQ (OP_SETSCREEN comm slot)
//   $1540-$1577  slot 8-15 struct array (56 B)
//   $1578-$15B7  slot 8-15 low locals (64 B)
//   $15B8-$15E7  slot 8-15 high locals (48 B)
//   $15E8-$15F7  slot 8-15 ROM offsets (16 B)
//   $15F8-$1607  slot 8-15 msg offsets (16 B)
//   $1608-$1687  slot 8-15 eval-stack save (128 B)
//   $1688-$1697  SCRIPT_ID_TABLE[0..15] (16 B)
//   $1698        VM_SLOT_FREEZE_PROOF_MASK_HI (1 B)
//   $1699-$16A8  STACKPTR_SAVE (16 B)
//   $16A9        STRING_LOAD_LEN (dynamic-string Stage 1)
//   $16AA-$1709  STRING_LOAD_BUF (96 B: current SCUMM loadString text)
//   $170A-$1729  INDEXED_ARRAY_309 (32 B: insult-fight active pool)
//   $172A        debug script-dispatch ring index (probe; removable)
//
// Window 2 — $1900-$19C7 (200 B): str29_buf (insult-fight reply lookup).
//   SC_001 populates the 105 default mapping bytes at boot; SC_087 overlays
//   per-pirate overrides at duel start, relying on the defaults to survive
//   every intermediate room load.  Without this save the SC_001 defaults are
//   stomped on the first non-fullscreen LDROOM after boot.
//   (Was $1900-$19FF / 256 B until 2026-06-12: the $19C8-$19FF tail held
//   obj_state_ext, which moved to $CB44 when the cc65 stack floor dropped to
//   $19C8 — that tail is now stack, covered by the tight stack save below.)
//
// Window 3 — $1B00-$1B1F (32 B): CUTSCENE_PTR LO/HI (vm_slot_helpers.s).
//   Per-slot override resume PC set by OP_BEGINOVERRIDE, consumed by the
//   SPACE-skip abort (vm_abort_cutscene_apply).  Mid-cutscene non-fullscreen
//   LDROOMs (SC_117 hellcliff: rooms 0→70→72) run this copier AFTER the
//   cutscene registered its override; without this window the table gets
//   stomped with view-data bytes ($FF), the abort restores PC=$FFFF, and
//   sanity recovery restarts the cutscene from the top instead of skipping.
//
// (The 256 B between Windows 1 and 2 — $172E-$18FF — is DLG_DYN_TEXT and
// what follows it.  Insult fights never cross rooms during their dialog
// sequence in the original MI1 EGA, so DLG_DYN_TEXT contents need not
// survive a non-fullscreen LDROOM.  If a future game stages dynamic
// dialog across rooms, add another window here.)
//
// The cc65 software stack at $19C8-$1AFF is ALSO inside the rom_copier's
// destination range and is also clobbered by the blob.  It is NOT saved
// here.  Doing so would corrupt downstream C state: the intermediate code
// between engine_state_save() and engine_state_restore() (zx0_decompress,
// the screen/color movers, `bg = PEEK(0x3C20)`, the clear_ui_* helpers)
// uses the cc65 stack, and an engine_state_restore that wholesale
// overwrites $19C8-$1AFF would replay the pre-blob snapshot on top of
// those intermediate writes — most visibly stomping the just-PEEKed `bg`
// back to its pre-PEEK garbage and producing a wrong background colour.
// Instead, the cc65 stack is saved/restored in a TIGHT scope wrapped
// around the rom_copier blob call site only — see the inline-asm pair
// flanking call_blob_and_restore_vectors() in the non-fullscreen branch.
//
// Without this save/restore the rom_copier stomps every byte with whatever
// happens to be at that offset in the view-data source bank.  Symptoms range
// from vm_setscreen_req carrying a garbage byte (forcing the UI into
// fullscreen for the rest of the room load) to SC_157's INDEXED_ARRAY_309
// writes being silently lost across room transitions — emptying the
// insult-fight dialog pool every time the player changes rooms.
//
// load_view's user of the mask buffer is the bundle-copier stash at
// $C640-$C67B; the whole area is dead during load_view because mask_load_view runs only
// after we return.
//
// If you ever reinstate a low-RAM sweep here, the rule that made the old
// copies work: do NOT use ZP $FB — it holds the caller's bank number for the
// rom_blob trampoline at $02AB.  Use $22-$25 (BASIC workspace, safe from the
// cc65 runtime's $02-$1B and from the trampoline's $FB).
// ============================================================================

// install_*_loader copies blob bytes onto $0300-$03xx, overwriting the
// KERNAL IRQ/BRK/NMI vectors at $0314-$0319.  Under normal operation the
// blob runs with IRQs masked and no IRQ source is enabled in this cart,
// so the corrupt vectors are passively harmless — but the *next* wild
// PC that lands on a $00 byte BRKs through $0316 into whatever blob byte
// happens to be there, turning a one-shot wild-PC bug into a BRK
// avalanche that overflows the hardware stack and destroys the diagnostic
// state (observed while chasing a room-load hang).
//
// Call this after every $02AB blob run to put the vectors back to KERNAL
// defaults so future wild-PC failures halt deterministically instead of
// avalanching.  The trampoline ($02AB-$02BE) is kept minimal; the restore
// lives here in Bank 18 instead.
#pragma optimize(push, off)
static void call_blob_and_restore_vectors(void) {
    ((void(*)(void))0x02AB)();
    // IRQ vector: restore from the canonical holder at $1D1E/$1D1F
    // (SND_IRQ_VEC, romcall.h) — boot parks $EA31 there; snd_init points
    // it at the SID music IRQ entry.  Hardcoding $EA31 here would silence
    // the music after the first room load.  Interrupts are still disabled
    // at this point (the blob CLIs were removed, SID-audio M1) — they are
    // only re-enabled after these POKEs, with the EF shadows set.
    POKE(0x0314, PEEK(0x1D1E)); POKE(0x0315, PEEK(0x1D1F));
    POKE(0x0316, 0x66); POKE(0x0317, 0xFE);  // BRK → $FE66
    // NMI → $EA86 (bare RTI in KERNAL ROM), NOT the KERNAL NMI handler
    // $FE47.  The RESTORE key (VICE: PgUp) pulls the CPU NMI line; $FE47
    // reinitializes the VIC/screen/IO to text mode and detonates our
    // bitmap display.  Routing NMI to a bare RTI makes RESTORE a no-op.
    // Must match the boot-time value set in util/ef_startup_cc65.s.
    POKE(0x0318, 0x86); POKE(0x0319, 0xEA);  // NMI → $EA86 (RTI, no-op)
    // The raw RAM vectors under KERNAL ($FFFE/$FFFF → snd_irq_ram_entry,
    // $FFFA/$FFFB → snd_nmi_rti — the PRIMARY IRQ/NMI path during MAIN
    // play since the high-RAM reclaim made $01=$35 the steady state) are
    // deliberately NOT re-applied here: they are seeded once by
    // snd_irq_install at boot, and an audit found no other
    // writer anywhere in $E000-$FFFF (loader blobs occupy $0300-$03F8;
    // their copy destinations top out below $E000).  If a future blob or
    // DMA ever writes up there, re-apply these four bytes too — see
    // docs/archive/plan_highram_reclaim.md test point 5.
}
#pragma optimize(pop)

// ============================================================================
// load_view body — fullscreen and non-fullscreen paths.  The MAIN-side
// wrapper (game.c) hands us:
//   ROM_PARAM_VIEW = view_param (unused by the body but kept in $CF00 so
//                                we have an obvious place to extend in
//                                future without changing the call ABI)
//   ROM_PARAM_BANK = bank      (get_room_info(current_room)->view_bank or
//                               BANK_ROOM41 default — already resolved by
//                               MAIN, because get_room_info itself runs cart-off
//                               and would unmap Bank 18 if called from here)
//   ROM_PARAM_FLG  = info->flags (only ROOM_FLAG_VIEW_IN_ROMH matters here)
//   ROM_PARAM_VOH  = info->view_offset_hi
//   ROM_PARAM_FS   = room_fullscreen
// On return, ROM_RESULT = view_bgcolor (MAIN copies it into the global).
// ============================================================================
void roomload_load_view_impl(void)
{
    u8 bank = ROM_PARAM_BANK;
    u8 flags = ROM_PARAM_FLG;
    u8 voh = ROM_PARAM_VOH;
    u8 fullscreen = ROM_PARAM_FS;
    u8 base;
    u8 bg;
    u8 sprptr[8];
    u8 i;

    if (fullscreen) {
        // ============================================================
        // Fullscreen path: all-in-one routine at $0300 (249 bytes)
        // Decompresses bitmap from ROML→$2000, screen/color→$C000,
        // then copies screen→$0400 and color→$D800, all in one call.
        // ============================================================
        wait_raster_250();

        install_fullscreen_loader();
        *FULLSCREEN_BANK_ADDR_P = bank;

        // Patch ZX0 source address for view offset packing
        base = 0x80;
        if (flags & ROOM_FLAG_VIEW_IN_ROMH) {
            base = 0xA0;
            POKE(0x0300 + 15, 0x07);
        }
        POKE(0x0300 + 24, base + voh);

        // The blob's screen copy is FOUR full pages ($C000-$C3FF → $0400-
        // $07FF), but screen RAM is 1000 bytes.  The 24-byte overshoot lands
        // on $07E8-$07FF, and $07F8-$07FF is the VIC sprite POINTER table —
        // so every pointer comes back holding the first 24 bytes of the
        // view's colour block, and each sprite renders whatever is at
        // <byte>*64.  MAIN's load_view() happens to re-POKE pointers 0-6
        // right after we return, which is the only reason this never showed;
        // that is an accident of call order, not a guarantee, and it leaves
        // pointer 7 corrupt.  Save and restore the table here so the
        // fullscreen path is self-contained.  (Trimming the blob itself is
        // not an option: it ends right where the zx0 body starts, which
        // must stay at $0376 — see build_crt.py.)
        //
        // The stash is a plain cc65 local (software stack $19C8-$1AFF, RAM in
        // every cart mode); the blob writes $2000-$3F3F, $C000-$C7CF,
        // $0400-$07FF and $D800-$DBFF, none of which touch it.
        for (i = 0; i < 8; ++i) sprptr[i] = PEEK(0x07F8 + i);

        // Single call: decompress + copy screen + copy color + restore
        call_blob_and_restore_vectors();

        for (i = 0; i < 8; ++i) POKE(0x07F8 + i, sprptr[i]);

        bg = 0;  // black border for fullscreen rooms

    } else {
        // ============================================================
        // Regular path: copy compressed data to buffer, decompress
        // 18-row format: bitmap(5760) + screen(720) + color(720) + bgcolor(1)
        // ============================================================
        // Decompress straight from the cart, like the fullscreen path.  The
        // old rom_copier staged the COMPRESSED stream into a fixed 17-page
        // window at $0B40-$1C3F first and silently truncated anything longer,
        // so zx0 ran off the end of valid data and flooded RAM over MAIN's
        // code (room 18, the crack: 5185 B of view into a 4352 B window).
        // That hand-off only ever existed because zx0_decompress_raw lives in
        // Bank 18 and cannot read another cart bank; view_loader carries its
        // own zx0, so the whole staging step — and its size ceiling — is gone.
        // See docs/archive/plan_direct_view_decompress.md.
        // Preserve the bundle copier at $0340-$037B across the blob.
        //
        // view_loader is 249 B, so it spans $0300-$03F8 and lands on top of
        // the bundle copier.  The old rom_copier was 62 B and stopped at
        // $033D, which is why nothing had to protect this before.  It matters
        // because game_change_room's post-load_view re-copy does
        // `lda $0340+22` (reading the copier's own already-patched src_hi)
        // and then `jsr $0340` WITHOUT reinstalling it — so the copier must
        // come back exactly as it was, patches and all.  Restoring the bytes
        // is therefore the right move; reinstalling from ROM would drop the
        // bank/src_hi patches that read depends on.
        //
        // Fullscreen rooms install an equally large blob and get away with it
        // because they branch to @fs_reinstall and never call $0340 again.
        //
        // Stash: $C640-$C67B, in the mask buffer, which is dead during
        // load_view (mask_load_view runs after we return).
        __asm__("ldx #59\n"
                "@sc: lda $0340,x\n sta $C640,x\n dex\n bpl @sc");
#if GAME_UI_STRIP_SCRIPT
        save_ui_strip();
#endif

        install_view_loader();
        *FULLSCREEN_BANK_ADDR_P = bank;   // blob reads the bank from $CFF0

        // Patch points are fullscreen_loader's, inherited by derivation:
        // offset 15 = cart mode byte, offset 24 = view base page.
        base = 0x80;
        if (flags & ROOM_FLAG_VIEW_IN_ROMH) {
            base = 0xA0;
            POKE(0x0300 + 15, 0x07);
        }
        POKE(0x0300 + 24, base + voh);

        wait_raster_250();



        // (The PROBE checksum blocks that verified the two
        // snapshot windows were removed — the forensics they
        // served concluded, and Bank-18 ROML bytes were needed for the
        // SID-audio M1 IRQ-window plumbing.  History: git log -p, and
        // $CEFE still counts nothing — the counter stays zeroed.)

        call_blob_and_restore_vectors();

        // Put the bundle copier back before anything can call $0340.
        __asm__("ldx #59\n"
                "@rc: lda $C640,x\n sta $0340,x\n dex\n bpl @rc");

        // NO music-IRQ window here any more.  The decompress now happens
        // INSIDE the blob above, which maps the view's bank WITHOUT updating
        // the EF shadows — an IRQ landing in there would find the shadows
        // describing the wrong mapping (rom/efshadow.inc rule 2), which is
        // the $80BB-JAM class.  The blob runs under its own SEI and the
        // fullscreen path has always worked this way; the cost is that music
        // stalls for the decompress, exactly as it already does on fullscreen
        // rooms.  Interrupts stay off until the vectors are restored below.


        // Re-install the Bank-18 call stub at $1D00-$1D0D before the new
        // room's EN script executes its class-24 SETSTATEs through it.
        // Since the 2026-07-10 relocation out of the stack span the replay
        // above no longer touches the stub, so this is insurance (the old
        // $1A00 home WAS inside the replayed $19C8-$1AFF range — that's why
        // this heal exists).  This is a Bank-18 link — the game-link
        // template (romcall_asm.s vm_bank18_call_data) is not
        // symbol-reachable, so the 16 bytes are duplicated below; KEEP IN
        // SYNC with vm_bank18_call_data + canary.
        {
            static const u8 stub_tmpl[16] = {
                0xA9, 0x12,        /* LDA #18 (BANK_BMPTEXT) */
                0x8D, 0x00, 0xDE,  /* STA $DE00 */
                0x20, 0x00, 0x80,  /* JSR $8000 */
                0xA9, 0x11,        /* LDA #17 (BANK_VM) */
                0x8D, 0x00, 0xDE,  /* STA $DE00 */
                0x60,              /* RTS */
                0x5A, 0x5A         /* stub canary */
            };
            u8 i;
            for (i = 0; i < 16; ++i) {
                *(volatile u8*)(0x1D00 + i) = stub_tmpl[i];
            }
        }

        // Close the music-IRQ window: the mover installs are about to
        // overwrite $0314 with blob bytes again.  (The mover copies are
        // sub-frame; the raster IRQ latch holds one tick across them.)
        __asm__("sei");

        // Move screen data from $3680 to $0400 (3 pages)
        install_screen_mover();
        call_blob_and_restore_vectors();

        // Move color data from $3950 to $D800 (3 pages)
        install_color_mover();
        call_blob_and_restore_vectors();

        // Read bgcolor (set in $3C20 by the original room data)
        bg = PEEK(0x3C20);

#if GAME_UI_STRIP_SCRIPT
        restore_ui_strip();     // after the bg PEEK: $3C20 is view data
#else
        // Initialize UI area (rows 18-24) — manual fills (no memset call)
        clear_ui_bitmap();
        clear_ui_screen();
        clear_ui_color();
#endif


        // Re-open the music-IRQ window.  Cart state here: Bank 18, 16K
        // (unchanged since the last $02AB restore); stamp the shadows
        // before CLI per rom/efshadow.inc rule 2.
        POKE(0xDF00, 18);        // EF_BANK_SHADOW
        POKE(0xDF01, 0x07);      // EF_MODE_SHADOW
        __asm__("cli");
    }

    ROM_RESULT = bg;
}

// ============================================================================
// load_room_bundle body.  Notes:
//   - get_room_info() outputs arrive as params (same cart-off reason as
//     load_view: get_room_info drops the cart and would unmap Bank 18):
//       ROM_PARAM_BANK = info->bundle_bank (or 9 fallback)
//       ROM_PARAM_FLG  = info->flags       (or 0 fallback)
//       ROM_PARAM_MOH  = info->mask_offset_hi (or 0 fallback)
//   - The bundle copier blob at $0340 ends with cart-off (see
//     game/bundle_copier.s, now linked into THIS bank image), so it is
//     invoked through the $02AB restore trampoline with its JSR operand
//     retargeted $0300 → $0340 for the duration of the call.
//   - The header parse sets room_scripts_base and ROOM_MSG_TBL_LO/HI.
//   - room_width extraction and the trailing rom_bundle_load() call stay
//     in the MAIN wrapper: room_width is a MAIN DATA global (cart-shadowed
//     in 16K mode), and rom_bundle_load is its own ROM call into Bank 4
//     (nesting it here would unmap Bank 18 on its trampoline exit).
// On return, ROM_RESULT = 1 on success, 0 on bad bundle magic.
// ============================================================================

// Keep in sync with src/game/game.c (RoomInfo flag bits + bundle buffer).
#define ROM_PARAM_MOH (*(volatile u8*)0xCF06)    // PARAM_C (mask_offset_hi)
#define BUNDLE_RAM_BUFFER     0x0C20
#define RL_ROOM_FLAG_HAS_MASK    0x02
#define RL_ROOM_FLAG_ROMH_BUNDLE 0x04
#define RL_ROOM_FLAG_ROML_BUNDLE 0x40

// Copies the copier template to $0340 + patches mode bytes; lives in
// game/bundle_copier.s, linked into this bank image (MAIN's only caller
// moved here, so the single copy followed it).
extern void __fastcall__ install_bundle_copier(u8 use_romh);

// Run the bundle copier blob at $0340 from Bank-18 code.  The blob ends
// with cart-off + RTS, which would unmap our own instruction stream — so
// route through the $02AB rom_blob_call_restore trampoline (saves bank,
// JSRs the blob, re-enables cart on our bank).  Its JSR target is the
// $0300 loader-blob slot; retarget the operand to $0340 around the call.
// $02AB lives in low RAM, so the operand byte at $02AF is plain writable
// RAM even with the cart mapped.
static void call_bundle_blob(void) {
    POKE(0x02AF, 0x40);          // $02AE: JSR $0300 → JSR $0340
    ((void(*)(void))0x02AB)();
    POKE(0x02AF, 0x00);          // restore for the load_view blob calls
}

void roomload_load_bundle_impl(void)
{
    u8 bank = ROM_PARAM_BANK;
    u8 flags = ROM_PARAM_FLG;
    u8 moh = ROM_PARAM_MOH;
    u8 use_romh = (flags & RL_ROOM_FLAG_ROMH_BUNDLE) ? 1 : 0;
    u8 use_16kb = (flags & RL_ROOM_FLAG_ROML_BUNDLE) ? 1 : 0;

#if GAME_INPUT_MENU
    // An input menu (dlg_mode 2, vm_rom.c) lives as long as its room: back
    // to an ownerless dlg_mode 1, which game/dlg_cmd.s tears down next tick.
    if (PEEK(0x02DA) == 2) POKE(0x02DA, 1);
#endif

    // Install bundle copier at $0340 (ROML or ROMH variant), patch bank.
    install_bundle_copier(use_romh || use_16kb);
    POKE(0x0348, bank);  // Patch bank number
    // room_script_bank already 0 (cleared by game_change_room before call)

    // 16KB bundles: patch copier source to ROML ($80) instead of ROMH ($A0)
    if (use_16kb) {
        POKE(0x0356, 0x80);
    }

    // For ROMH bundles at non-zero offset: adjust copier source hi byte.
    // Maskless rooms may reuse mask_offset_hi as bundle ROMH page offset.
    // Store the offset at $3F9A for streaming ROM offset adjustment.
    POKE(0x3F9A, 0);  // Default: no bundle ROMH offset
    if (use_romh) {
        if (!(flags & RL_ROOM_FLAG_HAS_MASK) && moh) {
            POKE(0x0356, 0xA0 + moh);
            POKE(0x3F9A, moh);
        }
    }

    // ROM base hi offset: $20 for ROMH (data at $A000), $00 for 16KB (data at $8000)
    // Used by streaming setup and message table computation.
    if (use_16kb) {
        POKE(0x3F98, 0x00);
    } else {
        POKE(0x3F98, 0x20);
    }

    // Two-phase copy for ROMH/16KB bundles: first copy 1 page to read header,
    // then copy only the non-script portion if streaming is possible.
    // Bytecode streams from ROM via the existing fetch-ahead mechanism.
    if (use_romh || use_16kb) {
        POKE(0x0362, 1);  // Phase 1: 1 page for header
    }
    call_bundle_blob();

    // Verify bundle magic at $0C20
    if (PEEK(BUNDLE_RAM_BUFFER + 0) != 0x4D ||
        (PEEK(BUNDLE_RAM_BUFFER + 1) != 0x49 && PEEK(BUNDLE_RAM_BUFFER + 1) != 0x52) ||
        PEEK(BUNDLE_RAM_BUFFER + 2) != 0x36 || PEEK(BUNDLE_RAM_BUFFER + 3) != 0x34) {
        ROM_RESULT = 0;
        return;
    }

    // Phase 2 (ROMH only): determine copy size + set streaming state
    // Single asm block checks version/scripts, sets page count + streaming state,
    // then C calls the copier.
    if (use_romh || use_16kb) {
        __asm__("lda $0C24\n"       // bundle version
                "cmp #2\n"
                "bcc rsfull\n"      // version < 2: full copy
                "lda $0C3C\n"       // scripts_size lo
                "ora $0C3D\n"       // scripts_size hi
                "beq rsfull\n"      // no scripts: full copy
                // Streaming mode: set state + reduced page count
                "lda $0348\n"       // bank (patched in copier)
                "sta $CFE3\n"       // ROOM_SCRIPT_BANK
                "lda $0C3A\n"       // scripts_offset lo
                "sta $CFE4\n"       // ROOM_SCRIPT_ROM_OFF_LO
                "lda $0C3B\n"       // scripts_offset hi
                "clc\n adc $3F98\n" // + ROM base offset ($20=ROMH, $00=16KB ROML)
                "clc\n adc $3F9A\n" // + bundle ROMH page offset (0 for most rooms)
                "sta $CFE5\n"       // ROOM_SCRIPT_ROM_OFF_HI
                // pages = scripts_offset_hi + 1 (always rounds up)
                // Store at $3F99 for re-copy after load_view
                "lda $0C3B\n"
                "clc\n adc #1\n"
                "sta $3F99\n"       // save non-script page count
                "clv\n bvc rspage\n"
                "rsfull:\n"
                "lda #8\n"          // full copy: 8 pages (see bundle_copier.s
                                    // for the cap rationale — do NOT raise)
                "sta $3F99\n"       // also save for re-copy
                "rspage:\n"
                "sta $0362\n");     // patch copier page count
        call_bundle_blob();
        POKE(0x0362, 8);   // Restore default (8 pages)
    }

    // Extract script info from v2/v3 bundle header.
    // (room_width extraction happens in the MAIN wrapper after we return.)
    if (PEEK(BUNDLE_RAM_BUFFER + 4) >= 2) {
        room_entry_script = PEEK(BUNDLE_RAM_BUFFER + 22) | ((u16)PEEK(BUNDLE_RAM_BUFFER + 23) << 8);
        // exit_script offset (header bytes 24-25). Consumed by SECTION B.5
        // of game_change_room.s on the *next* room change.
        POKE(ROOM_EXIT_SCRIPT_LO, PEEK(BUNDLE_RAM_BUFFER + 24));
        POKE(ROOM_EXIT_SCRIPT_HI, PEEK(BUNDLE_RAM_BUFFER + 25));

        if (room_script_bank != 0) {
            // Streaming: scripts are in ROM, not RAM.
            // Compute message table ROM address for fetch_dialogue_message().
            // Message table sits at scripts_offset + scripts_size in the bundle.
            // $3F98 holds ROM base offset: $20 for ROMH (adds $2000), $00 for 16KB ROML.
            // $3F9A holds ROMH page offset (orphan bundles, 0 for most rooms).
            // name_helper ORs hi byte with $80 to get absolute ROM address.
            u16 scr_off, scr_sz, msg_tbl;
            room_scripts_base = 0;
            scr_off = PEEK(BUNDLE_RAM_BUFFER + 26);
            scr_off |= (u16)PEEK(BUNDLE_RAM_BUFFER + 27) << 8;
            scr_sz = PEEK(BUNDLE_RAM_BUFFER + 28);
            scr_sz |= (u16)PEEK(BUNDLE_RAM_BUFFER + 29) << 8;
            msg_tbl = scr_off + scr_sz + ((u16)PEEK(0x3F98) << 8) + ((u16)PEEK(0x3F9A) << 8);
            POKE(ROOM_MSG_TBL_LO, (u8)msg_tbl);
            POKE(ROOM_MSG_TBL_HI, (u8)(msg_tbl >> 8));
        } else {
            // Local (non-streaming) scripts in the RAM bundle.
            room_scripts_base = BUNDLE_RAM_BUFFER + (PEEK(BUNDLE_RAM_BUFFER + 26) | ((u16)PEEK(BUNDLE_RAM_BUFFER + 27) << 8));
            POKE(ROOM_MSG_TBL_LO, 0);
            POKE(ROOM_MSG_TBL_HI, 0);
        }
    } else {
        room_entry_script = 0xFFFF;
        POKE(ROOM_EXIT_SCRIPT_LO, 0xFF);
        POKE(ROOM_EXIT_SCRIPT_HI, 0xFF);
        room_scripts_base = 0;
        POKE(ROOM_MSG_TBL_LO, 0);
        POKE(ROOM_MSG_TBL_HI, 0);
    }

    ROM_RESULT = 1;
}
