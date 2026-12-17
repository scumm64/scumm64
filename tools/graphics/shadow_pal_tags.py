#!/usr/bin/env python3
"""Shadow-palette tag extractor (PROTOTYPE) — docs/plans/plan_shadow_palette.md.

SCUMM v3/v4 EGA games remap hardware palette slots at runtime with roomOps
sub-op 4 (`_shadowPalette[slot] = colour`: flashes, lightning, fades).  MI64
quantises EGA -> C64 at build time, so at runtime the EGA slot a C64 nibble
came from is gone, and a "C64 colour A -> B" lookup bleeds (room 89: EGA 3 and
EGA 11 both became C64 cyan, and EGA 8's dark grey shares C64 colour 11 with
the sky).  This tool recovers the provenance at build time: for every cell
colour nibble of the SHIPPED view it counts which EGA slots the nibble's
pixels came from, and tags the nibbles dominated by a slot the room's scripts
remap.  The engine (not written yet) walks the tags whenever the shadow
table changes:

    nibble = shadow[slot] == slot ? original : c64_of[shadow[slot]]

Restoring is the same walk with the identity table, so no RAM snapshot.

What it does now (room-local, single-screen and fullscreen views):
  1. slots: literal `slot` operands of roomOps-4 in the room's EN/EX/LS/OC
     scripts and every global they start (transitively); --slots overrides.
  2. decodes the shipped .view.zx2 (tools/third_party/dzx02) and checks it re-renders the
     shipped view.png pixel for pixel (bitpair 00 included).
  3. tags each nibble (screen hi = bitpair 01, screen lo = 10, colour RAM =
     11) whose dominant source slot is remapped; reports mixed nibbles and any
     remapped slot that sits on bitpair 00 ($D021, global).
  4. builds the per-room 16-entry EGA -> C64 table (dominant C64 colour of
     each slot present, else nearest in the room's curated C64 palette).
  5. encodes the prototype blob (format below), reports raw + zx02 size.
  6. --preview DIR: PNGs of the view under shadow states (identity, and each
     straight-line state the room scripts set), rendered from the tags alone.

Wide rooms (.wide columns) are not handled yet: their originals can be read
from the ROM columns, so they want a tags-only encoding (plan, step 3).

Blob format v0 (prototype; the engine format is decided in the plan):
    'S','P', 0 (version), nslots, slot[nslots], c64_of[16], count_lo, count_hi
    then per tagged cell, in screen order:
        delta     u8   cells since the previous entry (first: from cell 0);
                       255 = advance 255 with no entry (repeat as needed)
        classes   u8   bits 1-0 screen-hi, 3-2 screen-lo, 5-4 colour RAM:
                       0 = untouched, n = slot[n-1]   (needs nslots <= 3)
        orig_scr  u8   original screen byte   (only if screen-hi/lo tagged)
        orig_col  u8   original colour nibble (only if colour tagged)

Usage:
    SCUMM64_GAME=mi1-ega python3 tools/graphics/shadow_pal_tags.py --room 89 \\
        [--slots 3,10,11] [-o out.bin] [--preview DIR] [--json report.json]
"""

import argparse
import collections
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import bg_curation                      # noqa: E402
import scumm_reader as sr               # noqa: E402
from game_paths import GamePaths        # noqa: E402

DZX02 = TOOLS / "third_party" / "dzx02"

EGA_RGB = [(0, 0, 0), (0, 0, 170), (0, 170, 0), (0, 170, 170),
           (170, 0, 0), (170, 0, 170), (170, 85, 0), (170, 170, 170),
           (85, 85, 85), (85, 85, 255), (85, 255, 85), (85, 255, 255),
           (255, 85, 85), (255, 85, 255), (255, 255, 85), (255, 255, 255)]

NIB_NAMES = {1: "screen-hi", 2: "screen-lo", 3: "colour"}


# ---------------------------------------------------------------- scripts --

def _lit(op):
    return op.get("value") if isinstance(op, dict) and op.get("type") == "literal" else None


