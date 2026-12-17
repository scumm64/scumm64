"""Central per-game path resolution for the SCUMM64 toolchain.

Every tool that needs a game data path goes through GamePaths instead of
hardcoding ``PROJECT_ROOT/data/...`` literals, so the active game is a single
knob (``--game`` / ``SCUMM64_GAME`` / Makefile ``GAME=``) and relayouts touch
only this file.

Layout: each game lives under ``data/<game-id>/``, with variant-explicit ids
(``mi1-ega``, ``loom-ega``).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import os
from pathlib import Path

REPO_ROOT = ROOT

DEFAULT_GAME = "mi1-ega"


def default_game():
    """Game id from SCUMM64_GAME env, else the default."""
    return os.environ.get("SCUMM64_GAME", os.environ.get("MI64_GAME", DEFAULT_GAME))



def _write_if_changed(path, data):
    """Write bytes to path only if they differ, atomically (a temp file renamed
    into place): the regenerate scripts run rooms in parallel, and two of them
    may build the same recipe view at once while a third reads it."""
    import os
    import tempfile
    path = Path(path)
    if path.exists() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)

class GamePaths:
    def __init__(self, game=None, root=REPO_ROOT):
        self.game = game or default_game()
        self.root = Path(root)
        self.base = self.root / "data" / self.game
        self.manifest_path = self.base / "game.json"
        self.patches = self.base / "patches.json"

    # --- extracted game data -------------------------------------------------
    @property
    def unpacked(self):
        return self.base / "unpacked"

    # --- costumes: the game's own plus derived variants ------------------------
    @property
    def costume_variants_dir(self):
        """Derived costumes (patches.json "costume_variants"; untracked)."""
        return self.base / "costume_variants"

    def costume_files(self, name="CO_*.dmp"):
        """Every costume file matching `name`: the unpacked game's, then the
        derived variants.  A variant is an existing costume whose standard
        chores point at other chores' anims (Loom's Bobbin without the
        distaff: CO_001's chores 8/9/10/14/15 as 1/2/3/4/5), for an engine
        that bakes the standard chores and ignores actorOps WalkAnimNr &c.
        Written here on first use, from the source costume's bytes: only the
        anim offset table changes."""
        self.ensure_costume_variants()
        return (sorted(self.unpacked.glob(f"DISK*/LE/LF_*/{name}"))
                + sorted(self.costume_variants_dir.glob(name)))

    def find_costume_file(self, costume):
        """The CO_NNN.dmp for costume id / stem `costume`, or None."""
        stem = (costume if str(costume).startswith("CO_")
                else "CO_%03d" % int(costume))
        hits = self.costume_files(stem + ".dmp")
        return hits[0] if hits else None

    def ensure_costume_variants(self):
        import json
        if getattr(self, "_variants_done", False):
            return
        self._variants_done = True
        try:
            spec = json.loads(self.patches.read_text()).get("costume_variants") or {}
        except (OSError, ValueError):
            return
        for vid, v in spec.items():
            if str(vid).startswith("_"):
                continue
            src = sorted(self.unpacked.glob(
                "DISK*/LE/LF_*/CO_%03d.dmp" % int(v["from"])))
            if not src:
                continue
            d = bytearray(src[0].read_bytes())
            num_colors = 32 if (d[7] & 0x7F) == 0x59 else 16
            offs = 8 + num_colors + 34          # file+58: anim offsets, u16 each
            n_anim = d[6] + 1
            for dst_chore, src_chore in v["chores"].items():
                for facing in range(4):
                    a, b = int(dst_chore) * 4 + facing, int(src_chore) * 4 + facing
                    if a >= n_anim or b >= n_anim:
                        raise ValueError("costume_variants %s: anim %d/%d past %d"
                                         % (vid, a, b, n_anim))
                    d[offs + 2 * a:offs + 2 * a + 2] = d[offs + 2 * b:offs + 2 * b + 2]
            out = self.costume_variants_dir / ("CO_%03d.dmp" % int(vid))
            _write_if_changed(out, bytes(d))

    @property
    def dobj_xml(self):
        return self.unpacked / "dobj.xml"

    @property
    def roomnames_xml(self):
        return self.unpacked / "roomnames.xml"

    # --- converted per-room data --------------------------------------------
    @property
    def rooms(self):
        return self.base / "rooms"

    def room_base(self, room_dir):
        """The ``.../room_NNN_x/room_NNN_x`` path-stem build_crt.py uses."""
        return self.rooms / room_dir / room_dir

    # --- generated tables ----------------------------------------------------
    @property
    def object_defs(self):
        return self.base / "object_defs.json"

    def cart_build_dir(self, cart=None):
        """build/<game>/<cart>/: per-cart build outputs (the class table, the
        name bank), which used to be written into data/<game>/ where the
        committed copy was whichever cart was built last
        (plan_vanilla_and_recipes.md M5).  The cart is `cart`, else
        $SCUMM64_CART (the Makefile exports it), else the manifest's first cart."""
        import os
        cart = cart or os.environ.get("SCUMM64_CART", os.environ.get("MI64_CART")) or None
        if not cart:
            try:
                cart = (self.manifest(raw=True).get("carts") or [{}])[0].get("id")
            except (OSError, ValueError):
                cart = None
        return self.root / "build" / self.game / (cart or "cart1")

    @property
    def class_table(self):
        return self.cart_build_dir() / "class_table.bin"

    @property
    def name_bank(self):
        return self.cart_build_dir() / "name_bank.bin"

    @property
    def class_bit_map(self):
        return self.base / "class_bit_map.json"

    @property
    def prep_overlay(self):
        return self.base / "prep_overlay.json"

    @property
    def pseudorooms(self):
        return self.base / "pseudorooms.json"

    @property
    def global_scripts_dir(self):
        return self.base / "global_scripts"

    @property
    def global_scripts_bin(self):
        return self.global_scripts_dir / "global_scripts.bin"

    @property
    def global_index(self):
        return self.global_scripts_dir / "index.json"

    # --- audio / actors / animation ------------------------------------------
    @property
    def sid_dir(self):
        return self.base / "sid"

    @property
    def sid_tracks(self):
        return self.sid_dir / "tracks.json"

    @property
    def ir_dir(self):
        return self.base / "ir"

    @property
    def actor_config(self):
        return self.base / "actor_config.json"

    @property
    def animation_catalog(self):
        return self.base / "animation_catalog.json"

    # --- recipe decision files (docs/archive/plan_vanilla_and_recipes.md M6) ---------
    # Curation lives in data/<game>/recipes/<name>/, never in data/<game>/.
    # Readers get the copy from the topmost recipe of the active stack that
    # has the file; with no recipe (SCUMM64_VANILLA=1) the path never exists,
    # which every reader treats as "no decisions".  The GUIs write to
    # recipe_write_path(), the top of the stack.
    _NO_RECIPE = "<no recipe>"

    def without(self):
        """Curation items left out of this build ($SCUMM64_WITHOUT / make
        WITHOUT=, slugs separated by spaces or commas; plan M6)."""
        import os
        import json
        gone = set(os.environ.get("SCUMM64_WITHOUT", os.environ.get("MI64_WITHOUT", "")).replace(",", " ").split())
        if gone:
            known = set()
            for rd in self.recipe_dirs():
                f = rd / "items.json"
                if f.exists():
                    known |= set(json.loads(f.read_text()).get("items", {}))
            unknown = sorted(gone - known)
            if unknown:
                raise SystemExit(f"WITHOUT: no such curation item(s) "
                                 f"{', '.join(unknown)} in the recipe stack "
                                 f"(python3 tools/lib/recipe.py items)")
        return gone

    # Files whose entries carry an "item" slug, and the list holding them: with
    # WITHOUT set, readers get a filtered copy under build/<game>/recipe_view/.
    _ITEM_LISTS = {"actor_animations.json": "animations"}

    def _item_view(self, src, rel):
        import json
        doc = json.loads(src.read_text())
        key, gone = self._ITEM_LISTS[rel], self.without()
        doc[key] = [e for e in doc.get(key, []) if e.get("item") not in gone]
        out = self.root / "build" / self.game / "recipe_view" / rel
        _write_if_changed(out, (json.dumps(doc, indent=1, ensure_ascii=False) + "\n").encode())
        return out

    def recipe_file(self, rel):
        dirs = self.recipe_dirs()
        for rd in reversed(dirs):
            if (rd / rel).exists():
                if rel in self._ITEM_LISTS and self.without():
                    return self._item_view(rd / rel, rel)
                return rd / rel
        if dirs:                     # absent everywhere: where a GUI would create it
            return dirs[-1] / rel
        return self.base / "recipes" / self._NO_RECIPE / rel

    def ui_font_path(self):
        """The panel font file, or None for a game without one.  game.json
        "ui_font" (port profile) says the game draws a proportional panel font;
        the FILE is the topmost recipe's (the hand-drawn font), else the
        default drafted from the game's charset into build/<game>/ (provenance
        step ui_font_default; plan M6)."""
        name = self.manifest().get("ui_font")
        if not name:
            return None
        # Glyph layers (plan M8): a recipe may add or replace single glyphs in
        # ui_font_glyphs.txt (a language recipe's accented letters) instead
        # of copying the whole font.  They apply over the font from the
        # recipes below them, and readers get the merged font, written to
        # build/<game>/recipe_view/ (later glyphs win: gen_ui_font.parse_font).
        base, layers = None, []
        for rd in self.recipe_dirs():
            if (rd / name).exists():
                base, layers = rd / name, []
            if (rd / self.UI_FONT_GLYPHS).exists():
                layers.append(rd / self.UI_FONT_GLYPHS)
        if base is None:
            base = self.root / "build" / self.game / name
        if not layers:
            return base
        out = self.root / "build" / self.game / "recipe_view" / name
        parts = [f"# GENERATED by GamePaths.ui_font_path: {base}"
                 + "".join(f" + {p}" for p in layers) + " -- do not edit.\n"]
        for p in [base] + layers:
            parts.append(p.read_text() if p.exists() else "")
        _write_if_changed(out, "\n".join(parts).encode())
        return out

    UI_FONT_GLYPHS = "ui_font_glyphs.txt"

    def recipe_write_path(self, rel):
        dirs = self.recipe_dirs()
        return (dirs[-1] if dirs else self.base / "recipes" / "reference") / rel

    @property
    def animation_overrides(self):
        return self.recipe_file("animation_overrides.json")

    @property
    def actor_animations(self):
        return self.recipe_file("actor_animations.json")

    @property
    def actor_overrides(self):
        return self.recipe_file("actor_overrides.json")

    @property
    def bg_curation(self):
        return self.recipe_file("bg_curation.json")

    @property
    def limb_compositor_decl(self):
        return self.recipe_file("limb_compositor.json")

    @property
    def music_curation(self):
        return self.recipe_file("music_curation.json")

    @property
    def music_downmix(self):
        return self.recipe_file("music_downmix.json")

    @property
    def sfx_overrides(self):
        return self.recipe_file("sfx_overrides.json")

    @property
    def room_names(self):
        return self.recipe_file("room_names.json")

    @property
    def anim_budget_csv(self):
        return self.base / "part1_anim_budget.csv"

    # --- manifest -------------------------------------------------------------
    @property
    def global_map(self):
        """data/<game>/global_map.json (tools/convert/gen_global_map.py), the generated
        whole-game placement of globals and bits; most games have none."""
        return self.base / "global_map.json"

    # --- the input (docs/archive/plan_vanilla_and_recipes.md §3.5, M8) ---------------
    def inputs(self):
        """{input id: facts} from game.json extract.inputs: the releases this
        port profile knows, each with its index file's md5 and its language."""
        import json
        d = json.loads((self.base / "game.json").read_text())
        return d.get("extract", {}).get("inputs", {}) or {}

    def input_id(self):
        """The id of the input unpacked/ was made from: unpack_report.json's
        "input_id" (written by the unpacker from the fingerprint), else its
        recorded md5s matched against game.json; an unpacked tree with no
        report (one made before M8) counts as the first input listed."""
        import json
        ins = self.inputs()
        rep = self.unpacked / "unpack_report.json"
        if rep.exists():
            r = json.loads(rep.read_text())
            if r.get("input_id"):
                return r["input_id"]
            md5 = r.get("input_md5", {})
            for iid, facts in ins.items():
                keys = [k for k in facts if k.upper().endswith((".LFL", ".LEC"))]
                if keys and all(md5.get(k.upper()) == facts[k] for k in keys):
                    return iid
            return None
        return next(iter(ins), None)

    def input(self):
        """The active input's facts (lang, charset, ...); {} when unknown."""
        return self.inputs().get(self.input_id() or "", {})

    def recipe_dirs(self):
        """The active recipe stack, lowest first: data/<game>/recipes/<name>
        for each name in $SCUMM64_RECIPES (default "reference"); empty when
        SCUMM64_VANILLA=1 (docs/archive/plan_vanilla_and_recipes.md M4/M6)."""
        import os
        if os.environ.get("SCUMM64_VANILLA", os.environ.get("MI64_VANILLA")) == "1":
            return []
        names = os.environ.get("SCUMM64_RECIPES", os.environ.get("MI64_RECIPES", "reference")).split()
        return [self.base / "recipes" / n for n in names
                if (self.base / "recipes" / n).is_dir()]

    def recipe_stack(self):
        """The active recipe stack as a comparable record: which recipes the
        decisions came from and which items WITHOUT left out.  Stamped into
        derived files that carry decisions (animation_catalog.json) so a
        build can refuse one made for another stack (a recipe-less
        MI1 catalog silently dropped the lookout campfire and 129 planted
        animations from cart builds)."""
        import os
        return {"vanilla": os.environ.get("SCUMM64_VANILLA", os.environ.get("MI64_VANILLA")) == "1",
                "recipes": [d.name for d in self.recipe_dirs()],
                "without": sorted(self.without())}

    def actor_obj_map(self):
        """data/<game>/actor_obj_map.json (the port rows: actor -> clickable
        object, person flags, presence-gated objects) with each active
        recipe's actor_obj_map.json merged in: per room, a recipe row for an
        actor the port file already lists updates that row, any other is
        appended (the curation rows: "hidden" actors drawn by a planted
        figure or dropped for sprite slots).  A vanilla build has no recipe
        rows.  {} when the game has no file."""
        import json
        p = self.base / "actor_obj_map.json"
        m = json.loads(p.read_text()) if p.exists() else {}
        for rd in self.recipe_dirs():
            ov = rd / "actor_obj_map.json"
            if not ov.exists():
                continue
            gone = self.without()
            for room, rows in json.loads(ov.read_text()).items():
                if room.startswith("_"):
                    continue
                rows = [e for e in rows if e.get("_item") not in gone]
                cur = [dict(e) for e in m.get(room, [])]
                for e in rows:
                    hit = next((c for c in cur if c.get("actor_id") == e.get("actor_id")), None)
                    if hit is not None:
                        hit.update(e)
                    else:
                        cur.append(dict(e))
                m[room] = cur
        return m

    def source_local(self):
        """Where this machine keeps the user's original game files: the
        "source_local" key of data/<game>/local.json (git-ignored, per
        machine), or "" when there is none.  The unpack tools use it when no
        --src is given."""
        import json
        p = self.base / "local.json"
        if not p.exists():
            return ""
        return os.path.expanduser(json.loads(p.read_text()).get("source_local", ""))

    def manifest(self, raw=False):
        """game.json: the port profile, with each active recipe's game.json
        overlay deep-merged over it (curation and budget knobs; a vanilla
        build has none).  A generated global_map.json owns the bit window and
        the class-bit slots; raw=True is that generator's own view, without
        them."""
        import json
        with open(self.manifest_path) as f:
            m = json.load(f)
        for rd in self.recipe_dirs():
            ov = rd / "game.json"
            if ov.exists():
                m = merge_manifest(m, json.loads(ov.read_text()))
        if not raw and self.global_map.exists():
            with open(self.global_map) as f:
                gm = json.load(f)
            m['global_space']['bit_vars'] = gm['bit_vars']
            m['global_space']['class_bits'] = gm['class_bits']
        return m

    def cart_gscripts(self, cart_id):
        """(bin, index) of a cart's pruned global-script blob, written by
        tools/build/prune_gscripts.py for carts with "gscript_prune": true."""
        d = self.root / "build" / self.game
        return d / f"{cart_id}.gscripts.bin", d / f"{cart_id}.gscripts.json"

    def cart(self, cart_id=None):
        carts = self.manifest()["carts"]
        if cart_id is None:
            return carts[0]
        for c in carts:
            if c["id"] == cart_id:
                return c
        raise KeyError("no cart %r in %s" % (cart_id, self.manifest_path))


