"""Per-game converter configuration (data/<game-id>/patches.json).

The converter modules stay game-agnostic; every game-specific table
(global-var remaps, dynamic-class bits, allocator pins/gaps, local pools,
inline-synthesis rules, …) lives in the active game's patches.json and is
fetched through section().

Sections are REQUIRED: a game that needs nothing for a section declares it
explicitly empty ({} / []) rather than omitting it.  Silent absence-defaults
are exactly how the Phase-1 pseudorooms/patches fallback bugs happened —
a missing section must fail the build loudly, not quietly convert wrong.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import json
import os
import sys
from pathlib import Path

_TOOLS_DIR = TOOLS
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))
from game_paths import GamePaths  # noqa: E402

_cache = {}


def config_path() -> Path:
    return GamePaths().patches


def _no_dup_keys(path, pairs) -> dict:
    """json object hook: a key given twice is an error.  json.load keeps the
    LAST value silently, so a second `"21": [...]` under object_literals
    dropped room 21's library-book entry and broke the voodoo lady's recipe
    check."""
    seen = {}
    for k, v in pairs:
        if k in seen:
            raise SystemExit(f"game_config: {path}: key {k!r} appears twice in "
                             f"one object; merge the entries")
        seen[k] = v
    return seen


def _load() -> dict:
    path = config_path()
    key = str(path)
    if key not in _cache:
        if not path.exists():
            raise SystemExit(
                f"game_config: per-game patch config not found: {path}\n"
                "The converter cannot run without it — even a game with no "
                "patches needs the file with explicit empty sections.")
        with open(path) as f:
            cfg = json.load(f, object_pairs_hook=lambda pairs: _no_dup_keys(path, pairs))
        # A generated whole-game map (tools/convert/gen_global_map.py) owns these.
        gm = GamePaths().global_map
        if gm.exists():
            with open(gm) as f:
                m = json.load(f)
            cfg['global_remap'] = m['global_remap']
            cfg['indexed_array_map'] = m['indexed_array_map']
            cfg['class_alloc'] = {**cfg['class_alloc'],
                                  'game_max_bit': m['class_alloc_game_max_bit']}
            cfg['_bit_remap'] = m['bit_remap']
            cfg['_array_members'] = m['array_members']
        _cache[key] = cfg
    return _cache[key]


def bit_remap() -> dict:
    """SCUMM Bit[n] -> packed bit, from global_map.json; {} = identity."""
    return {int(k): v for k, v in _load().get('_bit_remap', {}).items()}


def array_members() -> dict:
    """SCUMM global -> its RAM array's base, from global_map.json.  Literal
    accesses to these go through the array (util.lower_array_literals)."""
    return {int(k): v for k, v in _load().get('_array_members', {}).items()}


def section(name: str):
    cfg = _load()
    if name not in cfg:
        raise SystemExit(
            f"game_config: required section '{name}' missing from "
            f"{config_path()} — declare it (explicitly empty if this game "
            "needs nothing there). Missing-section silent defaults are "
            "banned: game knowledge lives in the game's config, never in "
            "a converter default.")
    return cfg[name]


def verb_save_restore() -> bool:
    """game.json verb_slots.save_restore: saveVerbs/restoreVerbs are lowered
    (OP_SAVE_VERBS) and the engine keeps per-verb save ids; otherwise the
    sites are dropped with a warning (MI1 today: replay-gated)."""
    return bool(GamePaths().manifest().get('verb_slots', {}).get('save_restore'))


def dialect_flag(name: str) -> bool:
    """game.json "dialect".<name> is true.  Converter-side dialect facts
    (e.g. wait_for_actor_waits: v3's 0x3B really waits in Indy3, ScummVM
    o3_waitForActor, and is a NOP in Loom); the reader's own flags live in
    the same section (scumm_reader._dialect_of)."""
    return GamePaths().manifest().get('dialect', {}).get(name) is True


def lights() -> bool:
    """game.json "lights" is declared: lights(a, 0, 0) is lowered to
    Var[VAR_CURRENT_LIGHTS] = a (ScummVM o5_lights) and the engine renders
    dark rooms / the flashlight (docs/archive/plan_lights.md).  Undeclared (MI1):
    lights() stays dropped, byte-identical to before."""
    return bool(GamePaths().manifest().get('lights'))


def var_current_lights() -> int:
    """VAR_CURRENT_LIGHTS's index: Var[12] in v1-v2, Var[9] in v3-v5
    (ScummVM setupScummVars, vars.cpp:137/168).  gen_game_limits.py derives
    VAR_CURRENT_LIGHTS_ADDR the same way."""
    return 12 if scumm_version() <= 2 else 9


def sound_kludge_mode():
    """game.json "dialect".sound_kludge: which soundKludge calls reach the VM.
    None drops them all (every game that declares nothing).  "queries_only"
    keeps the commands that answer in VAR_SOUNDRESULT, for carts with no iMUSE
    driver.  "queries_and_starts" also turns a start, direct or queued for a
    marker, into an immediate startSound: songs cut at the room change, on
    today's driver.  "relay" keeps the commands the Format C player knows, for the
    song relay.  "full" keeps every command, flushes included."""
    mode = GamePaths().manifest().get('dialect', {}).get('sound_kludge')
    if mode not in (None, 'queries_only', 'queries_and_starts', 'relay', 'full'):
        sys.exit(f"game_config: dialect.sound_kludge {mode!r} is not "
                 "queries_only, queries_and_starts, relay or full")
    return mode


def sound_id(sid: int) -> int:
    """game.json "dialect".sound_id_remap: the id a literal sound id has on the
    cart.  The driver's id table stops at 127, so a song above that needs a free
    id below it.  Only literal ids can be remapped; gen_snd_tracks.py files the
    track under the same id."""
    remap = GamePaths().manifest().get('dialect', {}).get('sound_id_remap', {})
    return remap.get(str(sid), sid)


def sentence_var(name: str):
    """game.json "sentence_vars".<name>: the global the game's OWN scripts use
    for a piece of live sentence state (verb / obj1 / obj2 / awaiting /
    default_verb / hover_obj / remembered_verb), or None.  SCUMM v3-v5 keep
    none of these in the engine (ScummVM sets VAR_ACTIVE_* for v0-v2 only):
    the sentence script receives (verb, objA, objB) as its args and the
    game's scripts keep whatever globals they like (MI1 107..111/180/181,
    Indy3 59..61).  The converter's doSentence lowering and the engine's
    sentence-reset/hover code read the slots from here, never from a
    constant; the same section feeds tools/build/gen_game_limits.py."""
    sv = GamePaths().manifest().get('sentence_vars')
    if sv is None:
        raise SystemExit(
            "game_config: game.json has no \"sentence_vars\" section — every "
            "game must declare its live sentence globals (null = none).")
    return sv.get(name)


def int_keyed(name: str) -> dict:
    """section() for {"<int>": value} maps -> {int: value}."""
    return {int(k, 0): v for k, v in section(name).items() if not k.startswith('_')}


def parse_int(v):
    """Accept JSON ints or "0xNNNN" hex strings."""
    return v if isinstance(v, int) else int(v, 0)


# --- Dialect selection (roadmap Phase 2 item 5) -----------------------------
# The converter's semantic model is SCUMM v4/v5 (ScummVM's script_v5 family;
# v4 = v5 opcode table + ~10 overrides). v3 (Loom EGA, docs/plans/plan_loom_ega_v3.md)
# decodes through the same reader with v3 overrides on top (setBoxFlags,
# waitForSentence, roomOps/print operand order — tools/lib/scumm_reader.py).
# v3 SEMANTICS (bit vars aliasing Var[], per-game global space, ...) are
# still M2 work; the census gate (M2.13) is what keeps them honest.
SUPPORTED_SCUMM_VERSIONS = (3, 4, 5)


def scumm_version() -> int:
    """The active game's SCUMM version from data/<game-id>/game.json."""
    from scumm_reader import scumm_version as _v
    return _v()