def remap_sites(room):
    """Literal slots remapped by the room's scripts and the globals they start.

    Returns (slots, states, variable_sites): states is a list of
    (script, {slot: colour}) straight-line runs between breakHeres with all
    literals — the preview uses them; variable_sites lists sites whose slot is
    not a literal (SC_147 style: every slot, needs the whole-view path)."""
    by_key, globals_ = {}, {}
    for kind, key, insts in sr.iter_all_scripts():
        if kind == "SC":
            globals_.setdefault(key[0], insts)
        elif key[0] == room:
            by_key.setdefault((kind, key), insts)

    todo = list(by_key.items())
    seen_sc = set()
    slots, states, variable = set(), [], []
    while todo:
        (kind, key), insts = todo.pop()
        name = f"{kind}{key}"
        run = {}
        for i in insts:
            t = i.get("type")
            if t in ("start_script", "chain_script"):
                n = _lit(i.get("script"))
                if n is not None and n not in seen_sc and n in globals_:
                    seen_sc.add(n)
                    todo.append((("SC", (n,)), globals_[n]))
            elif t == "room_ops" and (i.get("sub", 0) & 0x1F) == 4:
                slot, colour = _lit(i.get("b")), _lit(i.get("a"))
                if slot is None:
                    variable.append(name)
                    continue
                slots.add(slot)
                if colour is not None:
                    run[slot] = colour
            elif t in ("break_here", "delay", "stop", "jump") and run:
                states.append((name, dict(run)))
                run = {}
        if run:
            states.append((name, run))
    # keep non-identity, de-duplicated states
    uniq, out = set(), []
    for name, st in states:
        k = tuple(sorted(st.items()))
        if k not in uniq and any(s != c for s, c in st.items()):
            uniq.add(k)
            out.append((name, st))
    return slots, out, sorted(set(variable))


# ------------------------------------------------------------------- view --

def room_dir(gp, room):
    hits = sorted(gp.rooms.glob(f"room_{room:03d}_*"))
    if not hits:
        sys.exit(f"room {room}: no data/<game>/rooms/room_{room:03d}_* dir")
    return hits[0]