# The OG object-image index (docs/architecture.md "OG index"): where it lives on
# a cart.  Default = its historical home, bank 8 ROMH $B000-$BCFF (3328 B, up
# to the AC table).  A cart may move it into a region of its own with
#   "og_index": {"bank": N, "offset": O, "size": S}
# (offset = combined 16K-window offset: 0..8191 ROML $8000+, 8192.. ROMH).
# build_crt reserves that bank from the room packers, writes the index there
# and offers the rest of the bank to the pool; gen_game_limits emits
# GAME_OG_BANK / GAME_OG_ADDR for gfx/objimg_draw.s from the SAME function.
OG_DEFAULT = {'bank': 8, 'offset': 0x3000, 'size': 0x0D00}


_MERGE_KEYS = ("id", "scumm_id")


def game_limits_h(game=None, cart=None, root=REPO_ROOT):
    """Path of a game_limits.h that belongs to `game` (default: the active
    game).

    src/game/game_limits.h is the header of whatever game was built LAST in
    the tree.  A tool that reads per-game constants from it (the replay
    tools: mouse-mirror slots, cursor/userput refcounts, SAVE_MAP_HASH)
    while another game's build sits there gets that game's values: an MI1
    recording made after a Loom build logged every click's world position
    from Loom's Var[223]/[224] (1, 404) and its replay could not click the
    stand-up after the grog machine.  When the tree's header names another
    game, generate the right one (gen_game_limits.py --out-dir, 0.1 s, no
    other output) under build/<game>/limits/ and return that instead.
    `cart` matters only for the cart-scoped values (boot vars, object id
    space); the default is the game's default cart.
    """
    import re
    import subprocess
    import sys
    game = game or default_game()
    root = Path(root)
    tree = root / "src" / "game" / "game_limits.h"
    try:
        head = tree.read_text().split("\n", 1)[0]
    except OSError:
        head = ""
    m = re.search(r"\(game ([\w.-]+)\)", head)
    if m and m.group(1) == game and cart is None:
        return str(tree)
    out = root / "build" / game / "limits" / (cart or "default")
    out.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, str(root / "tools" / "build/gen_game_limits.py"),
           "--game", game, "--out-dir", str(out)]
    if cart:
        cmd += ["--cart", cart]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not (out / "game_limits.h").exists():
        sys.stderr.write(f"game_limits_h: {tree} is for "
                         f"{m.group(1) if m else 'an unknown game'}, not {game}, "
                         f"and generating {game}'s failed:\n{r.stderr}")
        return str(tree)
    if m and m.group(1) != game:
        sys.stderr.write(f"[limits] src/game/game_limits.h is {m.group(1)}'s; "
                         f"using {game}'s from {out}/\n")
    return str(out / "game_limits.h")