def ego_dynamic() -> bool:
    """game.json "ego".dynamic: VAR_EGO is a runtime value (Zak's kid switch,
    docs/plans/plan_zak_fmtowns_v3.md section 2).  Off, the converter folds
    Var[1] to the literal actor 1, as it always has."""
    return bool(GamePaths().manifest().get('ego', {}).get('dynamic'))


def num_actors() -> int:
    """Actor-id ceiling: SCUMM object numbers BELOW this are actor ids.
    ScummVM runs v4/v5 games with 13 actors (30 first appears at v7), so 13
    is the dialect default; a game manifest may override via game.json
    "num_actors". Used to route the actor classes (20/21/22, ScummVM
    Actor::classChanged) to OP_ACTOR_CLASS (util.emit_actor_class)."""
    return int(GamePaths().manifest().get('num_actors', 13))


def pool_base() -> int:
    """game.json limits.pool_base: first pool object id (default 40000)."""
    return int(GamePaths().manifest().get('limits', {}).get('pool_base', 40000))


def room_msg_wide(room=None) -> bool:
    """game.json limits.room_msg_wide: the rooms over 255 messages.  With no
    room: does the game have any (the runtime and table format switch)."""
    rooms = GamePaths().manifest().get('limits', {}).get('room_msg_wide', ())
    return bool(rooms) if room is None else room in rooms


