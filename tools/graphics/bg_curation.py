#!/usr/bin/env python3
"""
Per-room background-conversion curation: the ONE place that says how a room's
original art becomes a C64 multicolour bitmap.

    data/<game>/bg_curation.json
    {
      "defaults": { ...game-wide knobs, optional... },
      "rooms": { "17": {"colorspace": "yuv", "bgcolor": 0, "_why": "..."}, ... }
    }

Every knob below is applied by the two art paths that must agree cell for
cell — the room view (convert_room.convert_view_image, via `convert_view`)
and every image baked onto it (gen_object_patches.quantize_and_encode, inside
a room_quant() block).  The curation GUI (tools/curation/curate.py, "Backgrounds" tab)
edits this file and then regenerates the room's intermediate files, so after a
save all that is left is `make`.

Knobs (DIMENSIONS has the choices and defaults the GUI shows):

  palette        the C64 palette retropixels matches against (-p).  Only
                 decides WHICH C64 colour each pixel gets — the machine shows
                 its own colours.  pepto's blues are dull, so saturated EGA
                 blues dither into light blue / cyan / purple (room 083).
  colorspace     retropixels' colour-matching space (-c).  The perceptual xyz
                 matches EGA light cyan to WHITE (rooms 017/087 lost their sky).
  dither_mode    retropixels -d: none / bayer2x2 / bayer4x4 / bayer8x8.
  dither_radius  retropixels -r: 0 (none) .. 64 (heavy); 32 is its default.
  brightness     pre-quantize adjustments of the source art (1.0 = untouched),
  contrast       the way retropixels online exposes them; applied to the EGA
  saturation     RGB before matching, so they move which C64 colour wins.
  pins           {EGA index: C64 colour}: every pixel of that EGA colour is
                 replaced by the exact C64 colour before matching, overriding
                 the perceptual match outright (dither can still nudge it
                 unless dither_radius is 0).  EGA-sourced games only.
  bgcolor        the $D021 policy for single-screen rooms:
                   absent  legacy — png2prg picks bitpair 00, the cart stores 0
                   "auto"  store png2prg's own pick (it fills the whole screen,
                           UI and border included)
                   0..15   encode AGAINST this colour (pushes a sky held in
                           bitpair 00 into the colour attributes instead)
                 Wide rooms ignore it: the wide loader pins $D021 to black.

One knob is not a quantizer setting and has no GUI control; set_room keeps it
as it is (PASSTHROUGH):

  zplane_objects [object id, ...]: OR each object's OWN z-plane into the
                 room's z-plane at the object's position (convert_room.py).
                 SCUMM writes an object's z-plane into the room mask when it
                 draws the object; SCUMM64 draws object images without touching
                 the mask, so a room whose masking only exists while such an
                 object is shown bakes it in.  Only right when nothing in the
                 room is clipped while the object is NOT shown (Loom room 1:
                 object 152 is the LOOM logo; its z-plane is what shows the
                 AlwaysClip swans of LS_210 only through the letters, and the
                 room's other actors are NeverClip).

Room-independent RoomColor bakes stay in game.json "room_color_bake" (they are
facts about the game's scripts, not conversion taste) and are applied BEFORE
everything here.

Legacy: regenerate_rooms.sh recipes that still carry COLORSPACE_YUV_ROOMS /
PALETTE_ROOMS / BGCOLOR_FORCED_ROOMS lists are honoured underneath the JSON
(a JSON room entry wins), so games that have not migrated keep converting
exactly as before.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import json
import re
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageEnhance

TOOLS = TOOLS

PALETTES = ["pepto", "PALette", "colodore", "deekay"]
COLORSPACES = ["xyz", "yuv", "rgb", "rainbow", "ycbcr", "lab", "oklab"]
DITHER_MODES = ["bayer4x4", "bayer2x2", "bayer8x8", "none"]
PASSTHROUGH = ("zplane_objects",)   # room keys set_room keeps untouched

# What the conversion did before this file existed: the values that leave a
# room byte-for-byte as it was.  retropixels' own defaults except the palette
# (SCUMM64 has always passed -p pepto).
NEUTRAL = {
    "palette": "pepto",
    "colorspace": "xyz",
    "dither_mode": "bayer4x4",
    "dither_radius": 32,
    "brightness": 1.0,
    "contrast": 1.0,
    "saturation": 1.0,
    "pins": {},
    "bgcolor": None,
}

DIMENSIONS = [
    {"key": "palette", "label": "match palette", "kind": "choice", "choices": PALETTES,
     "help": "C64 palette retropixels matches the art against (-p). Picks WHICH "
             "C64 colour wins; the machine always shows its own colours."},
    {"key": "colorspace", "label": "colour space", "kind": "choice", "choices": COLORSPACES,
     "help": "retropixels colour-matching space (-c). xyz is perceptual and turns "
             "EGA light cyan white; yuv/rgb keep it cyan."},
    {"key": "dither_mode", "label": "dither", "kind": "choice", "choices": DITHER_MODES,
     "help": "Ordered-dither matrix (-d)."},
    {"key": "dither_radius", "label": "dither radius", "kind": "int", "min": 0, "max": 64,
     "help": "0 = no dithering, 64 = heavy (-r)."},
    {"key": "brightness", "label": "brightness", "kind": "float", "min": 0.5, "max": 1.5, "step": 0.05,
     "help": "Source brightness before matching (1.0 = untouched)."},
    {"key": "contrast", "label": "contrast", "kind": "float", "min": 0.5, "max": 1.5, "step": 0.05,
     "help": "Source contrast before matching (1.0 = untouched)."},
    {"key": "saturation", "label": "saturation", "kind": "float", "min": 0.0, "max": 2.0, "step": 0.05,
     "help": "Source saturation before matching (1.0 = untouched)."},
    {"key": "bgcolor", "label": "background $D021", "kind": "bgcolor",
     "help": "legacy: png2prg picks bitpair 00, the cart stores black. auto: store "
             "png2prg's pick (paints UI + border too). 0-15: encode against that colour."},
    {"key": "pins", "label": "EGA colour pins", "kind": "pins",
     "help": "Force an EGA colour to an exact C64 colour before matching."},
]

# retropixels-core profiles/Palettes.js, for pins and for the preview display.
C64_PALETTES = {
    "colodore": [(0, 0, 0), (255, 255, 255), (0x81, 0x33, 0x38), (0x75, 0xce, 0xc8),
                 (0x8e, 0x3c, 0x97), (0x56, 0xac, 0x4d), (0x2e, 0x2c, 0x9b), (0xed, 0xf0, 0x71),
                 (0x8e, 0x50, 0x29), (0x55, 0x38, 0x00), (0xc4, 0x6c, 0x71), (0x4a, 0x4a, 0x4a),
                 (0x7b, 0x7b, 0x7b), (0xa9, 0xff, 0x9f), (0x70, 0x6e, 0xeb), (0xb2, 0xb2, 0xb2)],
    "pepto": [(0, 0, 0), (255, 255, 255), (0x68, 0x37, 0x2b), (0x70, 0xa4, 0xb2),
              (0x6f, 0x3d, 0x86), (0x58, 0x8d, 0x43), (0x35, 0x28, 0x79), (0xb8, 0xc7, 0x6f),
              (0x6f, 0x4f, 0x25), (0x43, 0x39, 0x00), (0x9a, 0x67, 0x59), (0x44, 0x44, 0x44),
              (0x6c, 0x6c, 0x6c), (0x9a, 0xd2, 0x84), (0x6c, 0x5e, 0xb5), (0x95, 0x95, 0x95)],
    "deekay": [(0, 0, 0), (255, 255, 255), (0x88, 0x20, 0x00), (0x68, 0xd0, 0xa8),
               (0xa8, 0x38, 0xa0), (0x50, 0xb8, 0x43), (0x18, 0x10, 0x90), (0xf0, 0xe8, 0x58),
               (0xa0, 0x48, 0x00), (0x47, 0x2b, 0x1b), (0xc8, 0x78, 0x70), (0x48, 0x48, 0x48),
               (0x80, 0x80, 0x80), (0x98, 0xff, 0x98), (0x50, 0x90, 0xd0), (0xb8, 0xb8, 0xb8)],
    "PALette": [(0, 0, 0), (255, 255, 255), (0x8c, 0x32, 0x3d), (0x66, 0xbf, 0xb3),
                (0x8e, 0x36, 0xa1), (0x4a, 0xa6, 0x48), (0x32, 0x2d, 0xab), (0xcd, 0xd2, 0x56),
                (0x8f, 0x50, 0x1a), (0x53, 0x3d, 0x01), (0xbd, 0x63, 0x6e), (0x4e, 0x4e, 0x4e),
                (0x76, 0x76, 0x76), (0x8c, 0xe9, 0x8b), (0x6b, 0x66, 0xe4), (0xa3, 0xa3, 0xa3)],
}
C64_NAMES = ["black", "white", "red", "cyan", "purple", "green", "blue", "yellow",
             "orange", "brown", "light red", "dark grey", "grey", "light green",
             "light blue", "light grey"]


def _gp(game=None):
    from game_paths import GamePaths
    return GamePaths(game)


def curation_path(game=None):
    return _gp(game).bg_curation


def load(game=None):
    p = curation_path(game)
    if not p.exists():
        return {"defaults": {}, "rooms": {}}
    d = json.loads(p.read_text())
    d.setdefault("defaults", {})
    d.setdefault("rooms", {})
    return d


def save(data, game=None):
    """Write the file in a stable, diff-friendly order: rooms by number."""
    out = {k: v for k, v in data.items() if k not in ("defaults", "rooms")}
    out["defaults"] = data.get("defaults", {})
    out["rooms"] = {k: data["rooms"][k]
                    for k in sorted(data.get("rooms", {}), key=lambda r: int(r))}
    curation_path(game).write_text(json.dumps(out, indent=2) + "\n")


def legacy_lists(game=None):
    """{room: {knob: value}} from a regenerate_rooms.sh that still carries the
    pre-JSON shell lists."""
    recipe = _gp(game).base / "regenerate_rooms.sh"
    out = {}
    if not recipe.exists():
        return out
    text = recipe.read_text()
    m = re.search(r'^COLORSPACE_YUV_ROOMS="([^"]*)"', text, re.M)
    for r in (m.group(1).split() if m else []):
        out.setdefault(int(r), {})["colorspace"] = "yuv"
    m = re.search(r'^PALETTE_ROOMS="([^"]*)"', text, re.M)
    for e in (m.group(1).split() if m else []):
        r, _, pal = e.partition(":")
        out.setdefault(int(r), {})["palette"] = pal
    m = re.search(r'^BGCOLOR_FORCED_ROOMS="([^"]*)"', text, re.M)
    for e in (m.group(1).split() if m else []):
        r, _, bg = e.partition(":")
        out.setdefault(int(r), {})["bgcolor"] = bg if bg == "auto" else int(bg)
    return out


def room_entry(room, game=None):
    """The JSON's own entry for `room` (no defaults merged), or {}."""
    return dict(load(game)["rooms"].get(str(int(room)), {}))