def merge_manifest(base, overlay):
    """Deep-merge a recipe's game.json overlay over the port profile: dicts
    merge key by key; a list of dicts whose items carry "id" (carts) or
    "scumm_id" (rooms) merges item by item on that key (an overlay item with
    no match is an error, not an append: a recipe adds knobs, never carts or
    rooms); any other value is replaced."""
    if isinstance(base, dict) and isinstance(overlay, dict):
        out = dict(base)
        for k, v in overlay.items():
            out[k] = merge_manifest(base[k], v) if k in base else v
        return out
    if isinstance(base, list) and isinstance(overlay, list) and overlay and \
            all(isinstance(x, dict) for x in base + overlay):
        key = next((k for k in _MERGE_KEYS if all(k in x for x in overlay)), None)
        if key:
            out = [dict(x) for x in base]
            idx = {x.get(key): i for i, x in enumerate(out)}
            for item in overlay:
                if item[key] not in idx:
                    raise KeyError(f"recipe overlay names {key}={item[key]!r}, not in game.json")
                out[idx[item[key]]] = merge_manifest(out[idx[item[key]]], item)
            return out
    return overlay


def og_index_region(cart):
    """(bank, offset, size, relocated) of a cart's OG index; `cart` is the
    game.json cart dict (or None for the default)."""
    og = (cart or {}).get('og_index')
    if not og:
        d = OG_DEFAULT
        return d['bank'], d['offset'], d['size'], False
    bank, off, size = int(og['bank']), int(og['offset']), int(og['size'])
    if not (0 <= bank < 64 and 0 <= off and size > 0 and off + size <= 0x4000):
        raise ValueError(f"og_index {og!r}: bank 0..63, region inside the 16K bank")
    return bank, off, size, True