def section_opt(name: str):
    """A patches.json section only some games declare, or None."""
    return _load().get(name)


def objid_globals(room) -> set:
    """patches.json objid_globals (optional): {room: [globals]} that hold an
    object, so a literal compared with (or stored in) one is an object id and
    remaps like one, pool objects included.  "*" applies to every room and to
    the global scripts: Zak's SC_015 copies the active sentence's objects into
    Var[50]/[51] for every verb handler, like v5's VAR_ACTIVE_OBJECT."""
    sec = _load().get('objid_globals') or {}
    return set(sec.get(str(room), ())) | set(sec.get('*', ()))


def local_globals(room, stem) -> dict:
    """patches.json locals_in_globals (optional): {local id: global} for a script."""
    sec = _load().get('locals_in_globals') or {}
    return {int(k): v for k, v in sec.get(f'{room}.{stem}', {}).items()}


def mixed_verbs() -> bool:
    """game.json verb_slots.mixed_verbs: text and image verbs share the panel
    (v5, MI2).  Images bind from any room (the v5 sub-op names it), text verbs
    keep C64 colours, and Dim counts as On: the bit is IMAGE here."""
    return bool(GamePaths().manifest().get('verb_slots', {}).get('mixed_verbs'))


def has_image_verbs() -> bool:
    """game.json verb_slots.image_verbs (plan_loom_ega_v3.md M5.1): the game
    binds object images to verbs, so every verb sub-op must reach the verb
    table and the image-verb service (no MI1-only 1-byte OP_VERB_OFF)."""
    return bool(GamePaths().manifest().get('verb_slots', {}).get('image_verbs'))


def has_verb_slot(verb_id: int) -> bool:
    """True when game.json verb_slots.ranges gives this verb id a verb-table
    slot (gen_game_limits.py / vm_verb_slot_index)."""
    return any(lo <= verb_id <= hi for lo, hi in
               GamePaths().manifest().get('verb_slots', {}).get('ranges', []))


def verb_label_index(verb_id: int):
    """game.json verb_slots.labels: the label
    index of a SCUMM64 verb id whose VerbOps Name text the engine keeps, or
    None.  Labels are numbered through the ranges in order (a bare [lo, hi]
    is one range), exactly as gen_game_limits.py numbers them.  A literal-id
    Name on a labelled verb is emitted inline (VERB_TEXT_INLINE)."""
    ranges = GamePaths().manifest().get('verb_slots', {}).get('labels') or []
    if ranges and isinstance(ranges[0], int):
        ranges = [ranges]
    base = 0
    for lo, hi in ranges:
        if lo <= verb_id <= hi:
            return base + verb_id - lo
        base += hi - lo + 1
    return None


def actor_palette() -> bool:
    """game.json "actor_palette": actorOps Palette reaches the engine (var
    operands staged like STEP_DIST) and recolours an NPC's per-sprite colour;
    otherwise every Palette op is dropped at convert time (the VM would only
    skip it)."""
    return bool(GamePaths().manifest().get('actor_palette'))


def ego_silhouette() -> bool:
    """game.json "ego_silhouette": actorOps Palette reaches the VM so a
    remap of every listed ego costume colour to ONE colour draws the ego as
    a silhouette in it (Loom room 65's SC_32/SC_33).  Kept even without
    "actor_palette"; the VM then ignores Palette ops on any other actor."""
    return bool(GamePaths().manifest().get('ego_silhouette'))


def has_label_font() -> bool:
    """game.json "label_font" (plan_loom_ega_v3.md M5.4/M5.5): print(254)
    labels and drawBox render pixel-exact in the game's own charset through
    OP_PRINT_GLYPH / OP_DRAW_BOX (scumm2mi64/glyph_print.py) instead of MI1's
    cell-based OP_PRINT_AT."""
    return bool(GamePaths().manifest().get('label_font'))


_ui_font_cache = {}


def ui_font_advances():
    """game.json "ui_font": {ascii code: advance
    in fat pixels} of the proportional font the runtime draws in-bitmap labels
    with, or None for a game without one (fixed 4-px cells)."""
    path = GamePaths().ui_font_path()
    if path is None:
        return None
    if path not in _ui_font_cache:
        import sys
        sys.path.insert(0, str(TOOLS))
        from gen_ui_font import parse_font, runtime_advances
        # keyed by the codes the converted text holds (accented letters
        # renumbered compactly: gen_ui_font.ext_code_map)
        _ui_font_cache[path] = runtime_advances(parse_font(str(path)))
    return _ui_font_cache[path]