def room_settings(room, game=None, data=None):
    """Every knob for `room`: NEUTRAL <- file defaults <- legacy recipe lists
    <- the room's JSON entry.  Keys starting with '_' are notes, dropped."""
    data = data if data is not None else load(game)
    s = dict(NEUTRAL)
    s["pins"] = {}
    s.update({k: v for k, v in data.get("defaults", {}).items() if not k.startswith("_")})
    s.update(legacy_lists(game).get(int(room), {}))
    s.update({k: v for k, v in data["rooms"].get(str(int(room)), {}).items()
              if not k.startswith("_")})
    s["pins"] = {int(k): int(v) for k, v in (s.get("pins") or {}).items()}
    return s


def normalize(settings):
    """Validate and coerce a settings dict coming from the GUI.  Raises
    ValueError on anything the pipeline cannot run."""
    s = dict(NEUTRAL)
    s.update({k: v for k, v in settings.items() if k in NEUTRAL})
    if s["palette"] not in PALETTES:
        raise ValueError(f"palette {s['palette']!r} not in {PALETTES}")
    if s["colorspace"] not in COLORSPACES:
        raise ValueError(f"colorspace {s['colorspace']!r} not in {COLORSPACES}")
    if s["dither_mode"] not in DITHER_MODES:
        raise ValueError(f"dither_mode {s['dither_mode']!r} not in {DITHER_MODES}")
    s["dither_radius"] = int(s["dither_radius"])
    if not 0 <= s["dither_radius"] <= 64:
        raise ValueError("dither_radius must be 0..64")
    for k in ("brightness", "contrast", "saturation"):
        s[k] = round(float(s[k]), 3)
        if not 0.0 <= s[k] <= 3.0:
            raise ValueError(f"{k} must be 0..3")
    bg = s["bgcolor"]
    if bg in ("", "legacy"):
        bg = None
    if bg is not None and bg != "auto":
        bg = int(bg)
        if not 0 <= bg <= 15:
            raise ValueError("bgcolor must be 0..15, 'auto' or absent")
    s["bgcolor"] = bg
    pins = {}
    for k, v in (s.get("pins") or {}).items():
        if v in (None, "", -1):
            continue
        k, v = int(k), int(v)
        if not (0 <= k <= 15 and 0 <= v <= 15):
            raise ValueError(f"pin {k}->{v} out of range")
        pins[k] = v
    s["pins"] = pins
    return s