def planted_tables_layout(cart):
    """Bank 8 ROMH offsets of the planted-animation tables (RA rows, SQ
    sequences): (ra_off, sq_off, sq_end).  A cart that moved its OG index out
    of bank 8 (og_index) puts RA in the freed $B000 home (up to 128 rows) and
    SQ at $B800, below AC ($BD00); otherwise RA stays at $AA00 (512 B) and SQ
    follows the CP index (sq_off None: build_crt places it) up to RC ($A800).
    gen_game_limits emits GAME_RA_ADDR for sprite_rom.s from this."""
    if og_index_region(cart)[3]:
        return 0x1000, 0x1800, 0x1D00
    return 0x0A00, None, 0x0800


def apply_cart_ids(defs, cart=None):
    """Return object_defs with each entry's compact ``id`` resolved to the
    ACTIVE CART's id-space (3c cross-cart object-id layer, see
    docs/archive/plan_save_load_and_cart_handoff.md §3c).

    The whole-game ``object_defs.json`` holds ONE compact ``id`` per object,
    but the engine only has ``MAX_OBJECTS`` (58) obj_state owner/state slots,
    and parts 1+4 (cart1) and parts 2+3 (cart2) each need more stateful
    objects than that.  Because obj_table / name_bank / class_table are built
    PER CART (room-filtered), the 20..57 compact-id space can be REUSED across
    carts: an object present only on one cart may take an id another cart's
    object also uses.  An entry opts a cart into a different id via::

        {"id": 81, "id_by_cart": {"cart2": 24}, ...}

    On cart2 that object's effective id becomes 24 and its original ``id`` (81,
    which doubles as the implicit SCUMM source id) is pinned into ``scumm_id``
    so the converter's SCUMM->SCUMM64 remap maps 81 -> 24.  Objects that cross the
    seam in inventory (carried survivors) or live in rooms shared by both carts
    simply OMIT an override -> stable id everywhere.

    STRICT NO-OP when no entry carries an ``id_by_cart``: returns
    structurally-equivalent defs, so a build that predates any override is
    byte-identical.  Only overridden entries are touched, and only the two
    fields ``id`` / ``scumm_id`` change on them.

    Stable/local split (gen_object_defs_wholegame.py, game.json
    ``limits.object_ids: "per_cart"``; docs/plans/plan_indy3_ega_v3.md M4.4): a
    CART-LOCAL object (stateful, but only ever touched by its own room's
    scripts, and its room on exactly one cart) carries its whole-game ``id``
    as a POOL id (stateless on every other cart) and its real compact id in
    ``id_by_cart`` under its one cart.  With ``cart`` None such an entry
    resolves to that one cart's id anyway: the object's id is a property of
    the object, not of the build (its room's scripts.json is converted once,
    by regenerate_scripts.sh, without a cart)."""
    out = []
    for e in defs:
        ibc = e.get("id_by_cart")
        # An object on several carts has one id on all of them (hub carts), so
        # without a cart the id is still unambiguous.
        if ibc and (cart in ibc if cart else len(set(ibc.values())) == 1):
            e = dict(e)
            # Pin the original SCUMM source id BEFORE clobbering `id` so the
            # converter's pass-2 remap (scumm_id -> id) targets the cart id.
            e["scumm_id"] = e.get("scumm_id", e["id"])
            e["id"] = ibc[cart] if cart else next(iter(ibc.values()))
            e.pop("id_by_cart", None)
        out.append(e)
    return out