def dzx02(blob, tmp):
    src, dst = Path(tmp) / "in.zx2", Path(tmp) / "out.bin"
    src.write_bytes(blob)
    r = subprocess.run([str(DZX02), str(src), str(dst)],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return dst.read_bytes() if dst.exists() else b"", r.stderr.decode()


def decode_view(zx2):
    """(bitmap, screen, colour, bg, rows, fullscreen) of the shipped view."""
    with tempfile.TemporaryDirectory() as tmp:
        out, err = dzx02(zx2, tmp)
        if len(out) == 7201 and not err.strip():        # 18-row, one stream
            return out[:5760], out[5760:6480], out[6480:7200], out[7200] & 15, 18, False
        if len(out) == 8000:                            # fullscreen: 2 streams
            for k in range(1, len(zx2)):
                tail, err2 = dzx02(zx2[k:], tmp)
                if len(tail) == 2001 and "error" not in err2:
                    return out, tail[:1000], tail[1000:2000], tail[2000] & 15, 25, True
        sys.exit(f"view.zx2: unrecognised layout (first stream {len(out)} B, {err.strip()})")


def cell_colours(scr, col, bg, cell):
    s = scr[cell]
    return [bg, s >> 4, s & 15, col[cell] & 15]


def render(bm, scr, col, bg, rows, pal):
    img = Image.new("RGB", (320, rows * 8))
    px = img.load()
    for cell in range(rows * 40):
        cy, cx = divmod(cell, 40)
        cols = cell_colours(scr, col, bg, cell)
        for y in range(8):
            b = bm[cell * 8 + y]
            for p in range(4):
                c = pal[cols[(b >> (6 - 2 * p)) & 3]]
                X, Y = (cx * 4 + p) * 2, cy * 8 + y
                px[X, Y] = c
                px[X + 1, Y] = c
    return img


def check_against_view_png(bm, scr, col, bg, rows, view_png):
    """The decode must reproduce view.png up to a palette bijection."""
    v = Image.open(view_png)
    if v.mode != "P":
        v = v.convert("P")
    fwd, bad = {}, 0
    for cell in range(rows * 40):
        cy, cx = divmod(cell, 40)
        cols = cell_colours(scr, col, bg, cell)
        for y in range(8):
            b = bm[cell * 8 + y]
            for p in range(4):
                c64 = cols[(b >> (6 - 2 * p)) & 3]
                pi = v.getpixel(((cx * 4 + p) * 2, cy * 8 + y))
                if fwd.setdefault(c64, pi) != pi:
                    bad += 1
    return bad


# ------------------------------------------------------------- provenance --

def ega_source(room, rows):
    """The conversion's own starting art (after any RoomColor bake)."""
    arr = bg_curation.source_indices(room)
    if arr is None:
        sys.exit("no EGA-indexed source art for this room")
    h, w = arr.shape
    if w != 320:
        sys.exit(f"BM is {w} px wide: wide rooms are not handled yet")
    return arr[:min(h, rows * 8)].tolist()


def provenance(bm, scr, col, bg, rows, src):
    """counts[cell][bitpair] = Counter(ega slot -> source pixels)."""
    counts = []
    for cell in range(rows * 40):
        cy, cx = divmod(cell, 40)
        per = [collections.Counter() for _ in range(4)]
        for y in range(8):
            Y = cy * 8 + y
            if Y >= len(src):
                break
            b = bm[cell * 8 + y]
            for p in range(4):
                bp = (b >> (6 - 2 * p)) & 3
                X = (cx * 4 + p) * 2
                per[bp][src[Y][X]] += 1
                per[bp][src[Y][X + 1]] += 1
        counts.append(per)
    return counts


PURE_MIN = 32   # whole C64 px a slot needs before its room colour is trusted


def c64_table(bm, scr, col, bg, rows, src, pal):
    """EGA slot -> C64 colour.  The colour this room's conversion gave the
    slot's PURE pixels (both EGA px of the pair are that slot) when it has
    at least PURE_MIN of them; else the nearest RGB in the room's curated C64
    palette.  Counting straddling pairs too lets dithers vote: room 89's few
    green px are dithered against black, which made EGA 2 -> C64 black, and
    LS_200 flashes the faces with EGA 2."""
    hist = collections.defaultdict(collections.Counter)
    for cell in range(rows * 40):
        cy, cx = divmod(cell, 40)
        cols = cell_colours(scr, col, bg, cell)
        for y in range(8):
            Y = cy * 8 + y
            if Y >= len(src):
                break
            b = bm[cell * 8 + y]
            for p in range(4):
                a0, a1 = src[Y][(cx * 4 + p) * 2], src[Y][(cx * 4 + p) * 2 + 1]
                if a0 == a1:
                    hist[a0][cols[(b >> (6 - 2 * p)) & 3]] += 1
    table, how = [], []
    for slot in range(16):
        if sum(hist[slot].values()) >= PURE_MIN:
            table.append(hist[slot].most_common(1)[0][0])
            how.append("room")
        else:
            r, g, b = EGA_RGB[slot]
            table.append(min(range(16), key=lambda i: (pal[i][0] - r) ** 2 +
                             (pal[i][1] - g) ** 2 + (pal[i][2] - b) ** 2))
            how.append("nearest")
    return table, how, hist


WEAR_MIN = 0.25   # share a remapped slot needs to claim a nibble wearing its colour


def tag(counts, slots, scr, col, bg, table):
    """Per cell: {bitpair: slot} for the nibbles that stand for a remapped slot:
    the slot dominates the nibble's source pixels, OR the nibble wears the
    slot's C64 colour (table) and the slot supplies >= WEAR_MIN of them.
    The second rule catches EGA 1:1 dithers the C64 cannot hold at half the
    horizontal resolution: room 89's clothing is light cyan (11) on dark grey
    (8), the conversion drew it cyan, but grey wins the pixel count by a hair
    — dominance alone left those nibbles cyan while the light was off."""
    tags, mixed, on_bg = {}, [], 0
    for cell, per in enumerate(counts):
        cols = cell_colours(scr, col, bg, cell)
        for bp in range(4):
            if not per[bp]:
                continue
            total = sum(per[bp].values())
            in_s = sum(v for k, v in per[bp].items() if k in slots)
            if bp == 0:
                on_bg += in_s
                continue
            top = per[bp].most_common(1)[0][0]
            if top not in slots:
                worn = [k for k in slots if table[k] == cols[bp]
                        and per[bp][k] >= WEAR_MIN * total]
                top = max(worn, key=lambda k: per[bp][k]) if worn else None
            if top is not None:
                tags.setdefault(cell, {})[bp] = top
            if 0 < in_s < total:
                mixed.append((cell, bp, dict(per[bp])))
    return tags, mixed, on_bg


def accuracy(bm, rows, src, tags, slots):
    """Per C64 pixel (= two EGA pixels):
    pure  = both source pixels are the same remapped slot s
            -> hit if the pixel's nibble is tagged s, else miss;
    clean = neither source pixel is remapped
            -> spill if the nibble is tagged anyway;
    mixed = a pair straddling a remapped slot and something else (EGA
            dithers at a pitch the C64 cannot hold): either outcome is
            defensible, only counted."""
    hit = miss = spill = clean = mixed = 0
    for cell in range(rows * 40):
        cy, cx = divmod(cell, 40)
        t = tags.get(cell, {})
        for y in range(8):
            Y = cy * 8 + y
            if Y >= len(src):
                break
            b = bm[cell * 8 + y]
            for p in range(4):
                tagged = t.get((b >> (6 - 2 * p)) & 3)
                X = (cx * 4 + p) * 2
                a0, a1 = src[Y][X], src[Y][X + 1]
                if a0 == a1 and a0 in slots:
                    if tagged == a0:
                        hit += 1
                    else:
                        miss += 1
                elif a0 not in slots and a1 not in slots:
                    clean += 1
                    if tagged is not None:
                        spill += 1
                else:
                    mixed += 1
    return hit, miss, spill, clean, mixed


def render_ega(src, state):
    h, w = len(src), len(src[0])
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = EGA_RGB[state.get(src[y][x], src[y][x])]
    return img


def encode(tags, slots, table, scr, col):
    slot_list = sorted(slots)
    if len(slot_list) > 3:
        raise SystemExit("blob v0 packs 2-bit classes: > 3 slots needs v1")
    cls = {s: i + 1 for i, s in enumerate(slot_list)}
    body, prev = bytearray(), 0
    for cell in sorted(tags):
        d = cell - prev
        while d >= 255:
            body.append(255)
            d -= 255
        body.append(d)
        t = tags[cell]
        body.append(cls.get(t.get(1), 0) | cls.get(t.get(2), 0) << 2 | cls.get(t.get(3), 0) << 4)
        if 1 in t or 2 in t:
            body.append(scr[cell])
        if 3 in t:
            body.append(col[cell] & 15)
        prev = cell
    head = bytearray(b"SP") + bytes([0, len(slot_list)]) + bytes(slot_list)
    head += bytes(table) + bytes([len(tags) & 255, len(tags) >> 8])
    return bytes(head + body)


def decode_blob(blob):
    """Inverse of encode(): (slots, c64_of, tags, originals) — a reference for
    the engine walk, and the round-trip check in main()."""
    assert blob[:3] == b"SP\0"
    n = blob[3]
    slot_list = list(blob[4:4 + n])
    i = 4 + n
    table = list(blob[i:i + 16])
    count = blob[i + 16] | blob[i + 17] << 8
    i += 18
    tags, orig, cell = {}, {}, 0
    for _ in range(count):
        while blob[i] == 255:
            cell += 255
            i += 1
        cell += blob[i]
        c = blob[i + 1]
        i += 2
        t = {bp: slot_list[(c >> (2 * (bp - 1)) & 3) - 1]
             for bp in (1, 2, 3) if c >> (2 * (bp - 1)) & 3}
        o = {}
        if 1 in t or 2 in t:
            o["scr"] = blob[i]
            i += 1
        if 3 in t:
            o["col"] = blob[i]
            i += 1
        tags[cell], orig[cell] = t, o
    assert i == len(blob)
    return slot_list, table, tags, orig


def apply(tags, state, table, scr, col):
    """What the engine walk would write for shadow `state` {slot: colour}."""
    scr, col = bytearray(scr), bytearray(col)
    for cell, t in tags.items():
        for bp, slot in t.items():
            c = state.get(slot, slot)
            if c == slot:
                continue                      # identity: original stays
            v = table[c]
            if bp == 1:
                scr[cell] = (scr[cell] & 0x0F) | v << 4
            elif bp == 2:
                scr[cell] = (scr[cell] & 0xF0) | v
            else:
                col[cell] = v
    return bytes(scr), bytes(col)


def zx02_size(blob):
    with tempfile.TemporaryDirectory() as tmp:
        a, b = Path(tmp) / "a.bin", Path(tmp) / "a.zx2"
        a.write_bytes(blob)
        subprocess.run([str(TOOLS / "third_party" / "zx02"), "-f", str(a), str(b)],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return b.stat().st_size if b.exists() else None


# ------------------------------------------------------------------- main --

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--room", type=int, required=True)
    ap.add_argument("--slots", help="comma list; default: from the room's scripts")
    ap.add_argument("-o", "--out", help="write the v0 blob here")
    ap.add_argument("--json", help="write the report here")
    ap.add_argument("--preview", help="write preview PNGs into this dir")
    ap.add_argument("--state", action="append", default=[], metavar="S=C,..",
                    help="extra preview state, e.g. 3=2,10=2,11=2 (repeatable): "
                         "for runs whose colours are computed (room 89 LS_200)")
    args = ap.parse_args()

    gp = GamePaths()
    rdir = room_dir(gp, args.room)
    slots, states, variable = remap_sites(args.room)
    if args.slots:
        slots = {int(s) for s in args.slots.split(",")}
    if not slots:
        sys.exit(f"room {args.room}: no literal roomOps-4 slot in its scripts")

    bm, scr, col, bg, rows, fullscreen = decode_view(
        next(rdir.glob("*.view.zx2")).read_bytes())
    bad = check_against_view_png(bm, scr, col, bg, rows, rdir / "view.png")

    pal = bg_curation.C64_PALETTES[bg_curation.room_settings(args.room)["palette"]]

    src = ega_source(args.room, rows)
    counts = provenance(bm, scr, col, bg, rows, src)
    table, how, hist = c64_table(bm, scr, col, bg, rows, src, pal)
    tags, mixed, on_bg = tag(counts, slots, scr, col, bg, table)
    hit, miss, spill, clean, mixed_px = accuracy(bm, rows, src, tags, slots)
    for spec in args.state:
        states.append(("--state", {int(k): int(v) for k, v in
                                   (kv.split("=") for kv in spec.split(","))}))
    blob = encode(tags, slots, table, scr, col)
    _, table2, tags2, orig2 = decode_blob(blob)
    assert table2 == table and tags2 == tags, "blob round trip"
    assert all(o.get("scr", scr[c]) == scr[c] and o.get("col", col[c] & 15) == col[c] & 15
               for c, o in orig2.items()), "blob originals"
    nib = collections.Counter(bp for t in tags.values() for bp in t)

    rep = {
        "room": args.room, "view": "fullscreen" if fullscreen else "18-row",
        "decode_mismatch_px": bad, "slots": sorted(slots),
        "variable_slot_sites": variable,
        "cells_tagged": len(tags), "cells_total": rows * 40,
        "nibbles": {NIB_NAMES[k]: nib[k] for k in (1, 2, 3)},
        "mixed_nibbles": len(mixed),
        "c64_px": {"pure_hit": hit, "pure_miss": miss, "spill": spill,
                   "clean": clean, "mixed": mixed_px},
        "remapped_px_on_bitpair00": on_bg,
        "blob_bytes": len(blob), "blob_zx02_bytes": zx02_size(blob),
        "c64_of": table, "c64_of_source": how,
        "slot_c64_hist": {s: dict(hist[s].most_common(4)) for s in sorted(slots)},
        "states": [{"script": n, "state": st} for n, st in states],
    }
    print(f"room {args.room} ({rep['view']}, {rdir.name})")
    print(f"  decode vs view.png: {bad} mismatched px")
    print(f"  slots {rep['slots']}" + (f"; variable-slot sites {variable}" if variable else ""))
    print(f"  tagged {len(tags)}/{rows * 40} cells; nibbles {rep['nibbles']}; "
          f"remapped EGA px on bitpair 00 ($D021): {on_bg}")
    tot = hit + miss
    print(f"  C64 px wholly from a remapped slot: {hit}/{tot} follow the remap "
          f"({100 * hit / max(tot, 1):.1f}%); px from other slots dragged "
          f"along: {spill} ({100 * spill / max(tot, 1):.1f}% of the remapped "
          f"area); straddling px: {mixed_px}")
    print(f"  blob {len(blob)} B raw, {rep['blob_zx02_bytes']} B zx02")
    print("  c64_of: " + " ".join(f"{i}:{c}{'' if h == 'room' else '*'}"
                                  for i, (c, h) in enumerate(zip(table, how)))
          + "   (* = nearest: < PURE_MIN whole px in the room)")
    for s in sorted(slots):
        print(f"  EGA {s:2} -> C64 {dict(hist[s].most_common(4))}")
    for n, st in states:
        print(f"  state {n}: " + ", ".join(f"slot {k} <- {v} (C64 {table[v]})"
                                           for k, v in sorted(st.items())))

    if args.out:
        Path(args.out).write_bytes(blob)
    if args.json:
        Path(args.json).write_text(json.dumps(rep, indent=1))
    if args.preview:
        d = Path(args.preview)
        d.mkdir(parents=True, exist_ok=True)
        render(bm, scr, col, bg, rows, pal).save(d / f"room{args.room:03d}_identity.png")
        render_ega(src, {}).save(d / f"room{args.room:03d}_identity_ega.png")
        for k, (n, st) in enumerate(states):
            s2, c2 = apply(tags, st, table, scr, col)
            render(bm, s2, c2, bg, rows, pal).save(d / f"room{args.room:03d}_state{k}.png")
            render_ega(src, st).save(d / f"room{args.room:03d}_state{k}_ega.png")
        print(f"  previews: {d}")


if __name__ == "__main__":
    main()