def entry_from_settings(settings, room, game=None, keep_notes=None):
    """The minimal JSON entry that reproduces `settings` for `room`: only the
    knobs that differ from what the room would get WITHOUT an entry.  A knob a
    legacy list sets is always written, so the JSON stays authoritative."""
    data = load(game)
    base_data = {"defaults": data.get("defaults", {}), "rooms": {}}
    base = room_settings(room, game, base_data)
    legacy = legacy_lists(game).get(int(room), {})
    e = {}
    for k in NEUTRAL:
        v = settings[k]
        if k == "pins":
            if v:
                e["pins"] = {str(a): b for a, b in sorted(v.items())}
            continue
        if k == "bgcolor":
            # absent is meaningful (legacy), so it can only be written when set
            if v is not None:
                e["bgcolor"] = v
            elif "bgcolor" in legacy:
                raise ValueError(
                    f"room {room}: regenerate_rooms.sh forces bgcolor "
                    f"{legacy['bgcolor']}; remove it from BGCOLOR_FORCED_ROOMS to "
                    f"go back to legacy")
            continue
        if v != base[k] or k in legacy:
            e[k] = v
    for k, v in (keep_notes or {}).items():
        if k.startswith("_") or k in PASSTHROUGH:
            e[k] = v
    return e


def set_room(room, settings, game=None, note=None):
    """Store `settings` (normalized) as `room`'s entry; drop the entry when it
    says nothing.  Returns the entry written (or {})."""
    data = load(game)
    old = data["rooms"].get(str(int(room)), {})
    notes = {k: v for k, v in old.items() if k.startswith("_") or k in PASSTHROUGH}
    if note is not None:
        if note.strip():
            notes["_why"] = note.strip()
        else:
            notes.pop("_why", None)
    e = entry_from_settings(settings, room, game, notes)
    if any(not k.startswith("_") for k in e):
        data["rooms"][str(int(room))] = e
    else:
        data["rooms"].pop(str(int(room)), None)
    save(data, game)
    return data["rooms"].get(str(int(room)), {})


