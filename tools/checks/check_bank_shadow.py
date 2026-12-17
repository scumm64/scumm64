#!/usr/bin/env python3
"""EasyFlash bank-shadow discipline checker.

$DE00/$DE02 are write-only; the SID music IRQ restores the interrupted
banking state from the soft shadows at $DF00/$DF01 (rom/efshadow.inc).
This checker keeps the writer inventory exhaustive: it scans src/ for
every store to the EasyFlash registers (symbolic, literal, and
.byte-encoded template forms) and fails if a site appears that is not in
the audited inventory below.  Every inventory entry names its rule:

  shadowed       shadow written immediately before the hardware store
  sei-covered    executes only with I=1 and exits cart-off (rule 3)
  irq-internal   runs inside the music IRQ; epilogue restores from
                 shadows (rule 4)
  boot           pre-IRQ-arming single-threaded startup
  dead           not reachable from any live code path

Run after ANY change touching $DE00/$DE02 (same policy as
check_mem_collisions.py).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import os
import re
import sys

SRC = os.path.join(str(TOOLS), "..", "src")

# (file, count, rule, note) — expected number of matches per file.
# A count change means a writer was added/removed: re-audit, then update.
INVENTORY = {
    "util/ef_startup_cc65.s":  (8,  "boot",        "SEI'd startup copy loops; shadows seeded by main()"),
    "rom/romcall_asm.s":       (32, "mixed",       "trampoline entry = shadowed; ef_romcall_exit = shadowed; "
                                                   "all other blocks SEI'd + cart-off exits (rule 3); "
                                                   "blob-template CLIs removed 2026-07-06; "
                                                   "27->30 on 2026-09-02: the MAINCALL blob template adds 3 "
                                                   "$DE00/$DE02 stores (cart-off, bank-17, 16K).  AUDITED: all "
                                                   "three write EF_MODE_SHADOW/EF_BANK_SHADOW immediately "
                                                   "BEFORE the hardware register (rule 1), and the trampoline "
                                                   "runs under the $0200 trampoline's SEI with an explicit SEI "
                                                   "after the callee returns (rule 3).  30->32 (audited "
                                                   "2026-12-17): eval_classofis's class-24 store lookup maps "
                                                   "Bank 18 inside its existing php/sei block and leaves by "
                                                   "the block's cart-off exits (rule 3; callers enter "
                                                   "cart-off: the main loop, or the VM via the MAINCALL blob)"),
    "gfx/mask_sprite.s":       (4,  "shadowed",    "loader stub: shadow-first stores (2026-10-15) — it runs "
                                                   "inside the actor-bank IRQ window (rom_dispatch.s), I=0"),
    "game/obj_class.s":        (7,  "sei-covered", "SEI'd blocks, cart-off before CLI"),
    "game/sprite_rom.s":       (23, "sei-covered", "LOWCODE helpers, SEI/CLI-bracketed, cart-off or "
                                                   "restore-module-bank exits"),
    "game/bundle_copier.s":    (3,  "sei-covered", "$0340 copier: Bank-18 caller under trampoline SEI; "
                                                   "MAIN caller SEI-bracketed in game_change_room.s"),
    "game/roomload_rom.c":     (2,  "sei-covered", "$1A00 stub heal template bytes (install-time data); "
                                                   "stub runs under trampoline SEI"),
    "gfx/objimg_draw.s":       (7,  "shadowed",    "music window 2026-11-14: CLI after setup when the caller "
                                                   "had I=0; every bank/mode store shadow-first; @done SEIs, "
                                                   "restores the caller's shadows (bank written to hw too) "
                                                   "and goes cart-off"),
    "gfx/scroll_rom.s":        (9,  "mixed",       "column helper at $0A00 (4) and the lights stub at $0B00 "
                                                   "(2): reached only from load_wide_col / light_col, ROM "
                                                   "calls scroll_dispatch opens no IRQ window for, so "
                                                   "trampoline SEI (rule 3); speedcode bank flips h_spd_* "
                                                   "(3): shadow-first.  (The mask helper's 4 stores moved "
                                                   "to gfx/mask_wide_rom.s.)"),
    "gfx/mask_wide_rom.s":     (4,  "shadowed",    "wide-mask RAM helper: bank and mode shadow-first on map "
                                                   "and on the return to bank 8"),
    "game/ui_verbimg.s":       (7,  "shadowed",    "verb images: map_bank and every cart-off exit write the "
                                                   "shadow first; the redraw wrapper restores the caller's "
                                                   "shadows and hardware under SEI"),
    "game/actor_scale.s":      (3,  "sei-covered", "actor_scale_tier: php/sei, bank 8, cart-off before plp; "
                                                   "its one caller (ego_setup_scale, MAIN) runs cart-off"),
    "util/boot0.s":            (3,  "boot",        "HITAIL head copy before any IRQ source is armed, I=1, "
                                                   "ends cart-off"),
    "game/game.c":             (3,  "sei-covered", "get_room_info + msg-fetch blocks: SEI'd, cart-off + CLI.  "
                                                   "5->3 on 2026-09-02: the two remaining matches were the COI "
                                                   "wrapper's POKE'd template bytes, and that install moved to "
                                                   "install_trampoline (rom/romcall_asm.s) as the MAINCALL blob"),
    "tools/build/build_crt.py": (6,  "sei-covered", "bank-3 ROMH loader-blob hex (fullscreen_loader 3, "
                                                   "rom_copier 2, view_loader's exit 1); CLI bytes removed "
                                                   "— verified by check_blobs() below"),
    # SID driver (plan_sid_audio M1): IRQ-internal flips are rule-4 exempt —
    # the IRQ stub's epilogue restores the hardware FROM the shadows, so
    # nothing inside the IRQ may touch them.
    "snd/snd_irq.s":           (12, "irq-internal", "IRQ body map/restore (4) + SFX record fetch data-bank flips (2, "
                                                    "the Format A JUMP flip retired 2026-10-13) + Format B byte read "
                                                    "fmtb_read_ram map/restore (2, same IRQ/SEI'd context, undone "
                                                    "before RTS); main pump (4) is SEI'd + restores FROM shadows "
                                                    "(M2-pre). M2: dev-start hook is now a mailbox push"),
    "snd/snd_rom.s":           (0,  "irq-internal", "driver reaches RAM via SND_FETCH_VEC / FMTB_READ_VEC; no EF stores"),
    "snd/fmtb_core.s":         (0,  "irq-internal", "Format B core writes SID registers only (bytes via FMTB_READ_VEC)"),
    "snd/sid_stream_core.s":   (0,  "irq-internal", "core writes SID registers only"),
}

STORE_RE = re.compile(
    r"(?:"
    r"\bst[axy]\s+(?:\$DE0[02]|EASYFLASH_(?:BANK|CONTROL|CTRL))\b"   # asm stores
    r"|\.byte\s+\$8D,\s*\$0[02],\s*\$DE"                             # template STA abs
    r"|0x8D,\s*0x0[02],\s*0xDE"                                      # C template bytes
    r")",
    re.IGNORECASE)

COMMENT_RE = re.compile(r"^\s*(?:;|//)")


def scan_file(path):
    hits = []
    with open(path, errors="replace") as f:
        for i, line in enumerate(f, 1):
            if COMMENT_RE.match(line):
                continue
            if path.endswith(".py") and line.lstrip().startswith("#"):
                continue
            code = line.split(";")[0] if path.endswith(".s") else line
            if STORE_RE.search(code):
                hits.append(i)
    return hits


def check_blobs():
    """The bank-3 ROMH loader blobs in build_crt.py: verify their EF stores
    and, critically, that no $58 (CLI) byte survives in any of them — the
    2026-07-06 M1 change replaced them with NOP ($EA)."""
    path = os.path.join(str(TOOLS), "build", "build_crt.py")
    with open(path) as f:
        text = f.read()
    errs = []
    for name in ("fullscreen_loader_blob", "rom_copier_blob", "_view_loader_exit"):
        m = re.search(name + r"\s*=\s*bytes\(\[(.*?)\]\)", text, re.S)
        if not m:
            errs.append(f"{name}: not found in build_crt.py")
            continue
        body = re.sub(r"#.*", "", m.group(1))
        blob = bytes(int(t, 16) for t in re.findall(r"0x[0-9A-Fa-f]{2}", body))
        if 0x58 in blob:
            errs.append(f"{name}: contains a CLI byte ($58 at offset "
                        f"{blob.index(0x58)}) — blobs must not enable IRQs "
                        "while $0314 holds blob bytes (plan_sid_audio §6.3)")
        # each blob may set bank/mode but must end cart-off before RTS
        if bytes([0xA9, 0x04, 0x8D, 0x02, 0xDE]) not in blob and \
           name in ("rom_copier_blob", "_view_loader_exit"):
            errs.append(f"{name}: cart-off epilogue not found")
    return errs


def main():
    errors = []
    for rel, (expected, rule, note) in sorted(INVENTORY.items()):
        # Keys are src/-relative, or repository-relative from tools/.
        path = os.path.join(SRC, "..", rel) if rel.startswith("tools/") else \
            os.path.join(SRC, rel)
        if not os.path.exists(path):
            if expected:
                errors.append(f"{rel}: inventoried but missing")
            continue
        hits = scan_file(path)
        if len(hits) != expected:
            errors.append(
                f"{rel}: {len(hits)} EF-register store(s) at lines "
                f"{hits}, inventory says {expected} [{rule}] — a writer "
                "was added or removed; RE-AUDIT against rom/efshadow.inc "
                "and update INVENTORY")

    # any file with stores that isn't inventoried at all?
    for root, dirs, files in os.walk(SRC):
        dirs[:] = [d for d in dirs if d not in ("deprecated", "node_modules",
                                                "oscar64-main", "__pycache__")]
        for fn in files:
            if not fn.endswith((".s", ".c")):
                continue
            p = os.path.join(root, fn)
            rel = os.path.relpath(p, SRC).replace(os.sep, "/")
            if rel in INVENTORY:
                continue
            hits = scan_file(p)
            if hits:
                errors.append(
                    f"{rel}: UNINVENTORIED EF-register store(s) at lines "
                    f"{hits} — audit against rom/efshadow.inc and add to "
                    "INVENTORY")

    errors += check_blobs()

    if errors:
        print("check_bank_shadow: FAIL")
        for e in errors:
            print("  " + e)
        return 1
    print("check_bank_shadow: OK — writer inventory matches the audit")
    return 0


if __name__ == "__main__":
    sys.exit(main())
