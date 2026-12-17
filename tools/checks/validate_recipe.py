#!/usr/bin/env python3
"""Validators for a resolved build (docs/archive/plan_vanilla_and_recipes.md M7).

  python3 tools/checks/validate_recipe.py glyphs     # every character the game prints exists in the panel font
  python3 tools/checks/validate_recipe.py verbs      # verb labels fit their columns in the panel font
  python3 tools/checks/validate_recipe.py sid        # authored PSIDs carry a valid sidecar
  python3 tools/checks/validate_recipe.py budget     # each built cart's free space (after make)
  python3 tools/checks/validate_recipe.py all

They check what the build resolves for the active stack (SCUMM64_RECIPES,
SCUMM64_VANILLA, SCUMM64_WITHOUT, as in make), so a language recipe that adds
glyphs or re-lays the panel is checked with them applied.  Exit status 1
when a check fails.

glyphs reads the converted text (room messages, global-script messages,
object names) and skips the bytes the engine interprets instead of drawing:
0xFE newline, 0xFF wait, 0xFA hard space, a leading 0x02 (pre-wrapped
message), and 0x01 + the following byte (a printed variable).  For an input
whose game.json charset is cp437 (a translated release) the converter keeps
each accented letter the font draws and folds the rest to plain letters
(scumm2mi64/game_config.cp437_text), so the report names which it keeps;
any other input folds the few it has as it always did.

verbs reads the verb table SC_022 sets up (source patches applied), takes
each verb that is not switched off there, and measures its label in the
panel font from its 8-pixel cell (4 fat pixels): within a row (same y) a
label must end before the next column starts, and the last one before
game.json "verb_grid_right" (MI1: the inventory arrows at fat pixel 88),
else the screen edge (160 fat pixels).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import glob
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(TOOLS))
from game_paths import GamePaths, add_game_arg  # noqa: E402

SKIP = {0xFE, 0xFF, 0xFA}
SCREEN_FAT_PX = 160


def drawn_codes(text):
    """The character codes the renderer draws from one converted message."""
    b = [ord(c) for c in text]
    out, i = [], 0
    if b and b[0] == 0x02:
        i = 1
    while i < len(b):
        c = b[i]
        if c == 0x01:
            i += 2
            continue
        if c not in SKIP:
            out.append(c)
        i += 1
    return out


def global_messages(gp):
    out = []
    gdir = gp.base / "global_scripts"
    idxf, binf = gdir / "index.json", gdir / "global_scripts.bin"
    if not (idxf.exists() and binf.exists()):
        return out
    idx = json.loads(idxf.read_text())
    blob = binf.read_bytes()
    first = min(e["bank"] for e in idx.values())
    for sid, e in idx.items():
        if not e.get("messages"):
            continue
        # build_global_scripts.build_message_table: [count: 1 byte], or for
        # more than 255 messages [0x00][count: 2 bytes]; then 2-byte offsets
        # (from the first string) and NUL-terminated strings.
        base = (e["bank"] - first) * 16384 + e["offset"] + e["msg_off"]
        n, hdr = blob[base], 1
        if n == 0:
            n, hdr = struct.unpack_from("<H", blob, base + 1)[0], 3
        offs = struct.unpack_from(f"<{n}H", blob, base + hdr)
        start = base + hdr + 2 * n
        for o in offs:
            s = blob[start + o:blob.index(b"\0", start + o)]
            out.append((f"SC_{int(sid):03d}", s.decode("latin-1")))
    return out


def all_text(gp):
    """[(where, text)] for every converted message and object name."""
    out = []
    for f in sorted(glob.glob(str(gp.rooms / "room_*" / "scripts.json"))):
        room = Path(f).parent.name
        for m in json.loads(Path(f).read_text()).get("messages", []):
            out.append((room, m))
    out += global_messages(gp)
    for f in sorted(glob.glob(str(gp.rooms / "room_*" / "objects.json"))):
        room = Path(f).parent.name
        d = json.loads(Path(f).read_text())
        for o in (d if isinstance(d, list) else d.get("objects", [])):
            if isinstance(o, dict) and o.get("name"):
                out.append((f"{room} object {o.get('id')}", o["name"]))
    return out


def font_codes(gp):
    from gen_ui_font import parse_font, runtime_advances
    path = gp.ui_font_path()
    if path is None or not path.exists():
        return None, path
    # keyed by the codes converted text holds (accented letters renumbered
    # compactly, gen_ui_font.ext_code_map)
    return runtime_advances(parse_font(str(path))), path


def check_glyphs(gp):
    font, path = font_codes(gp)
    if font is None:
        print(f"glyphs: no panel font file for {gp.game} ({path}; the default is "
              f"drafted by make derived); nothing to check")
        return True
    missing = {}
    texts = all_text(gp)
    for where, text in texts:
        for c in drawn_codes(text):
            if c not in font:
                missing.setdefault(c, []).append((where, text))
    print(f"glyphs: {len(texts)} texts against {path} ({len(font)} glyphs)")
    from scumm2mi64.game_config import cp437_text
    table = cp437_text()
    if table:
        kept = sorted(c for c, v in table.items() if len(v) == 1 and ord(v) >= 0x80)
        print(f"  input {gp.input_id()} (cp437): the font draws {len(kept)} accented "
              f"letter(s) ({' '.join(f'{c:02x}' for c in kept) or 'none'}); the converter "
              f"folds the others to plain letters (re-run make derived after a glyph change)")
    for c, hits in sorted(missing.items(), key=lambda kv: -len(kv[1])):
        where, text = hits[0]
        print(f"  MISSING 0x{c:02x} {chr(c)!r}: {len(hits)} use(s), e.g. {where}: {text[:70]!r}")
    if not missing:
        print("  OK: every drawn character has a glyph")
    return not missing


def verb_table(gp):
    import scumm_reader as sr
    from source_patches import dmp_bytes
    hits = sorted(gp.unpacked.glob("DISK*/LE/LF_*/SC_022.dmp"))
    if not hits:
        return []
    verbs = {}
    data = dmp_bytes(hits[0])
    for ins in sr.disasm(data[6:], gp.game):   # skip the block header (size, "SC")
        if ins.get("type") != "verb_ops" or ins.get("verb", {}).get("type") != "literal":
            continue
        v = verbs.setdefault(ins["verb"]["value"], {"id": ins["verb"]["value"]})
        for op in ins.get("ops", []):
            if "name" in op:
                v["name"] = op["name"]
            if op.get("sub") == 5 and op["x"].get("type") == "literal":
                v["x"], v["y"] = op["x"]["value"], op["y"]["value"]
            if op.get("off"):
                v["off"] = True
            if op.get("on"):
                v.pop("off", None)
    return [v for v in verbs.values() if "x" in v and "name" in v and not v.get("off")]


def check_verbs(gp):
    font, path = font_codes(gp)
    if font is None:
        print(f"verbs: no panel font file ({path}; the default is drafted by "
              f"make derived); nothing to check")
        return True
    verbs = verb_table(gp)
    if not verbs:
        print("verbs: no SC_022 verb table found; nothing to check")
        return True
    # A label starts on its 8-SCUMM-pixel cell (4 fat pixels): x=100 is cell
    # 12 = fat pixel 48, x=112 cell 14 = 56 (the source patch that moved
    # column 3 says so in those terms).
    def col(x):
        return (x // 8) * 4

    def width(s):
        # font_codes() gives runtime_advances: code -> advance in fat pixels
        return sum(font.get(ord(ch), 0) for ch in s)
    right = gp.manifest().get("verb_grid_right", SCREEN_FAT_PX)
    rows, bad = {}, 0
    for v in verbs:
        rows.setdefault(v["y"], []).append(v)
    print(f"verbs: {len(verbs)} visible labels in {len(rows)} row(s), panel font {path.name}")
    for y in sorted(rows):
        row = sorted(rows[y], key=lambda v: v["x"])
        for i, v in enumerate(row):
            x = col(v["x"])
            end = x + width(v["name"])
            limit = col(row[i + 1]["x"]) if i + 1 < len(row) else right
            if end > limit:
                bad += 1
                print(f"  OVERLAP y={y}: verb {v['id']} {v['name']!r} at x={x} ends at {end}, "
                      f"{'next column' if i + 1 < len(row) else 'grid edge'} at {limit} "
                      f"({end - limit} fat px over)")
    if not bad:
        print("  OK: every label fits its column")
    return not bad


SIDECAR_KEYS = {"frames", "loop_frame", "timer_rate", "steal_voice", "song", "comment"}


def check_sid(gp):
    """Every authored PSID (a .sid under data/<game>/sid/ or a recipe) has a
    sidecar that follows the schema in tools/audio/sid2stream.py."""
    files = sorted(set(gp.base.glob("sid/**/*.sid")) |
                   {p for rd in gp.recipe_dirs() for p in rd.glob("**/*.sid")})
    bad = 0
    for sid in files:
        problems = []
        side = Path(str(sid) + ".json")
        if not side.exists():
            problems.append("no sidecar")
        else:
            d = json.loads(side.read_text())
            unknown = sorted(set(d) - SIDECAR_KEYS)
            if unknown:
                problems.append(f"unknown key(s) {unknown}")
            n = d.get("frames")
            if not (isinstance(n, int) and n > 0):
                problems.append("frames must be an int > 0")
            lf = d.get("loop_frame")
            if lf is not None and not (isinstance(lf, int) and isinstance(n, int) and 0 <= lf < n):
                problems.append("loop_frame must be null or 0 <= loop_frame < frames")
            tr = d.get("timer_rate", 0.0)
            if not (isinstance(tr, (int, float)) and tr >= 0):
                problems.append("timer_rate must be >= 0")
            if d.get("steal_voice", 2) not in (0, 1, 2):
                problems.append("steal_voice must be 0, 1 or 2")
            raw = sid.read_bytes()
            songs = struct.unpack_from(">H", raw, 0x0E)[0] if raw[:4] in (b"PSID", b"RSID") else 0
            if not songs:
                problems.append("not a PSID/RSID file")
            elif "song" in d and not (isinstance(d["song"], int) and 1 <= d["song"] <= songs):
                problems.append(f"song must be 1..{songs}")
        rel = sid.relative_to(gp.root)
        if problems:
            bad += 1
            print(f"  BAD {rel}: {'; '.join(problems)}")
    print(f"sid: {len(files)} PSID file(s), {bad} with sidecar problems")
    return not bad


def check_budget(gp):
    carts = [c["id"] for c in gp.manifest().get("carts", [])] or ["cart1"]
    ok = True
    for c in carts:
        f = gp.root / "build" / gp.game / f"{c}.freemap.json"
        if not f.exists():
            print(f"budget: {c}: not built")
            continue
        d = json.loads(f.read_text())
        left = d.get("leftover")
        if isinstance(left, list):          # [[bank, offset, size], ...]
            left = sum(g[-1] for g in left)
        print(f"budget: {c}: {left} B free after packing ({f.name})")
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    add_game_arg(ap)
    ap.add_argument("check", choices=["glyphs", "verbs", "sid", "budget", "all"])
    args = ap.parse_args()
    gp = GamePaths(getattr(args, "game", None))
    checks = {"glyphs": check_glyphs, "verbs": check_verbs, "sid": check_sid,
              "budget": check_budget}
    names = list(checks) if args.check == "all" else [args.check]
    ok = all([checks[n](gp) for n in names])
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