# ---------------------------------------------------------------- the pipeline

def retropixels_extra_args(s):
    """-c/-d/-r for `s`; empty for the neutral values so an uncurated room's
    command line (and output) is exactly what it always was."""
    args = []
    if s.get("colorspace") and s["colorspace"] != "xyz":
        args += ["-c", s["colorspace"]]
    if s.get("dither_mode", "bayer4x4") != "bayer4x4":
        args += ["-d", s["dither_mode"]]
    if int(s.get("dither_radius", 32)) != 32:
        args += ["-r", str(int(s["dither_radius"]))]
    return args


def needs_preprocess(s):
    return bool(s.get("pins")) or any(
        abs(float(s.get(k, 1.0)) - 1.0) > 1e-6
        for k in ("brightness", "contrast", "saturation"))


def preprocess(src, dst, s):
    """Apply the adjustments then the pins to the RGB art at `src` -> `dst`.
    Pins key on the ORIGINAL pixel colour, so an adjustment never stops a pin
    from matching, and land on the exact palette colour after it."""
    from decode_object_image import EGA_PALETTE  # tools/convert/re
    im = Image.open(src).convert("RGB")
    orig = np.asarray(im).copy()
    if abs(s.get("brightness", 1.0) - 1.0) > 1e-6:
        im = ImageEnhance.Brightness(im).enhance(s["brightness"])
    if abs(s.get("contrast", 1.0) - 1.0) > 1e-6:
        im = ImageEnhance.Contrast(im).enhance(s["contrast"])
    if abs(s.get("saturation", 1.0) - 1.0) > 1e-6:
        im = ImageEnhance.Color(im).enhance(s["saturation"])
    out = np.asarray(im).copy()
    pal = C64_PALETTES[s.get("palette", "pepto")]
    for ega, c64 in (s.get("pins") or {}).items():
        mask = np.all(orig == np.array(EGA_PALETTE[int(ega)], dtype=orig.dtype), axis=-1)
        out[mask] = pal[int(c64)]
    Image.fromarray(out).save(dst)
    return Path(dst)