def ui_text_width(text):
    """Width of `text` in fat pixels in the game's UI font, None without one."""
    adv = ui_font_advances()
    if adv is None:
        return None
    return sum(adv.get(ord(c), adv[32]) for c in text)


# CP437 0x80..0xA5 (letters with diacritics, a few symbols) -> the plain text
# a font without the glyph shows instead.
CP437_FOLD = dict(zip(range(0x80, 0xA6), [
    'C', 'u', 'e', 'a', 'a', 'a', 'a', 'c', 'e', 'e', 'e', 'i', 'i', 'i', 'A', 'A',
    'E', 'ae', 'AE', 'o', 'o', 'o', 'u', 'u', 'y', 'O', 'U', '', '', '', '', 'f',
    'a', 'i', 'o', 'u', 'n', 'N']))
# CP437 past 0xA5 that translated releases print (German sharp s, Spanish
# inverted marks, French guillemets).
CP437_FOLD.update({0xA8: '?', 0xAD: '!', 0xAE: '"', 0xAF: '"', 0xE1: 'ss'})
_cp437_text = {}


def cp437_text():
    """For an input whose game.json extract.inputs entry says "charset":
    "cp437" (a translated release that prints accented letters: MI1 EGA IT,
    Loom EGA DE), {source code: text} for every high code the converter
    knows: a code the game's UI font has a glyph for becomes its runtime
    code (gen_ui_font.ext_code_map: the font's accented letters numbered
    0x80.. compactly), any other folds to its plain letter(s) (CP437_FOLD).
    None for any other input, whose few such bytes keep the converter's old
    folding (the English release's 'M\x88l\x82e' -> 'Melee'), so its output
    does not change (docs/archive/plan_vanilla_and_recipes.md M8)."""
    gp = GamePaths()
    key = (str(gp.unpacked), str(gp.ui_font_path()))
    if key not in _cp437_text:
        table = None
        if gp.input().get("charset") == "cp437":
            emap = ui_font_ext_map()
            table = dict(CP437_FOLD)
            table.update({c: chr(rc) for c, rc in emap.items()})
        _cp437_text[key] = table
    return _cp437_text[key]


def ui_font_ext_map():
    """{source code: runtime code} of the UI font's accented letters ({} for
    a game without a font or without such letters)."""
    path = GamePaths().ui_font_path()
    if path is None:
        return {}
    import sys
    sys.path.insert(0, str(TOOLS))
    from gen_ui_font import parse_font, ext_code_map
    return ext_code_map(parse_font(str(path)))


def fold_text(text):
    """text with every CP437 letter the UI font lacks folded (cp437_text);
    unchanged for an input that is not cp437.  For text that reaches the
    cart as raw bytes (object names read from the OC blocks)."""
    table = cp437_text()
    if not table or not any(ord(c) in table for c in text):
        return text
    return ''.join(table.get(ord(c), c) for c in text)


def text_prewrap_column():
    """game.json "text".wrap_column (plan_loom_ega_v3.md M5.9), or None.

    Set by a game without automatic word wrap (SCUMM v3): its messages are
    pre-broken at build time, only where a line does not fit the screen's
    cells (scumm2mi64.util.wrap_message), and the runtime wrap moves to the
    same column.  None = MI1's runtime-only wrap at column 25."""
    text = GamePaths().manifest().get('text')
    if not text or 'wrap_column' not in text:
        return None
    return int(text['wrap_column'])


def text_wrap_column() -> int:
    """The runtime wrap column (game.json "text".wrap_column, default 25 —
    gen_game_limits.py's GAME_TEXT_WRAP_COL)."""
    return int((GamePaths().manifest().get('text') or {}).get('wrap_column', 25))


def text_position() -> str:
    """game.json "text".position: "none"
    (default), "pos", "overhead_x" or "overhead"."""
    return (GamePaths().manifest().get('text') or {}).get('position', 'none')


def max_objects() -> int:
    """SCUMM64 compact-object-id ceiling (game.json limits.max_objects).

    Ids in [compact_id_base, max_objects) have an obj_state slot and can be
    owned; everything at or above it is identity/pool space with no ownership
    storage.  Mirrors game_limits.h MAX_OBJECTS."""
    return int(GamePaths().manifest()['limits']['max_objects'])


def require_supported_dialect() -> int:
    v = scumm_version()
    if v not in SUPPORTED_SCUMM_VERSIONS:
        raise SystemExit(
            f"game_config: SCUMM v{v} dialect not implemented yet "
            f"(supported: {SUPPORTED_SCUMM_VERSIONS}).")
    return v
