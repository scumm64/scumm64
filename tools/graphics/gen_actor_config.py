#!/usr/bin/env python3
"""
Generate a DRAFT data/actor_config.json by mining the room scripts.

Actor/costume Slice 4 needs a build-time classification of every NPC into
"sprite" (a pathfinding walker → hardware sprite slot, rendered at runtime) or
"bitmap" (static / occasionally-repositioning → pre-baked object-image patch,
like the SCUMM Bar pirates).  The split is forced to be build-time because
bitmap NPCs are baked into the room .objimg at build, while sprite NPCs are
rendered live from costume data and assigned to one of only 2 hardware NPC
slots.

Heuristic (per room, per actor), from the room's scripts (EN/EX/LS), read
through the dialect reader in the IR schema (costume_placements.room_scripts;
MI1's frozen descumm IR only with SCUMM64_COSTUME_PLACEMENTS_IR=1, for comparison):
  - actor 1 = ego → always sprite (boot costume CO_001).
  - actor is a `walk_to` target (literal actor) in this room → MOVER → sprite.
  - actor is placed (put_actor / put_actor_room room!=0) but never walked →
    STATIC → bitmap.
  - costume / position / anim / name are extracted from actor_ops(Costume/Name),
    put_actor(x,y), animate(anim) near the placement.

Slot budget: SPRITE_SLOTS (2) NPC sprite movers per room (excluding ego).  When
a room names more literal movers than slots, the lowest-PRIORITY movers spill to
role "bitmap_fallback" (coarse cell-aligned repositioning — see the plan).
Priority = walk_to frequency desc, then actor id asc (overridable).  EVERY
spill, and every room with non-literal (`nonlit`) walks the heuristic can't
resolve, is reported — never a silent drop (cart-packer discipline).

This is a DRAFT for human review: static mover-counts OVERCOUNT simultaneity
(many "overflow" rooms move actors sequentially and recycle the 2 slots at
runtime), and non-literal walks hide movers.  Curate the output by hand.

Usage:
  python3 tools/graphics/gen_actor_config.py                 # write data/<game>/actor_config.json
  python3 tools/graphics/gen_actor_config.py --game loom-ega # another game
  python3 tools/graphics/gen_actor_config.py --dry-run       # report only, don't write
  python3 tools/graphics/gen_actor_config.py --room 28        # focus report on one room
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

REPO = ROOT

sys.path.insert(0, str(REPO / "tools"))

from game_paths import GamePaths, add_game_arg          # noqa: E402

# Per-game data roots.  These were `data/ir`, `data/rooms`, … until the
# multigame move (2026-07-17) put every game under data/<game-id>/ and left this
# tool pointing at directories that no longer exist — so it could not run AT
# ALL, and actor_config.json became hand/GUI-editable only.  Bound at import
# from $SCUMM64_GAME (the Makefile exports it) and rebound by main() when --game
# is passed, the same shape the rest of the toolchain uses.
_GP = GamePaths()
ROOMS_DIR = _GP.rooms
UNPACKED = _GP.unpacked
OUT = _GP.actor_config
OVERRIDES = _GP.actor_overrides


def _bind_game(game=None):
    """Point every path at `game` (or $SCUMM64_GAME).  Module-level globals so the
    helpers that read them need no threading."""
    global _GP, ROOMS_DIR, UNPACKED, OUT, OVERRIDES
    _GP = GamePaths(game)
    ROOMS_DIR = _GP.rooms
    UNPACKED = _GP.unpacked
    OUT = _GP.actor_config
    OVERRIDES = _GP.actor_overrides
    return _GP

SPRITE_SLOTS = 2          # hardware NPC sprite slots (besides ego)
EGO = 1
SYNTH_BASE = 1500         # synthetic object-image ids start here (>= 1000)
# A C64 actor sprite is 12 game-px = 24 native-px wide.  A costume whose native
# content is wider than this can't be a faithful sprite (it'd be squished) and
# MUST be a bitmap regardless of whether it walks — e.g. the bar's 3-pirate
# tableau (CO_024, 103px).  Single figures measure 22-37px, so 48 cleanly
# separates tableaux from characters (the cook at 37 stays a sprite).
WIDTH_BITMAP_THRESHOLD = 48

# --- render-class table ----------------------------------------------------------
# Per-(costume, chore) render class, measured by max content width over the
# chore's 4 facings (and cycle frames).  This generalises the static per-actor
# `role` field to per-anim, so one actor can flip backends frame-to-frame.
SPRITE_NATIVE_PX = 48      # <= this fits the 12-game-px sprite cell (height-bound scale)
BIGSPRITE_CEILING_PX = 96  # <= this still fits an 8-sprite big-actor block (4 wide x 2)
STAND_GROUP, WALK_GROUP, TALK_GROUP = 4, 8, 16   # chore-group bases (facings = base..base+3)


def shipped_rooms():
    """Room ids actually built into the cart (data/rooms/room_NNN_*).  Scopes
    the config to THIS cart — Part-2/Monkey-Island rooms (Herman, the natives)
    live in the scripts but are not shipped here, and must not inflate the list."""
    out = set()
    for d in ROOMS_DIR.glob("room_*"):
        m = re.match(r"room_0*(\d+)_", d.name)
        if m and d.is_dir():
            out.add(int(m.group(1)))
    return out


_WIDTH_CACHE = {}


def costume_widest(coid):
    """(max content width native px, anim that produced it, mirror-to-use) for a
    costume, or (None, None, None).  The bake anim is the widest-rendering one
    (shows the most complete figure/group).  mirror = NOT the auto facing-mirror:
    ScummVM's oldDir↔physical mapping is inverted from render_costume's
    _facing_mirror for these placements (verified in the walk slices and again
    here — the auto-mirrored previews all faced the wrong way), so inverting it
    makes the baked figure face the game-correct direction.  Cached."""
    if coid in _WIDTH_CACHE:
        return _WIDTH_CACHE[coid]
    from render_costume import load_costume, render_anim, _content_bbox, _facing_mirror
    res = (None, None, None)
    for p in _GP.costume_files(f"CO_{coid:03d}.dmp"):
        try:
            c = load_costume(p)
        except Exception:
            break
        best_w, best_a = 0, 4
        # Measure ONLY the stand/idle groups (anims 0-7), the resting silhouette.
        # Scanning walk/action/talk anims (8+) over-triggers on transient wide
        # frames — e.g. the cook swinging a pan (CO_037 hits 69px mid-action but
        # its stand is ~37px and it's a sprite walker).
        for a in range(min(c.num_anim, 8)):
            f = render_anim(c, a)
            if f:
                mr, Mr, mc, Mc = _content_bbox(f)
                if Mc >= 0 and (Mc - mc + 1) > best_w:
                    best_w, best_a = Mc - mc + 1, a
        if best_w:
            res = (best_w, best_a, not _facing_mirror(best_a, c.mirror))
        break
    _WIDTH_CACHE[coid] = res
    return res


_COSTUME_CACHE = {}


def load_costume_cached(coid):
    """Load CO_<coid> once (the user-provided unshipped costume data), or None."""
    if coid in _COSTUME_CACHE:
        return _COSTUME_CACHE[coid]
    from render_costume import load_costume
    c = None
    for p in _GP.costume_files(f"CO_{coid:03d}.dmp"):
        try:
            c = load_costume(p)
        except Exception:
            c = None
        break
    _COSTUME_CACHE[coid] = c
    return c


_GROUP_WIDTH_CACHE = {}


def chore_group(anim):
    """The chore-group base of a render-anim index (facings are base..base+3)."""
    return (anim // 4) * 4


def anim_group_width(coid, group):
    """Max content width (native px) over a chore group's 4 facings and their
    cycle frames, AS THE ENGINE RENDERS IT, or None if nothing renders.  This is
    the arbiter the render-class table uses: a costume that *stands* narrow but
    has a *wide action chore* (cook pan-swing) classifies SPRITE for stand,
    bitmap for the action — the whole point of per-(costume,anim) granularity.

    The TALK chore (group 16) is special: the engine draws talk as the STAND body
    with only the head limb swapped/flapped (render_talk_frame, Slice 3), NOT the
    talk anim's own body pose.  Measuring render_anim(16+d) directly overstates
    width whenever the talk anim spreads the arms (e.g. Stan, CO_021: stand 29px
    but the talk-anim body is ~50px) — a pose the engine never renders.  So talk
    is measured via the stand-body + head-swap composite."""
    key = (coid, group)
    if key in _GROUP_WIDTH_CACHE:
        return _GROUP_WIDTH_CACHE[key]
    from render_costume import (render_anim, render_talk_frame, _content_bbox,
                                anim_cycle_len)
    c = load_costume_cached(coid)
    best = None

    def widen(f):
        nonlocal best
        if not f:
            return
        _, _, mc, Mc = _content_bbox(f)
        if Mc >= 0:
            w = Mc - mc + 1
            if best is None or w > best:
                best = w

    if c is not None:
        for facing in range(4):
            a = group + facing
            if a < 0 or a >= c.num_anim:
                continue
            if group == TALK_GROUP:
                # stand body (4+facing) + talk head (16+facing), as drawn
                steps = max(1, min(anim_cycle_len(c, a), 8))
                for s in range(steps):
                    widen(render_talk_frame(c, STAND_GROUP + facing, a, s))
            else:
                steps = max(1, min(anim_cycle_len(c, a), 8))   # widest pose in cycle
                for s in range(steps):
                    widen(render_anim(c, a, step=s))
    _GROUP_WIDTH_CACHE[key] = best
    return best


def classify_width(w):
    """Render class from measured chore width.  SPRITE if it fits the sprite
    cell; otherwise BITMAP_PLANTED (the safe default — every wide actor shipped
    today is planted).  BIGSPRITE/OPAQUE_BLOB are override-only until the
    determinism analysis + BIGSPRITE subsystem land (slices 3/4)."""
    if w is None or w <= SPRITE_NATIVE_PX:
        return "SPRITE"
    return "BITMAP_PLANTED"


def build_render_classes(costume_anims, mover_costumes, overrides):
    """Build the per-(costume, chore) render-class table.
    `costume_anims`: {costume_id: set(chore-group bases used in shipped rooms)}.
    `mover_costumes`: costume ids worn by a sprite-role mover (or the ego) in any
    shipped room — these render as sprites (subject to width).
    `overrides`: the parsed actor_overrides.json (its optional "render_classes"
    block deep-merges, surviving regeneration).

    POSITION-DETERMINISM RULE (design §3): the backend is decided by whether the
    actor moves, not just by width.  A planted (static, non-mover) NPC is a
    bitmap regardless of width — it never moves, so it can afford full per-cell
    colour (7–13 colours vs a sprite's 3).  Movers (and the ego) stay sprites
    unless a chore is too wide for the 12-px cell.  Returns (costumes, mixed,
    dropped); `dropped` = costumes that render nothing (null/empty)."""
    costumes = {}
    mixed = []                 # costumes with BOTH a sprite and a bitmap chore
    dropped = []               # costumes that render nothing at any used chore
    for coid in sorted(costume_anims):
        is_mover = coid in mover_costumes
        anims = {}
        widest = None
        classes = set()
        for g in sorted(costume_anims[coid]):
            w = anim_group_width(coid, g)
            if w is None:
                continue            # chore not defined by this costume → omit
                                    # (engine falls back to default_class)
            cls = classify_width(w) if is_mover else "BITMAP_PLANTED"
            e = {"class": cls, "w": w}
            if w > SPRITE_NATIVE_PX:
                e["fits_8_sprites"] = (w <= BIGSPRITE_CEILING_PX)
            anims[str(g)] = e
            classes.add(cls)
            if widest is None or w > widest:
                widest = w
        if not anims:
            dropped.append(coid)    # null/empty costume (CO_000, CO_109, …)
            continue
        stand = anims.get(str(STAND_GROUP))
        # Default for unlisted chores: the stand pose if present; else the widest
        # chore for a mover, or bitmap for a planted NPC.
        if stand:
            default_class = stand["class"]
        else:
            default_class = classify_width(widest) if is_mover else "BITMAP_PLANTED"
        costumes[str(coid)] = {
            "widest_native_px": widest if widest is not None else 0,
            "default_class": default_class,
            "anims": anims,
        }
        if len(classes) > 1:
            mixed.append(coid)

    # Hand overrides.  `force_class` re-stamps the WHOLE costume (default + every
    # chore) to one class — used to keep a specific static NPC cheap as a sprite,
    # or to flag an effect as OPAQUE_BLOB.  Per-anim overrides also supported.
    rc_ov = (overrides.get("render_classes") or {}).get("costumes", {})
    for coid, fields in rc_ov.items():
        c = costumes.setdefault(
            coid, {"widest_native_px": 0, "default_class": "SPRITE", "anims": {}})
        fc = fields.get("force_class")
        if fc:
            c["default_class"] = fc
            for e in c["anims"].values():
                e["class"] = fc
                e["_manual"] = True
            c["_forced"] = fc
        if "default_class" in fields:
            c["default_class"] = fields["default_class"]
        for g, cls in (fields.get("anims") or {}).items():
            e = c["anims"].setdefault(g, {"class": cls, "w": 0})
            e["class"] = cls
            e["_manual"] = True
    # A costume that rendered nothing but was re-added by an override (e.g. the
    # fire CO_086 → OPAQUE_BLOB) is no longer "dropped".
    dropped = [c for c in dropped if str(c) not in costumes]
    return costumes, mixed, dropped


CARRY_FROM_OVERRIDES = ("scale_tiered_costumes", "scale_tiered_script", "scale_tier_poses",
                        "scale_tier_chores", "cell_anchor_drop", "cell_anchor_drop_engine",
                        "cell_shrink")


def apply_pins(config):
    """data/<game>/actor_pins.json: values frozen from the hand-maintained
    actor_config.json this tool's output replaced (M4).  Each op sets
    ("value") or removes ("drop": true) the item at "path" (a key list), so
    the output reproduces the committed file; a pin is retired by deleting it
    once the miner's answer is right or the value moves to actor_overrides.json
    as curation.  Applied in every build, vanilla included: pins freeze
    behaviour, they do not curate."""
    p = _GP.base / "actor_pins.json"
    if not p.exists():
        return 0
    n = 0
    for op in json.loads(p.read_text()).get("ops", []):
        *parents, last = op["path"]
        node = config
        for k in parents:
            node = node.setdefault(k, {})
        if op.get("drop"):
            node.pop(last, None)
        else:
            node[last] = op["value"]
        n += 1
    return n


def lit(o):
    """Literal value of an IR operand, else None (variable/expression)."""
    if isinstance(o, dict) and o.get("type") == "literal":
        return o.get("value")
    return None


def room_id_from_dir(name):
    m = re.search(r"LF_(\d+)", name)
    return int(m.group(1)) if m else None


def actor_ops_fields(op):
    """Pull (costume, name, scale, talk) from an actor_ops op's ops list."""
    costume = name = scale = talk = None
    for entry in op.get("ops", []):
        if isinstance(entry, dict):
            if "Costume" in entry:
                try: costume = int(entry["Costume"])
                except (ValueError, TypeError): pass
            if "Name" in entry:
                name = str(entry["Name"])
            if "Scale" in entry:
                scale = entry["Scale"]
            if "TalkAnimNr" in entry:
                talk = entry["TalkAnimNr"]
    return costume, name, scale, talk


def mine_room(insts):
    """Return per-actor mined data for one room's instruction list."""
    A = lambda: {"walked": 0, "placed": False, "in_room": False,
                 "costumes": [], "positions": [], "anims": [],
                 "name": None, "talk": None}
    actors = defaultdict(A)
    nonlit_walks = 0
    nonlit_places = 0
    for op in insts:
        o = op.get("op", "")
        if o == "walk_to":
            a = lit(op.get("actor"))
            if a is None:
                nonlit_walks += 1
            else:
                actors[a]["walked"] += 1
        elif o == "put_actor":
            a = lit(op.get("actor"))
            if a is None:
                nonlit_places += 1
                continue
            actors[a]["placed"] = True
            x, y = lit(op.get("x")), lit(op.get("y"))
            if x is not None and y is not None:
                actors[a]["positions"].append([x, y])
        elif o == "put_actor_room":
            a = lit(op.get("actor"))
            if a is None:
                nonlit_places += 1
                continue
            actors[a]["placed"] = True
            if lit(op.get("room")) not in (0, None):
                actors[a]["in_room"] = True
        elif o == "actor_ops":
            a = lit(op.get("actor"))
            if a is None:
                continue
            costume, name, scale, talk = actor_ops_fields(op)
            if costume is not None:
                actors[a]["costumes"].append(costume)
            if name:
                actors[a]["name"] = name
            if talk:
                actors[a]["talk"] = talk
        elif o == "animate":
            a = lit(op.get("actor"))
            if a is not None:
                an = lit(op.get("anim"))
                if an is not None:
                    actors[a]["anims"].append(an)
    return actors, nonlit_walks, nonlit_places


def actor_widest(d):
    """(width, costume_id, anim, mirror) for the widest costume this actor
    loads, or (None, None, None, None)."""
    best = (None, None, None, None)
    for co in dict.fromkeys(d["costumes"]):
        w, a, m = costume_widest(co)
        if w is not None and (best[0] is None or w > best[0]):
            best = (w, co, a, m)
    return best


def classify_room(room, actors, nonlit_walks, nonlit_places, synth_alloc,
                  width_forced):
    """Build the config entry for one room; return (entry, warnings).
    `width_forced` collects (room, actor, costume, width) forced to bitmap by
    costume width (too wide for a sprite) for the confirm-list report."""
    warnings = []
    # Determine role per actor.
    movers = []           # (actor, walk_count) NPC movers (excl ego)
    statics = []          # actor ids that are placed but not walked (excl ego)
    forced = set()        # actors forced to bitmap by costume width
    for a, d in actors.items():
        if a == EGO:
            continue
        if not (d["placed"] or d["walked"]):
            continue
        # Width override: a costume too wide for the 12-game-px sprite cell can
        # never be a faithful sprite → force bitmap even if it walks.  Uses the
        # WIDEST costume the actor loads (an actor can wear a narrow figure AND a
        # wide vehicle, e.g. dock actor 10 = figure CO_077 + ship CO_097).
        w, wco, wanim, wmir = actor_widest(d)
        if w is not None and w > WIDTH_BITMAP_THRESHOLD:
            forced.add(a)
            d["_bake"] = (wco, wanim, wmir, w)   # widest costume drives the bake
            statics.append(a)
            width_forced.append((room, a, wco, w))
            continue
        if d["walked"] > 0:
            movers.append((a, d["walked"]))
        else:
            statics.append(a)

    # Priority: walk frequency desc, then actor id asc.  Top SPRITE_SLOTS keep
    # the sprite role; the rest spill to bitmap_fallback.
    movers.sort(key=lambda t: (-t[1], t[0]))
    sprite_movers = [a for a, _ in movers[:SPRITE_SLOTS]]
    overflow = [a for a, _ in movers[SPRITE_SLOTS:]]
    if overflow:
        warnings.append(
            f"room {room}: {len(movers)} literal movers {[a for a,_ in movers]} "
            f"> {SPRITE_SLOTS} slots → bitmap_fallback for {overflow} "
            f"(NOTE: static count overcounts simultaneity — verify these are "
            f"on screen AT ONCE; sequential movers recycle slots fine)")
    if nonlit_walks:
        warnings.append(
            f"room {room}: {nonlit_walks} non-literal walk_to (variable actor) — "
            f"hidden movers the heuristic can't resolve; review by hand")
    if nonlit_places:
        warnings.append(f"room {room}: {nonlit_places} non-literal put_actor(_room)")

    out_actors = {}
    def emit(a, role):
        d = actors[a]
        e = {"role": role}
        if d["name"]:
            e["name"] = d["name"]
        cos = list(dict.fromkeys(d["costumes"]))
        if cos:
            e["costumes"] = cos
        if role in ("bitmap", "bitmap_fallback"):
            bake = d.get("_bake")              # (costume, anim, mirror, width)
            if bake:
                e["width_forced"] = True
                e["costume"], e["anim"], e["mirror"] = bake[0], bake[1], bake[2]
                e["width_px"] = bake[3]
            else:
                if cos:
                    e["costume"] = cos[0]
                anims = [an for an in d["anims"] if an not in (250, 255)]
                e["anim"] = anims[0] if anims else 4
            if d["positions"]:
                e["x"], e["y"] = d["positions"][-1]
            e["synthetic_obj_id"] = synth_alloc(room, a)
        if d["talk"]:
            e["talk_anim"] = d["talk"]
        out_actors[str(a)] = e

    for a in sprite_movers:
        emit(a, "sprite")
    for a in overflow:
        emit(a, "bitmap_fallback")
    for a in sorted(statics):
        emit(a, "bitmap")

    entry = {"actors": out_actors}
    notes = {}
    if nonlit_walks:
        notes["nonlit_walks"] = nonlit_walks
    if nonlit_places:
        notes["nonlit_places"] = nonlit_places
    if overflow:
        notes["overflow"] = overflow
    if notes:
        entry["notes"] = notes
    return entry, warnings


def main():
    ap = argparse.ArgumentParser(description="Generate draft actor_config.json from the room scripts")
    add_game_arg(ap)
    ap.add_argument("--dry-run", action="store_true", help="report only; don't write")
    ap.add_argument("--room", type=int, help="focus report on one room")
    ap.add_argument("--out", help="write somewhere else (diff a regen against "
                                  "the shipped config without clobbering it)")
    args = ap.parse_args()
    _bind_game(getattr(args, "game", None))
    if args.out:                     # after _bind_game, which rebinds OUT
        global OUT
        OUT = Path(args.out)

    # Deterministic synthetic-id allocation over sorted (room, actor) bitmap
    # entries so re-runs are stable.  (room 28 / actor 3 = the bar pirates, the
    # one already baked at 1500, sorts to whatever index; ids are finalized when
    # the patches are batch-baked.)
    # SEED from the shipped config: a synthetic obj id is BAKED — into every
    # room .objimg sidecar, into actor_animations.json (base_obj_id /
    # presence_obj) and into actor_obj_map.json, which drain_putact.s reads to
    # show and hide presence actors.  Allocating them fresh renumbers the lot
    # (a dry run moved the bar pirates from 1500 to 1523) and every
    # baked frame then points at an object that no longer exists.  Keep what
    # exists, allocate only above the high-water mark.
    _alloc = {}
    _next = [SYNTH_BASE]
    _seeded = {}
    _ids_file = _GP.base / "synthetic_ids.json"   # a decision (plan M5)
    if _ids_file.exists():
        for _k, _v in json.loads(_ids_file.read_text()).get("ids", {}).items():
            _r, _a = _k.split("/")
            _alloc[(int(_r), int(_a))] = int(_v)
        _seeded = dict(_alloc)
        if _alloc:
            _next[0] = max(_alloc.values()) + 1
        print(f"synthetic ids: kept {len(_alloc)} from {_ids_file.name}, "
              f"next free {_next[0]}")

    def synth_alloc(room, actor):
        key = (room, actor)
        if key not in _alloc:
            _alloc[key] = _next[0]
            _next[0] += 1

        return _alloc[key]

    rooms_cfg = {}
    all_warnings = []
    width_forced = []
    counts = {"sprite": 0, "bitmap": 0, "bitmap_fallback": 0}
    costume_anims = defaultdict(set)   # costume_id -> {chore-group bases used}
    in_scope = shipped_rooms()                      # THIS cart only
    import costume_placements as _cp
    scripts_of = {room: files for room, _f, files in _cp.room_scripts(_GP)}
    for room in sorted(in_scope):
        if room not in scripts_of:
            continue
        # Merge all scripts in the room (EN/EX/LS_*).
        actors_all = defaultdict(lambda: {"walked": 0, "placed": False,
            "in_room": False, "costumes": [], "positions": [], "anims": [],
            "name": None, "talk": None})
        nlw = nlp = 0
        for f in scripts_of[room]:
            a_room, w, p = mine_room(f.insts)
            nlw += w; nlp += p
            for a, dd in a_room.items():
                t = actors_all[a]
                t["walked"] += dd["walked"]
                t["placed"] |= dd["placed"]
                t["in_room"] |= dd["in_room"]
                t["costumes"] += dd["costumes"]
                t["positions"] += dd["positions"]
                t["anims"] += dd["anims"]
                t["name"] = t["name"] or dd["name"]
                t["talk"] = t["talk"] or dd["talk"]
        if not actors_all:
            continue
        # Accumulate the chore-groups each costume is asked to play in shipped
        # rooms (stand/walk/talk always, plus any literal animate(actor,N) chore
        # — N<244, excluding the 250/255 facing/stop pseudo-anims).  This scopes
        # the render-class measurement to chores that actually run.
        for a, dd in actors_all.items():
            cos = [c for c in dict.fromkeys(dd["costumes"]) if c is not None]
            if not cos:
                continue
            groups = {STAND_GROUP, WALK_GROUP, TALK_GROUP}
            for n in dd["anims"]:
                if isinstance(n, int) and 0 <= n < 244 and n not in (250, 255):
                    groups.add(chore_group(n))
            for co in cos:
                costume_anims[co] |= groups
        entry, warns = classify_room(room, actors_all, nlw, nlp, synth_alloc,
                                     width_forced)
        if entry["actors"]:
            rooms_cfg[str(room)] = entry
        all_warnings += warns

    # (The carry-forward of fields the PREVIOUS run marked `_manual` is gone:
    # this tool reads no output of its own.  Curation decisions live in
    # actor_overrides.json; older values the miner no longer produces are
    # frozen in actor_pins.json, applied last.  plan_vanilla_and_recipes.md M4.)

    # Apply hand overrides (live-verified corrections) — they survive
    # regeneration, unlike editing the generated file directly.
    n_override = 0
    overrides_data = json.loads(OVERRIDES.read_text()) if OVERRIDES.exists() else {}
    if overrides_data:
        for room, actors in overrides_data.get("rooms", {}).items():
            for actor, fields in actors.items():
                e = rooms_cfg.get(room, {}).get("actors", {}).get(actor)
                if e is None:
                    # This miner walks ROOM directories, so an actor a GLOBAL
                    # cutscene dresses and places (SC_117 puts actor 6 into room
                    # 72 wearing CO_054) is never classified here.  Dropping the
                    # override loses its AC row and the actor renders as the
                    # placeholder silhouette.  Create the entry when the
                    # override says what it wears; without a costume there is
                    # nothing to build a row from, so still warn.
                    cos = fields.get("costume") or (fields.get("costumes") or [None])[0]
                    if cos is None:
                        all_warnings.append(
                            f"override room {room} actor {actor}: no such "
                            f"classified actor and no costume to create one "
                            f"from (ignored)")
                        continue
                    rooms_cfg.setdefault(room, {"actors": {}, "notes": {}})
                    e = rooms_cfg[room]["actors"].setdefault(actor, {
                        "role": "sprite",
                        "costumes": [int(cos)],
                        "costume": int(cos),
                        "_why": "override-only: placed by a global script, not "
                                "mined from the room's own scripts",
                    })
                    all_warnings.append(
                        f"override room {room} actor {actor}: created from the "
                        f"override (CO_{int(cos):03d}) — not mined from room "
                        f"scripts")
                mined = list(e.get("costumes") or [])
                e.update({k: v for k, v in fields.items() if not k.startswith("_")})
                if "only_costumes" in overrides_data:
                    # The override's costumes first, then the mined ones: the
                    # allowlist below picks from this list, and an actor the
                    # room scripts dress in something else (Loom room 9's
                    # actor 4) lost the costume the curator enabled here.
                    e["costumes"] = list(dict.fromkeys(
                        int(c) for c in [fields.get("costume")]
                        + list(fields.get("costumes") or []) + mined
                        if c is not None))
                e["_manual"] = sorted(k for k in fields if not k.startswith("_"))
                n_override += 1

    # "only_costumes" in the overrides: an allowlist for a game curated costume
    # by costume.  Mining casts every actor of every shipped room (Loom: 226
    # actors, 31 pooled costumes, tables that no longer fit the cart); with the
    # list, only sprite actors wearing a listed costume remain, wearing only it.
    only = overrides_data.get("only_costumes")
    if only is not None:
        only = {int(c) for c in only}
        costume_anims = defaultdict(set, {c: g for c, g in costume_anims.items()
                                          if c in only})
        for room in list(rooms_cfg):
            actors = rooms_cfg[room]["actors"]
            for actor, e in list(actors.items()):
                cos = [int(c) for c in (e.get("costumes") or [e.get("costume") or 0])
                       if int(c) in only]
                if e.get("role") != "sprite" or not cos:
                    del actors[actor]
                    continue
                e["costumes"], e["costume"] = cos, cos[0]
                for k in ("synthetic_obj_id", "width_forced"):
                    e.pop(k, None)
            if not actors:
                del rooms_cfg[room]

    for e in (a for r in rooms_cfg.values() for a in r["actors"].values()):
        counts[e["role"]] = counts.get(e["role"], 0) + 1

    # ---- render-class table (per costume, per chore) -----------------------
    # Ego is always a sprite walker (costume 1); guarantee its common chores.
    costume_anims[1] |= {STAND_GROUP, WALK_GROUP, TALK_GROUP}
    # Mover costumes = worn by a sprite-role actor (or the ego) anywhere → these
    # render as sprites; everything else is a planted bitmap (position-determinism).
    mover_costumes = {EGO}
    for rentry in rooms_cfg.values():
        for e in rentry["actors"].values():
            if e.get("role") == "sprite":
                cos = list(e.get("costumes", []))
                if "costume" in e:
                    cos.append(e["costume"])
                mover_costumes.update(cos)
    rc_costumes, rc_mixed, rc_dropped = build_render_classes(
        costume_anims, mover_costumes, overrides_data)

    # Cross-check the new table against the legacy per-actor `role`: a sprite
    # role whose stand chore measures too wide for a sprite is a latent conflict
    # (the role path and the per-chore width disagree) — surface it.
    for room, rentry in rooms_cfg.items():
        for actor, e in rentry["actors"].items():
            if e.get("role") != "sprite":
                continue
            co = e.get("costume")
            if co is None and e.get("costumes"):
                co = e["costumes"][0]
            rc = rc_costumes.get(str(co)) if co is not None else None
            if rc and rc["default_class"] != "SPRITE":
                all_warnings.append(
                    f"room {room} actor {actor}: role=sprite but CO_{co:03d} "
                    f"stand chore is {rc['default_class']} "
                    f"({rc['widest_native_px']}px) — render-class/role conflict")

    rc_counts = {"SPRITE": 0, "BITMAP_PLANTED": 0, "BIGSPRITE": 0, "OPAQUE_BLOB": 0}
    for c in rc_costumes.values():
        for a in c["anims"].values():
            rc_counts[a["class"]] = rc_counts.get(a["class"], 0) + 1

    # Chore-only sprite props: a
    # costume listed here gets a blob with NO stand/walk grid — just its curated
    # frames — and the runtime auto-loops its first CX row. Curator-declared, so it
    # is carried through from the overrides rather than inferred; a prop is a
    # curation decision, not something the IR can tell us.
    chore_only = sorted({int(c) for c in
                         (overrides_data.get("chore_only_costumes") or [])})

    config = {
        "version": 1,
        "sprite_slots": SPRITE_SLOTS,
        "chore_only_costumes": chore_only,
        "_comment": ("DRAFT generated by tools/graphics/gen_actor_config.py from the room scripts. "
                     "role: sprite=hardware sprite walker; bitmap=pre-baked "
                     "object-image (static); bitmap_fallback=overflow mover "
                     "rendered as coarse bitmap. Hand-curate; static mover "
                     "counts overcount simultaneity."),
        "ego": {"actor": EGO, "role": "sprite", "costume": 1,
                "_pool_costumes_comment": (
                    "Costumes the ego's own scripts switch INTO via actorOps "
                    "setCostume that are NOT the primary Bank-3 baked one (the "
                    "map/overview figures, the pole-climbing and crack figures). "
                    "Baked into the shared costume pool so load_ego_frame can "
                    "resolve them. "
                    "Carried from actor_overrides.json ego.pool_costumes (the "
                    "curation GUI's enable action writes both)."),
                # like chore_only_costumes: the overrides file is the durable
                # record, so a regen does not drop them (it used to).
                "pool_costumes": sorted({int(c) for c in
                                         ((overrides_data.get("ego") or {})
                                          .get("pool_costumes") or [])})},
        "rooms": rooms_cfg,
        "render_classes": {
            "_comment": (
                "Per-(costume, chore) render class for the sprite<->bitmap actor "
                "switch. The engine "
                "routes the actor draw on costumes[costume].anims[chore].class, "
                "falling back to default_class. chore = (anim//4)*4 (facings are "
                "chore..chore+3); w = max content width (native px) over those "
                "facings and cycle frames. class SPRITE if w<=sprite_native_px, "
                "else BITMAP_PLANTED (planted bitmap). BIGSPRITE/OPAQUE_BLOB are "
                "override-only (set via actor_overrides.json render_classes block) "
                "until the determinism analysis + BIGSPRITE subsystem land."),
            "thresholds": {"sprite_native_px": SPRITE_NATIVE_PX,
                           "bigsprite_ceiling_native_px": BIGSPRITE_CEILING_PX},
            "costumes": rc_costumes,
        },
    }

    # Hand-curated top-level sections the miner cannot infer (sprite-size
    # tier budget), carried from the overrides file with their comments.
    for k, v in overrides_data.items():
        base = k.lstrip("_")
        if any(base.startswith(t) for t in CARRY_FROM_OVERRIDES):
            config[k] = v

    # ---- report ----
    print(f"Scoped to {len(in_scope)} shipped rooms; {len(rooms_cfg)} have actors")
    print(f"Roles: {counts}   hand-overrides applied: {n_override}")
    print(f"\nWidth-forced BITMAPS (costume native px > {WIDTH_BITMAP_THRESHOLD} "
          f"→ too wide for a sprite; CONFIRM these):")
    if width_forced:
        for room, a, co, w in sorted(width_forced):
            print(f"  room {room:>3} actor {a:>2}  CO_{co:03d}  {w}px")
    else:
        print("  (none)")
    print(f"\nRender-class table: {len(rc_costumes)} costumes, "
          f"{sum(len(c['anims']) for c in rc_costumes.values())} chore entries "
          f"{rc_counts}")
    if rc_dropped:
        print(f"Dropped (render nothing): {sorted(rc_dropped)}")
    print(f"MIXED costumes (both SPRITE and bitmap chores — the switch cases):")
    if rc_mixed:
        for co in sorted(rc_mixed):
            c = rc_costumes[str(co)]
            bits = " ".join(
                f"a{g}:{a['class'].split('_')[0][:4]}({a['w']})"
                for g, a in sorted(c["anims"].items(), key=lambda kv: int(kv[0])))
            print(f"  CO_{co:03d}  {bits}")
    else:
        print("  (none)")
    print(f"\nOverflow / review warnings ({len(all_warnings)}):")
    for w in all_warnings:
        print("  ! " + w)

    if args.room is not None:
        e = rooms_cfg.get(str(args.room))
        print(f"\n--- room {args.room} ---")
        print(json.dumps(e, indent=2) if e else "  (no placed/walked actors)")

    # Pins last, after the report (which reads the mined tables): they freeze
    # the output, not the analysis.
    n_pins = apply_pins(config)
    print(f"Pins applied (actor_pins.json): {n_pins}")
    # A synthetic id that reaches the output without a synthetic_ids.json
    # entry is new: it is stable only once recorded there.
    for room, rd in (config.get("rooms") or {}).items():
        for actor, e in (rd.get("actors") or {}).items():
            sid = e.get("synthetic_obj_id")
            if sid is not None and _seeded.get((int(room), int(actor))) != sid:
                print(f"  ! room {room} actor {actor}: NEW synthetic obj id {sid}; "
                      f"add \"{room}/{actor}\": {sid} to synthetic_ids.json "
                      f"before baking it")
    if not args.dry_run:
        OUT.write_text(json.dumps(config, indent=1))
        print(f"\nWrote {OUT}")
    else:
        print("\n(dry-run: not written)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