def find_source(room, game=None):
    """(BM.ppm path, RO dir) of the room's original art, or (None, None)."""
    gp = _gp(game)
    for ro in sorted(gp.unpacked.glob(f"DISK*/LE/LF_{int(room):03d}/RO")) + \
            sorted(gp.unpacked.glob(f"**/LF_{int(room):03d}/RO")):
        if (ro / "BM.ppm").exists():
            return ro / "BM.ppm", ro
    return None, None


def room_dir(room, game=None):
    for d in sorted(_gp(game).rooms.glob(f"room_{int(room):03d}_*")):
        if d.is_dir():
            return d
    return None


def convert_view(room, settings, out_png, game=None, verbose=False):
    """Regenerate `room`'s view.png at `out_png` with `settings` — the exact
    path convert_room.py runs (RoomColor bake, then convert_view_image)."""
    from convert_room import convert_view_image
    from room_color_bake import baked_bm_ppm
    bm, _ro = find_source(room, game)
    if bm is None:
        raise FileNotFoundError(f"room {room}: no BM.ppm under {_gp(game).unpacked}")
    w = Image.open(bm).size[0]
    with tempfile.TemporaryDirectory() as td:
        src = baked_bm_ppm(room, bm, td)
        convert_view_image(Path(src), Path(out_png), w, verbose,
                           colorspace=settings.get("colorspace"),
                           palette=settings.get("palette"), extra=settings)
    return Path(out_png)


def source_indices(room, game=None):
    """The art the conversion starts from, as a 2D uint8 EGA-index array (after
    the game.json RoomColor bake), plus its width.  None for true-colour art."""
    from room_color_bake import bake_config, bake_background
    from gen_object_patches import ega_indices_from_ppm, TRUECOLOR
    bm, ro = find_source(room, game)
    if bm is None or TRUECOLOR:
        return None
    bg, w, h = ega_indices_from_ppm(bm)
    cfg = bake_config(room)
    if cfg is not None:
        bg = bake_background(bg, ro, cfg)
    return np.array(bg, dtype=np.uint8)


# ------------------------------------------------- preview: what the cart shows

def _decode_koala(bitmap, screen, color, bg, rows=25):
    """160 x rows*8 array of C64 colour numbers for one 320x200 chunk."""
    out = np.zeros((rows * 8, 160), dtype=np.uint8)
    for cy in range(rows):
        for cx in range(40):
            ci = cy * 40 + cx
            sc, co = screen[ci], color[ci] & 15
            cols = (bg, sc >> 4, sc & 15, co)
            base = ci * 8
            for r in range(8):
                b = bitmap[base + r]
                y = cy * 8 + r
                for p in range(4):
                    out[y, cx * 4 + p] = cols[(b >> (6 - 2 * p)) & 3]
    return out


def _png2prg(png, tmpdir, tag, forced):
    from build_room import PNG2PRG_TOOL, parse_c64_view
    prg = Path(tmpdir) / f"{tag}.prg"
    cmd = [str(PNG2PRG_TOOL), "-m", "koala", "-o", str(prg), str(png)]
    if forced is not None:
        cmd[1:1] = ["-bitpair-colors", f"{forced},-1,-1,-1"]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0 or not prg.exists():
        return None
    return parse_c64_view(prg.read_bytes()[2:], fullscreen=True)