def object_store_layout(defs, plan):
    """{two-way cart: [compact ids it must keep in the object store]}, for
    limits.object_cart_plan.  An id belongs there when two different objects
    use it across the carts a player travels between."""
    two_way = [c for c in plan["carts"] if c not in plan.get("one_way", ())]
    users = {}
    for e in defs:
        for c, i in (e.get("id_by_cart") or {}).items():
            if c in two_way:
                users.setdefault(i, []).append((e.get("scumm_id", e["id"]), c))
    store = {c: [] for c in two_way}
    for i in sorted(users):
        if len({s for s, _ in users[i]}) > 1:
            for _, c in users[i]:
                store[c].append(i)
    return store


def load_object_defs(game=None, cart=None):
    """Load object_defs.json for `game`, resolved to `cart`'s id-space.

    Thin wrapper: GamePaths(game).object_defs -> json -> apply_cart_ids(cart).
    Consumers that key on entry['id'] / entry['scumm_id'] become cart-aware
    for free.  See apply_cart_ids for the no-op guarantee."""
    import json
    gp = GamePaths(game)
    with open(gp.object_defs) as f:
        defs = json.load(f)
    return apply_cart_ids(defs, cart)


def add_game_arg(parser):
    """Attach the standard --game argument to an argparse parser."""
    parser.add_argument(
        "--game", default=default_game(),
        help="game id (data/<game-id>/); default %(default)s or $SCUMM64_GAME")
    return parser


def add_cart_arg(parser):
    """Attach the standard --cart argument (3c per-cart object-id space)."""
    parser.add_argument(
        "--cart", default=None,
        help="cart id from game.json carts[] — selects the per-cart object "
             "id-space (3c); default None = whole-game/base ids")
    return parser