def encode_preview(view_png, bgcolor, wide):
    """What the cart will show for `view_png` under `bgcolor`: (index array
    W/2 x H of C64 colours, stored $D021, cells repaired, error).

    Mirrors build_room: a wide room is encoded against black with the global-
    background repair; a single-screen room is forced against an int bgcolor
    (repairing if png2prg refuses), else encoded freely — and then stores
    black ("legacy") or png2prg's own pick ("auto")."""
    from build_room import repair_global_background, WIDE_ROOM_C64_BG
    im = Image.open(view_png)
    W, H = im.size
    forced = WIDE_ROOM_C64_BG if wide else (bgcolor if isinstance(bgcolor, int) else None)
    repaired = 0
    with tempfile.TemporaryDirectory() as td:
        src = Path(view_png)
        if forced is not None:
            fixed, _, n = repair_global_background(src, Path(td), target_c64_bg=forced)
            if fixed is not None:
                src, repaired = fixed, n
        qi = Image.open(src).convert("RGB")
        chunks = []
        stored = None
        for c in range(max(1, (W + 319) // 320)):
            canvas = Image.new("RGB", (320, 200), (0, 0, 0))
            canvas.paste(qi.crop((c * 320, 0, min(c * 320 + 320, W), H)), (0, 0))
            cp = Path(td) / f"c{c}.png"
            canvas.save(cp)
            v = _png2prg(cp, td, f"c{c}", forced)
            if v is None:
                return None, None, repaired, (
                    f"png2prg cannot encode chunk {c} against background {forced}")
            if forced is not None:
                bg = forced
            elif bgcolor == "auto":
                bg = v["bgcolor"]
            else:
                bg = 0
            stored = bg if stored is None else stored
            chunks.append(_decode_koala(v["bitmap"], v["screen"], v["color"], bg))
    arr = np.concatenate(chunks, axis=1)[:H, :(W + 1) // 2]
    return arr, stored, repaired, None


def render_indices(arr, palette="colodore", double=True):
    pal = np.array(C64_PALETTES[palette], dtype=np.uint8)
    rgb = pal[arr]
    if double:
        rgb = np.repeat(rgb, 2, axis=1)
    return Image.fromarray(rgb)


def render_ega(src_idx):
    from decode_object_image import EGA_PALETTE
    pal = np.array(EGA_PALETTE[:16], dtype=np.uint8)
    return Image.fromarray(pal[src_idx])


def colour_mapping(src_idx, c64_arr):
    """For each EGA colour in the source: total pixels and how they landed on
    the C64, most-used first — [{ega, n, to: [[c64, share], ...]}, ...]."""
    if src_idx is None or c64_arr is None:
        return []
    h = min(src_idx.shape[0], c64_arr.shape[0])
    w = min(src_idx.shape[1], c64_arr.shape[1] * 2)
    s = src_idx[:h, :w]
    c = np.repeat(c64_arr[:h], 2, axis=1)[:, :w]
    out = []
    for e in range(16):
        m = s == e
        n = int(m.sum())
        if not n:
            continue
        counts = np.bincount(c[m], minlength=16)
        to = [[int(k), round(float(counts[k]) / n, 3)]
              for k in np.argsort(-counts) if counts[k]]
        out.append({"ega": e, "n": n, "to": to[:4]})
    out.sort(key=lambda r: -r["n"])
    return out


def changed_cells(a, b):
    """[[col,row], ...] of 4x8 multicolour cells that differ between two C64
    index arrays of the same room."""
    if a is None or b is None or a.shape != b.shape:
        return None
    H, W = a.shape
    out = []
    for cy in range((H + 7) // 8):
        for cx in range((W + 3) // 4):
            if not np.array_equal(a[cy * 8:cy * 8 + 8, cx * 4:cx * 4 + 4],
                                  b[cy * 8:cy * 8 + 8, cx * 4:cx * 4 + 4]):
                out.append([cx, cy])
    return out
