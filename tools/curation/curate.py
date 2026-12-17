#!/usr/bin/env python3
"""
SCUMM64 animation-curation GUI — decide what animates, against what space is left.

    python3 tools/curation/curate.py            # then open http://127.0.0.1:5064

The curation loop this replaces is:
read a 190-row JSON, run a preview tool, run a measuring bake, hand-edit
animation_overrides.json, re-run the emitter, read a text accountant.  Here it
is one screen: rows on the left with their marginal cost, previews on the
right, and a budget meter that moves as you toggle.

WRITE SCOPE — deliberately narrow.  The animation tab writes exactly ONE file,
`data/<game>/animation_overrides.json`.  (The Backgrounds tab, tools/curation/curate_bg.py,
owns its own scope: bg_curation.json plus the one room's view.png / room.json /
re-baked sidecars — see that module.)  It never touches room sidecars, the
generated catalog, or the cart.  Measuring a planted pose shells out to
`gen_actor_patches.py --measure-only`, which computes the changed-cell cost
without writing.  Baking stays a CLI+git operation where the diff is visible.

Costs shown:
  object   0 B — the frame images already ship; these rows are decisions about
                 whether the loop RUNS, not about space.
  planted  22 B per changed cell, per placement — must be measured; an
           unmeasured included row poisons the meter on purpose.
  sprite   128 B per DISTINCT cell the v3 emitter adds (anim_frames.bake_plan,
           pinned to tools/graphics/pool_blob).  The frame directory stores each physical
           frame once and points every reference at it, so a cell the stand/walk
           pool already ships is free — except on a CHORE-ONLY prop, which has
           no pool to credit against.  Without `frames_keep`, the bulk 1-in-4
           estimate from the catalog is used.  Only costumes in the NPC pool
           bake at all; the rest are flagged.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import threading
import traceback
from io import BytesIO
from pathlib import Path

_TOOLS = TOOLS
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

# Some imports below bind the game at import time (gen_actor_config and
# gen_actor_patches keep a GamePaths() of $SCUMM64_GAME), so --game has to reach
# the environment before them, not only argparse.
for _i, _a in enumerate(sys.argv):
    if _a == '--game' and _i + 1 < len(sys.argv):
        os.environ['SCUMM64_GAME'] = os.environ['MI64_GAME'] = sys.argv[_i + 1]
    elif _a.startswith('--game='):
        os.environ['SCUMM64_GAME'] = os.environ['MI64_GAME'] = _a.split('=', 1)[1]

from flask import Flask, jsonify, request, send_file, send_from_directory  # noqa: E402
from werkzeug.exceptions import HTTPException                              # noqa: E402

import anim_frames                                             # noqa: E402
import anim_object_recon                                       # noqa: E402
import costume_placements                                      # noqa: E402
import gen_animation_catalog as gac                            # noqa: E402
import objimg_contact_sheet as ocs                             # noqa: E402
import render_costume as rc                                    # noqa: E402
from game_paths import GamePaths, add_cart_arg, add_game_arg   # noqa: E402
import curate_games                                            # noqa: E402

app = Flask(__name__, static_folder=None)
def _curatable(game):
    """None when this GUI can open `game`, else why not (the dropdown greys it)."""
    if not GamePaths(game).recipe_stack()['recipes']:
        return 'no recipe folder yet (data/<game>/recipes/)'
    return None


curate_games.install(app, lambda: STATE.get('game'), _curatable)   # game dropdown + switch

import curate_bg                                               # noqa: E402
app.register_blueprint(curate_bg.bp)   # "Backgrounds" tab: tools/curation/curate_bg.py


@app.errorhandler(404)
@app.errorhandler(500)
@app.errorhandler(Exception)
def _json_errors(e):
    """Always answer the fetch() layer in JSON.  Flask's default HTML error
    page made every failure surface in the UI as the useless
    "JSON.parse: unexpected character at line 1 column 1"."""
    code = getattr(e, 'code', 500)
    if code == 500 and not isinstance(e, HTTPException):
        app.logger.exception('unhandled error')
        return jsonify({'error': f'{type(e).__name__}: {e}',
                        'traceback': traceback.format_exc()[-3000:]}), 500
    return jsonify({'error': getattr(e, 'description', str(e)),
                    'status': code}), code

# The costume renderers key transparency on a background colour rather than an
# alpha channel.  Pick one no EGA/C64 palette entry can collide with, then punch
# it out below so frames sit on the page background instead of on a magenta slab.
CHROMA = (255, 0, 254)

# Pixel aspect ratio.  The C64 (and EGA) put a 320x200 frame on a 4:3 display,
# so a pixel is NOT square: its width is (4/3)/(320/200) = 0.833 of its height.
# Rendering the frames 1:1 therefore makes every figure ~20% too wide/squat.
# Stretch vertically by 1/0.833 = 1.2 to show the proportions the player sees.
# (Multicolor pixels are already handled upstream: codes_preview and
# render_object emit them 2 image px wide, i.e. in hires-equivalent space, so
# this one correction is the whole story for both backends.)
PAR_STRETCH = 1.2

STATE = {
    'game': None,
    'gp': None,
    'rows': None,
    'applied': None,
    'budget': gac.DEFAULT_BUDGET,
    'room_labels': None,
    'spr_auto': {},
    'id_map': None,
    'lock': threading.Lock(),
}


def _dechroma(img):
    """RGB with CHROMA pixels -> RGBA with those pixels transparent."""
    img = img.convert('RGBA')
    px = img.load()
    for y in range(img.height):
        for x in range(img.width):
            if px[x, y][:3] == CHROMA:
                px[x, y] = (0, 0, 0, 0)
    return img


def _par(img):
    """Apply the 4:3 pixel aspect (see PAR_STRETCH) with nearest-neighbour, so
    the art stays crisp rather than being smoothed into mush."""
    from PIL import Image
    return img.resize((img.width, round(img.height * PAR_STRETCH)),
                      Image.NEAREST)


def _png(img, par=True):
    if par:
        img = _par(img)
    buf = BytesIO()
    img.save(buf, 'PNG')
    buf.seek(0)
    return send_file(buf, mimetype='image/png')


# --------------------------------------------------------------- catalog --
def room_labels():
    """room id -> short name, from the converted room directory names
    (room_028_bar -> "bar").  The only place a human-readable room name exists
    in the data without parsing the game's own strings."""
    if STATE.get('room_labels') is None:
        out = {}
        for d in sorted(STATE['gp'].rooms.glob('room_*')):
            m = re.match(r'room_(\d+)_(.+)$', d.name)
            if m and d.is_dir():
                out[int(m.group(1))] = m.group(2).replace('_', ' ')
        STATE['room_labels'] = out
    return STATE['room_labels']


def _clean_name(s):
    r"""Actor names come out of the game data with raw codepage bytes escaped as
    text — "Citizen of M\x88l\x82e".  Decode them (the SCUMM PC data is CP437)
    so the row reads "Citizen of Mêlée" and, more to the point, so typing
    "melee" in the filter box finds it."""
    def sub(m):
        try:
            return bytes([int(m.group(1), 16)]).decode('cp437')
        except Exception:
            return m.group(0)
    return re.sub(r'\\x([0-9a-fA-F]{2})', sub, s)


def _annotate_rooms(rows):
    """Give each row the ROOMS its costume appears in, and WHO wears it.

    A catalog row is keyed by costume, which tells you nothing about where the
    thing you are looking at lives — so finding "the lookout" meant opening
    costumes one at a time until one looked right.  costume_placements already
    knows (actor_config for bitmap actors, the converted scripts for the rest);
    this just hangs it on the row so the list can be filtered and sorted by it.
    """
    # refresh: the module caches per game, and rebuild() runs exactly when
    # actor_config moved (the stamp) — a hand-added wearer must show up here.
    pl = costume_placements.placements(STATE['game'], refresh=True)
    for r in rows:
        cos = r.get('costumes') or (
            [r['costume']] if r.get('costume') is not None else [])
        rooms, who = set(), []
        for c in cos:
            try:
                places = pl.get(int(c), [])
            except (TypeError, ValueError):
                continue
            for p in places:
                rooms.add(int(p['room']))
                n = _clean_name((p.get('name') or '').strip('"').strip())
                if n and n not in who:
                    who.append(n)
        if r.get('room') is not None:
            rooms.add(int(r['room']))
        r['rooms'] = sorted(rooms)
        r['who'] = who[:3]
    return rows


def rebuild(force_remine=True, emit=True):
    """Re-run the emitter's pipeline in-process so the GUI always shows exactly
    what `gen_animation_catalog.py` would compute — and, unless told otherwise,
    WRITE that result to animation_catalog.json, which is what the build reads.
    See _emit_catalog for why the write is not optional in practice."""
    with STATE['lock']:
        rows, applied = gac.build_catalog(game=STATE['game'])
        STATE['rows'], STATE['applied'] = _annotate_rooms(rows), applied
        STATE['stamp'] = _input_stamp()
        if emit:
            try:
                _emit_catalog()
            except Exception as exc:            # never lose a decision over this
                print(f"  !! could not write animation_catalog.json: {exc}")
    return rows


def current_budget():
    """The free pool as of the LAST BUILD, re-read every time.

    Latching it at startup made the meter drift the moment the curator rebuilt —
    it showed 55,571 B while the cart on disk had 54,923 B. And the pinned
    DEFAULT_BUDGET drifts far worse: pinned at 80,839 B on 2026-07-04, it was
    still being shown in mid-August when the real pool had been 46,523 B since
    2026-07-17. A budget tool that is 35 KB optimistic is worse than no budget
    tool, so prefer the file the build writes and say how old it is."""
    if STATE.get('budget_override') is not None:
        return STATE['budget_override'], None
    live, _path, mtime, _d = _freemap()
    if live:
        return live, mtime
    return gac.DEFAULT_BUDGET, None


_BUILT_PRICE = {}      # (costume, frames, spr) -> what the catalog charges for them


def _sprite_price(row, keep):
    """The catalog's price for `keep` on this sprite row — the same pricing
    (gen_animation_catalog.apply_frame_keeps) as the row's own cost_bytes, so
    the meter's "since the build" difference compares like with like."""
    key = (row.get('costume'), tuple(keep), row.get('spr'))
    if key not in _BUILT_PRICE:
        r2 = dict(row, frames_keep=list(keep), backend='sprite')
        r2.pop('cost_bytes', None)
        gac.apply_frame_keeps([r2], game=STATE['game'])
        _BUILT_PRICE[key] = r2.get('cost_bytes') or 0
    return _BUILT_PRICE[key]


def _pending_since_build(rows, shipped):
    """What the curation changed since the build that measured the free pool,
    as {'sprite': B, 'planted': B, 'ships_nothing': [row ids]}.

    The pool the build measures already holds everything that build packed
    (the NPC pool's curated sprite frames, every room's object images), so
    charging the rows' full cost against it counted them twice, and a bake
    made after the build (new planted frames) never counted at all.

    planted: per room whose .objimg sidecars changed since the build (every
      planted bake lands there), its packed size now minus the packed size
      the build recorded — computed by the build's own per-room transforms
      (build_crt.objimg_room_packed_bytes), since packing shares background
      cells: the troll's sidecar grew 14.6 KB for 9 KB packed.
    sprite: per pooled costume, the catalog price of its frames now minus the
      price of the frames the build shipped.  A row whose costume nothing
      pools ships nothing (its needs_review says so) and counts 0."""
    keep_built = shipped.get('sprite_keep') or {}
    sprite, nothing = 0, []
    for r in rows:
        if r.get('backend') != 'sprite' or r.get('costume') is None:
            continue
        keep = r.get('frames_keep') or []
        now = r.get('cost_bytes') or 0
        if not (r.get('include') and keep):
            now = 0
        elif r.get('needs_review'):
            nothing.append(r['id'])
            now = 0
        built = keep_built.get(str(r['costume']))
        was = _sprite_price(r, built) if built else 0
        sprite += now - was
    planted = 0
    rec = shipped.get('objimg_rooms') or {}
    bc = _build_crt()
    for rd in bc.ROOM_DEFS:
        was = rec.get(str(rd['scumm_id'])) or {'packed': 0, 'sidecars': {}}
        sig = bc.objimg_sidecar_signature(rd)
        if sig == was['sidecars']:
            continue
        key = (rd['scumm_id'], json.dumps(sig, sort_keys=True))
        if key not in _PACKED_NOW:
            with contextlib.redirect_stdout(io.StringIO()):
                _PACKED_NOW[key] = bc.objimg_room_packed_bytes(rd)
        planted += _PACKED_NOW[key] - was['packed']
    return {'sprite': sprite, 'planted': planted, 'ships_nothing': nothing}


_PACKED_NOW = {}      # (room, sidecar signature) -> packed bytes
_BC = []


def _build_crt():
    """tools/build/build_crt.py as a module (for its per-room objimg packing), loaded
    once for this game.  It reads its game from $SCUMM64_GAME at import."""
    if not _BC:
        os.environ['SCUMM64_GAME'] = os.environ['MI64_GAME'] = STATE['game']
        argv, sys.argv = sys.argv, ['build_crt.py']
        try:
            import build_crt
        finally:
            sys.argv = argv
        if STATE.get('cart'):
            # The import loads carts[0]; --cart re-resolves the room list the
            # way build_crt.main() does, else the planted delta walks cart 1's
            # rooms against cart 2's shipped record and reports ~190 KB pending.
            (build_crt.ROOM_DEFS, build_crt.GSCRIPT_FIRST_BANK, build_crt.GP,
             build_crt._CART) = build_crt._load_game(STATE['game'], STATE['cart'])
        _BC.append(build_crt)
    return _BC[0]


def totals():
    rows = STATE['rows']
    unmeasured = [r['id'] for r in rows if r.get('include') and r.get('cost_bytes') is None]
    budget, budget_mtime = current_budget()
    live, _path, _mt, fm = _freemap()
    shipped = (fm or {}).get('shipped') if live and STATE.get('budget_override') is None \
        else None
    if shipped is not None:
        pend = _pending_since_build(rows, shipped)
        by_backend = {'planted': pend['planted'], 'sprite': pend['sprite']}
        ships_nothing = pend['ships_nothing']
    else:
        # A freemap from before the build recorded what it shipped: the old
        # full-cost sum (counts shipped frames twice; the page says rebuild).
        by_backend, ships_nothing = {}, []
        for r in rows:
            if not r.get('include'):
                continue
            # An override whose row id no longer exists (a renamed row) merges
            # as a manual row with no backend: count it as 'unknown'.
            be = r.get('backend') or 'unknown'
            by_backend[be] = by_backend.get(be, 0) + (r.get('cost_bytes') or 0)
    total = sum(by_backend.values())
    return {
        'budget_mtime': budget_mtime,
        'since_build': shipped is not None,
        'by_backend': by_backend,
        'total': total,
        'budget': budget,
        'remaining': budget - total,
        'over': max(0, total - budget),
        'unmeasured': unmeasured,
        'ships_nothing': ships_nothing,
        'included': sum(1 for r in rows if r.get('include')),
        'rows': len(rows),
    }


@app.get('/curate_bg.js')
def curate_bg_js():
    r = send_from_directory(_TOOLS / 'curation', 'curate_bg.js')
    r.headers['Cache-Control'] = 'no-store, must-revalidate'
    return r


@app.get('/curate_placeholders.js')
def curate_placeholders_js():
    r = send_from_directory(_TOOLS / 'curation', 'curate_placeholders.js')
    r.headers['Cache-Control'] = 'no-store, must-revalidate'
    return r


@app.get('/api/placeholders')
def api_placeholders():
    """The "Placeholders" tab: every (room, actor, costume) the scripts
    produce, per cart, and whether the outline placeholder sprite can show
    for it (tools/curation/placeholder_audit.py).  ?refresh=1 re-mines the placements
    (after an enable changed actor_config)."""
    import placeholder_audit
    res = placeholder_audit.audit(STATE['game'],
                                  refresh=request.args.get('refresh') == '1')
    res['problems'] = list(placeholder_audit.PROBLEMS)
    res['covered'] = list(placeholder_audit.COVERED)
    sprite_rows = {r.get('costume') for r in (STATE['rows'] or [])
                   if r.get('backend') == 'sprite'}
    for r in res['rows']:
        r['sprite_row'] = (f"co{r['costume']:03d}.sprite"
                           if r['costume'] in sprite_rows else None)
    return jsonify(res)


@app.get('/curate_retouch.js')
def curate_retouch_js():
    r = send_from_directory(_TOOLS / 'curation', 'curate_retouch.js')
    r.headers['Cache-Control'] = 'no-store, must-revalidate'
    return r


@app.get('/')
def index():
    r = send_from_directory(_TOOLS / 'curation', 'curate_ui.html')
    # no-store, not merely no-cache: a stale page silently re-runs OLD client
    # logic against a NEW server and the symptoms look like server bugs (a
    # cached build kept requesting /api/frames/undefined long after the guard
    # that prevents it shipped).  This page is served from disk on localhost;
    # there is nothing to gain by caching it.
    r.headers['Cache-Control'] = 'no-store, must-revalidate'
    r.headers['Pragma'] = 'no-cache'
    return r


def _build_stamp():
    """mtime of the two files that define the app — lets the page notice it is
    running older code than the server after a live edit."""
    return str(max(os.path.getmtime(_TOOLS / f)
                   for f in ('curation/curate.py', 'curation/curate_ui.html')))


def _budget_stamp():
    """mtime of the freemap the budget comes from — i.e. "when was the cart last
    built".  The page polls this because the pool is the ONE number that moves
    without the curator touching the GUI: a `make` reclaims (or spends) space and
    the meter would otherwise sit on whatever it read at page load, which is how
    a 27 KB reclaim went unnoticed on screen."""
    _live, path, mtime, _d = _freemap()
    return str(mtime or 0)


@app.get('/api/version')
def api_version():
    return jsonify({'build': _build_stamp(), 'budget': _budget_stamp()})


def _input_stamp():
    """mtimes of the files build_catalog reads that the CURATOR edits by hand.

    The catalog was mined once at startup and only re-mined on an explicit
    click, so editing actor_config (say, to put a costume in the sprite pool)
    left the GUI reporting the old verdict — "NOT in the NPC sprite pool" long
    after it was. Cheap to stat; re-mine when any of them moves."""
    gp = STATE['gp']
    out = []
    for p in (gp.animation_overrides, gp.actor_config, gp.actor_animations):
        try:
            out.append(os.path.getmtime(p))
        except OSError:
            out.append(0)
    return tuple(out)


@app.get('/api/catalog')
def api_catalog():
    if STATE['rows'] is None or STATE.get('stamp') != _input_stamp():
        rebuild()
    return jsonify({'rows': STATE['rows'], 'totals': totals(),
                    'game': STATE['game'],
                    'room_labels': {str(k): v for k, v in room_labels().items()}})


@app.get('/api/totals')
def api_totals():
    """Just the meter — what the build-poll refreshes when the cart changes."""
    if STATE['rows'] is None:
        rebuild()
    return jsonify(totals())


@app.post('/api/reload')
def api_reload():
    rebuild()
    return jsonify({'rows': STATE['rows'], 'totals': totals(),
                    'room_labels': {str(k): v for k, v in room_labels().items()}})


# ------------------------------------------------------------- overrides --
def _load_overrides():
    p = STATE['gp'].animation_overrides
    if not p.exists():
        return {}
    return json.loads(p.read_text())


def _fmt_entry(value, ind=2):
    """One override entry in the file's hand-maintained style: 2-space indent,
    scalar arrays (objs, frames_keep) kept on a single line."""
    def inline(v):
        return json.dumps(v, ensure_ascii=False)

    pad = ' ' * ind
    if isinstance(value, dict):
        if not value:
            return '{}'
        items = [f'{pad}  {inline(k)}: {_fmt_entry(x, ind + 2)}'
                 for k, x in value.items()]
        return '{\n' + ',\n'.join(items) + f'\n{pad}}}'
    if isinstance(value, list):
        if all(not isinstance(x, (dict, list)) for x in value):
            return inline(value)
        items = [f'{pad}  {_fmt_entry(x, ind + 2)}' for x in value]
        return '[\n' + ',\n'.join(items) + f'\n{pad}]'
    return inline(value)


def _top_level_spans(text):
    """{key: (start, end)} character spans of each top-level "key": value pair.

    A hand-scanner rather than a JSON reformat, because the overrides file is a
    HUMAN document: `_why` prose, deliberate blank-line grouping of related
    rows.  Re-serialising it would churn every line on every save and destroy
    the reviewability of the decision log in git.  Splicing one entry keeps a
    save's diff to the entry that actually changed."""
    spans, i, depth, n = {}, 0, 0, len(text)
    key = None
    while i < n:
        ch = text[i]
        if ch == '"':
            j, buf = i + 1, []
            while j < n:
                if text[j] == '\\':
                    buf.append(text[j:j + 2]); j += 2; continue
                if text[j] == '"':
                    break
                buf.append(text[j]); j += 1
            token = ''.join(buf)
            if depth == 1 and key is None:
                key, key_start = token, i
            i = j + 1
            continue
        if ch in '{[':
            depth += 1; i += 1; continue
        if ch in '}]':
            depth -= 1; i += 1; continue
        if depth == 1 and ch == ':' and key is not None:
            # scan the value to its end (balanced, string-aware)
            j, d = i + 1, 0
            while j < n:
                c = text[j]
                if c == '"':
                    j += 1
                    while j < n and text[j] != '"':
                        j += 2 if text[j] == '\\' else 1
                elif c in '{[':
                    d += 1
                elif c in '}]':
                    if d == 0:
                        break
                    d -= 1
                elif c == ',' and d == 0:
                    break
                j += 1
            spans[key] = (key_start, j)
            key = None
            i = j
            continue
        i += 1
    return spans


def _save_overrides(ov, changed_key=None, deleted=False):
    p = STATE['gp'].animation_overrides
    if not p.exists() or changed_key is None:
        parts = [f'  {json.dumps(k)}: {_fmt_entry(v, 2)}' for k, v in ov.items()]
        p.write_text('{\n' + ',\n\n'.join(parts) + '\n}\n')
        return

    text = p.read_text()
    spans = _top_level_spans(text)
    span = spans.get(changed_key)

    if deleted:
        if span is None:
            return
        s, e = span
        s = text.rfind('\n', 0, s) + 1              # start of the key's line

        # Which comma separates this entry from its neighbours?  A middle entry
        # owns the comma AFTER it; the LAST entry is separated by the comma
        # BEFORE it, and leaving that behind produces a trailing comma —
        # invalid JSON, and the emitter then can't read the file at all.
        j = e
        while j < len(text) and text[j] in ' \t\r\n':
            j += 1
        if j < len(text) and text[j] == ',':
            e = j + 1
            while e < len(text) and text[e] in ' \t':
                e += 1
            while e < len(text) and text[e] == '\n':
                e += 1                               # eat the blank-line gap
        else:                                        # last entry: take the comma before
            k = s - 1
            while k >= 0 and text[k] in ' \t\r\n':
                k -= 1
            if k >= 0 and text[k] == ',':
                s = k
        p.write_text(text[:s] + text[e:])
        return

    body = f'  {json.dumps(changed_key)}: {_fmt_entry(ov[changed_key], 2)}'
    if span is None:                                   # new entry -> append
        close = text.rstrip().rfind('}')
        head = text[:close].rstrip()
        sep = ',\n\n' if head.rstrip().endswith(('}', ']', '"')) else '\n'
        p.write_text(head + sep + body + '\n}\n')
    else:
        s, e = span
        s = text.rfind('\n', 0, s) + 1
        p.write_text(text[:s] + body + text[e:])


@app.post('/api/override')
def api_override():
    """Merge a patch into animation_overrides.json and re-cost everything.

    `patch: null` DELETES the row's override (back to the mined default).
    `drop: [keys]` removes individual fields.  A null VALUE inside `patch` is
    stored as a literal null — it is meaningful here: `cost_bytes: null` on an
    included planted row is the documented "unmeasured, fail loudly" marker,
    so it must not be confused with
    "remove this field"."""
    body = request.get_json(force=True)
    rid, patch = body['id'], body.get('patch')
    drop = body.get('drop') or []
    ov = _load_overrides()

    # The sprite inks belong to the COSTUME, not to one of its room rows: the
    # build and _row_spr read the costume's own coNNN.sprite row first, so an
    # ink saved on a room row (r11.LS_205.0 for CO_001) would be outranked
    # silently.  Route spr/spr_lo there when that row exists.
    _row = next((r for r in (STATE['rows'] or []) if r['id'] == rid), None)
    _co = _row.get('costume') if _row and _row.get('backend') == 'sprite' else None
    # The EGO's inks live in ego.spr (the recipe's game.json overlay) (game.c's $D028/$D029 and every
    # ego frame the build bakes), not in the catalog: write them there.
    if patch is not None and _co is not None and int(_co) == _ego_costume() \
            and any(k in patch or k in drop for k in ('spr', 'spr_lo')):
        cur = _ego_spr()
        up, lo = cur if isinstance(cur, tuple) else (cur, cur)
        if 'spr' in patch or 'spr' in drop:
            v = patch.pop('spr', 'auto')
            up = (rc.pick_actor_sprite_color(str(anim_frames.find_costume(
                      int(_co), STATE['game'])), rc.SHARED_MC0, rc.SHARED_MC1) if v == 'auto' else int(v))
            drop = [k for k in drop if k != 'spr']
            if not isinstance(cur, tuple) and 'spr_lo' not in patch \
                    and 'spr_lo' not in drop:
                lo = up                       # it was one ink: it stays one ink
        if 'spr_lo' in patch or 'spr_lo' in drop:
            v = patch.pop('spr_lo', 'same')
            lo = up if v == 'same' else int(v)
            drop = [k for k in drop if k != 'spr_lo']
        _write_ego_spr(rc.norm_spr((up, lo)))
        # ...and the ego's catalog row stops carrying an ink of its own, so
        # the two can never disagree (the build would warn and use game.json).
        _eid = f'co{int(_co):03d}.sprite'
        if isinstance(ov.get(_eid), dict) and any(k in ov[_eid] for k in ('spr', 'spr_lo')):
            for k in ('spr', 'spr_lo'):
                ov[_eid].pop(k, None)
            _save_overrides(ov, changed_key=_eid)
    # A limb compositor costume's ink lives in limb_compositor.json, and it has
    # ONE ink (the compositor draws up to three sprites, all inked alike).
    if patch is not None and _co is not None and _compositor_spec(_co) is not None \
            and any(k in patch or k in drop for k in ('spr', 'spr_lo')):
        if patch.get('spr_lo') not in (None, 'same'):
            return jsonify({'error': 'a limb compositor costume has one ink: '
                                     'the lower-sprite colour does not apply'}), 400
        patch.pop('spr_lo', None)
        drop = [k for k in drop if k != 'spr_lo']
        if 'spr' in patch or 'spr' in drop:
            v = patch.pop('spr', 'auto')
            drop = [k for k in drop if k != 'spr']
            _write_compositor(_co, ink=None if v in ('auto', None) else int(v))
            _STRIP_CACHE.clear()
        if not patch and not drop:          # nothing left for the catalog row
            row = next((r for r in STATE['rows'] if r['id'] == rid), None)
            return jsonify({'row': row, 'totals': totals()})
    _co_id = f'co{int(_co):03d}.sprite' if _co is not None else None
    if (patch is not None and _co_id and _co_id != rid
            and any(r['id'] == _co_id for r in (STATE['rows'] or []))):
        ink_keys = ('spr', 'spr_lo')
        ink = {k: patch.pop(k) for k in ink_keys if k in patch}
        ink_drop = [k for k in drop if k in ink_keys]
        drop = [k for k in drop if k not in ink_keys]
        if ink or ink_drop:
            co_cur = ov.get(_co_id, {})
            if not isinstance(co_cur, dict):
                co_cur = {}
            co_cur.update(ink)
            if co_cur.get('spr') == 'auto':
                co_cur.pop('spr', None)
            if co_cur.get('spr_lo') == 'same':
                co_cur.pop('spr_lo', None)
            for k in ink_drop:
                co_cur.pop(k, None)
            _cr = next(r for r in STATE['rows'] if r['id'] == _co_id)
            if _cr.get('src_hash') and 'expect_src_hash' not in co_cur:
                co_cur['expect_src_hash'] = _cr['src_hash']
            ov[_co_id] = co_cur
            _save_overrides(ov, changed_key=_co_id)

    deleted = patch is None
    if deleted:
        ov.pop(rid, None)
    else:
        cur = ov.get(rid, {})
        if not isinstance(cur, dict):
            cur = {}
        cur.update(patch)
        if cur.get('facing') == 'auto':
            cur.pop('facing', None)      # 'auto' = no override, not a value
        if cur.get('spr') == 'auto':
            cur.pop('spr', None)         # same convention for the sprite ink
        if cur.get('spr_lo') == 'same':
            cur.pop('spr_lo', None)      # one ink for both halves
        for k in drop:
            cur.pop(k, None)
        # Pin the mined source the decision was made against, so a later
        # re-mine that changes the row flags STALE instead of silently
        # diverging.
        row = next((r for r in (STATE['rows'] or []) if r['id'] == rid), None)
        if row and row.get('src_hash') and 'expect_src_hash' not in cur:
            cur['expect_src_hash'] = row['src_hash']
        ov[rid] = cur

    _save_overrides(ov, changed_key=rid, deleted=deleted)
    rebuild()
    row = next((r for r in STATE['rows'] if r['id'] == rid), None)
    return jsonify({'row': row, 'totals': totals()})


# ---------------------------------------------------------------- sprite --
@app.get('/api/frames/<costume>')
def api_frames(costume):
    # Deliberately NOT <int:costume>: a non-numeric value used to fall through
    # to the router's generic 404 ("The requested URL was not found on the
    # server"), which tells the curator nothing about what actually went wrong.
    try:
        costume = int(costume)
    except (TypeError, ValueError):
        return jsonify({
            'error': f'no costume selected (got {costume!r})',
            'hint': 'This row has no costume attached yet. Pick one with the '
                    'costume selector, or reload the page if you do not see it '
                    '— an older cached build of this page asked for frames '
                    'before a costume was chosen.'}), 400

    mirror, why, facing = _mirror_for(costume, request)
    try:
        enum = anim_frames.enumerate_costume(costume, game=STATE['game'],
                                             mirror=mirror,
                                             spr=_spr_for(costume, request))
    except Exception as exc:
        return jsonify({'error': str(exc)}), 404
    enum['mirror_why'] = why
    enum['facing'] = facing or 'auto'
    # A planted row opens with the poses its shipped entry bakes, so a
    # re-curation starts from what is on the cart (the picks are not kept
    # anywhere else).
    if request.args.get('planted'):
        try:
            _r, _a = (int(v) for v in request.args['planted'].split(':'))
            _e = _aa_entry(_r, _a, costume)
            enum['planted_poses'] = list(((_e or {}).get('idle') or {}).get('poses') or [])
        except ValueError:
            pass
    try:
        import costume_placements as _cp
        enum['scripted_facing'] = _cp.scripted_facing(costume, STATE['game'])
    except Exception:
        enum['scripted_facing'] = None
    enum['pool_hashes'] = sorted(anim_frames.pool_hashes(enum))
    # M6: what ships and how it plays.  `completed`: anims the pool bake draws
    # over their stand pose (anim_frames.baked_fid) — the grid tags them and
    # its previews already composite them.  `play_once`: the costume's own
    # loop flag (CX info bit 7).  `chores`: the chores the scripts make this
    # costume's wearers play (costume_placements.chores_for).
    c = _costume(costume)
    enum['completed'] = {str(a): s for a, s in anim_frames.completed_anims(enum).items()}
    enum['play_once'] = {str(a['anim']): bool(rc.anim_play_once(c, a['anim']))
                         for a in enum['anims']}
    enum['chores'] = _costume_chores(costume)
    try:
        import costume_placements as _cpf
        enum['facings_used'] = {str(k): v for k, v in
                                _cpf.scripted_facings(costume, STATE['game']).items()}
    except Exception:
        enum['facings_used'] = {}
    # What the BUILD will do with these frames, so the grid can show it:
    # which chores are SPRITE-class (others are dropped by build_crt), and
    # whether this costume gets a pool blob at all.
    class_ok = anim_frames.render_class_filter(STATE['game'])
    enum['sprite_class'] = {str(a['anim']): bool(class_ok(costume, a['anim']))
                            for a in enum['anims']}
    enum['pooled'] = costume in _pooled_costumes()
    # The C64 palette + which inks are SHARED, so the colour picker can show the
    # real thing and grey out the two registers it cannot have (mc0/mc1 are
    # global — every sprite on screen uses them; only this third ink is per
    # costume).  Picking a shared colour would collapse two of quantize_codes'
    # three keys onto one and silently mis-map the frame.
    enum['palette'] = ['#%02x%02x%02x' % tuple(c) for c in rc.C64_PALETTE]
    _cs = _compositor_spec(costume)
    if _cs is not None:
        # Which EGA colours the figure uses (stand/idle poses, as the ink error
        # counts them) and what each lands on, so the pin editor can list them.
        _h = rc._half_counts(enum['path'])
        _used = (_h[0] + _h[1]).most_common()
        _ink = rc.spr_halves(enum['spr'])[0]
        enum['compositor'] = {
            'ink': _cs.get('ink'),
            'ega_map': {str(k): v for k, v in (_cs.get('ega_map') or {}).items()},
            'ega_palette': ['#%02x%02x%02x' % tuple(c) for c in rc.EGA_PALETTE],
            'used': [{'ega': e, 'px': n,
                      'nearest': rc._nearest_c64(e, [enum['mc0'], enum['mc1'], _ink])}
                     for e, n in _used],
            'file': _compositor_path().name}
    enum['spr_override'] = _row_spr(costume)
    enum['retouched'] = sorted(rc._retouches().get(int(costume), {}))
    enum['retouched_fids'] = _retouched_fids(costume, enum)
    enum['retouch_off'] = _retouch_refusal(costume, request)
    # the ego bake's own talk frames (not grid frames; _ego_talk_frames)
    enum['ego_talk'] = ([] if request.args.get('planted')
                        else _ego_talk_frames(costume))
    # What the auto pick WOULD choose, so the picker can label it and the curator
    # can tell "I chose this" from "the tool chose this".  Deterministic per
    # (costume, shared inks) and costs a full re-render, so memoise it.
    _k = (costume, enum['mc0'], enum['mc1'])
    if _k not in STATE['spr_auto']:
        try:
            STATE['spr_auto'][_k] = rc.pick_actor_sprite_color(
                enum['path'], enum['mc0'], enum['mc1'])
        except Exception:
            STATE['spr_auto'][_k] = None
    enum['spr_auto'] = STATE['spr_auto'][_k]
    # The per-half fourth ink (docs/plans/plan_sprite_budget_fourth_colour.md s.1):
    # the saved lower ink, the auto pair, and the colour error of each choice
    # so the curator can see what a second ink buys before living with its seams.
    # The build bakes the pair when game.json sprite_ink_pairs is on
    # (build_crt._load_sprite_colors; engine game/sprite_rom.s ink_lower).
    _saved = _row_spr(costume)
    enum['spr_lo_override'] = _saved[1] if isinstance(_saved, tuple) else None
    try:
        _pk = ('pair',) + _k
        if _pk not in STATE['spr_auto']:
            STATE['spr_auto'][_pk] = rc.pick_actor_sprite_pair(
                enum['path'], enum['mc0'], enum['mc1'])
        _pair = STATE['spr_auto'][_pk]
        enum['spr_pair_auto'] = list(_pair) if isinstance(_pair, tuple) else [_pair, _pair]
        _err = lambda v: rc.sprite_ink_error(enum['path'], enum['mc0'], enum['mc1'], v)  # noqa: E731
        enum['ink_error'] = {
            'current': _err(enum['spr']),
            'auto': _err(enum['spr_auto']) if enum['spr_auto'] is not None else None,
            'pair_auto': _err(_pair)}
    except Exception:
        enum['spr_pair_auto'] = None
        enum['ink_error'] = None
    enum['v1_blob_bytes'] = anim_frames.V1_BLOB_SIZE
    enum['blob_ceiling'] = anim_frames.BANK_HALF
    # Slice B/C: the overlay anim(s) that complete each headless body pose, so
    # the grid can default its per-anim layer control.  Conservative — most
    # anims get None (see layer_suggest); never auto-applied, the curator opts in.
    try:
        import layer_suggest
        sugs = layer_suggest.suggest_all(costume, game=STATE['game'])
        enum['suggested_layers'] = {
            str(s['anim']): (s['layers'][1:] if s.get('layers') else None)
            for s in sugs}
        # Ambiguous picks the walk refuses to make are still the curator's to
        # make: offer every candidate overlay in the layer menu.
        # Not on a stand-completed anim: baked_fid completes single-anim ids
        # only, so layering one would silently drop its stand.
        done = enum.get('completed') or {}
        enum['layer_choices'] = {str(s['anim']): s['choices']
                                 for s in sugs
                                 if s.get('choices') and str(s['anim']) not in done}
    except Exception:
        enum['suggested_layers'] = {}
        enum['layer_choices'] = {}
    return jsonify(enum)


def _costume_chores(costume, room=None, actor=None):
    """{chore: [label]} — the chores the scripts post to this costume's wearers
    (every placement of the costume, or one (room, actor)), with the talk
    start/stop pair of each speaking wearer marked."""
    import costume_placements as cp
    if room is not None and actor is not None:
        who = [(int(room), int(actor))]
    else:
        who = sorted({(p['room'], p['actor'])
                      for p in cp.for_costume(int(costume), STATE['game'])
                      if p.get('actor') is not None})
    out = {}
    for r, a in who:
        try:
            cf = cp.chores_for(r, a, STATE['game'])
        except Exception:
            continue
        for row in cf['chores']:
            lbl = (f"talk {row['talk']}" if row['talk'] else 'scripted') \
                + f' — room {r} actor {a}'
            out.setdefault(str(row['chore']), []).append(
                {'label': lbl, 'talk': row['talk'], 'room': r, 'actor': a,
                 'why': row['why'][:4]})
    return out


def _pooled_costumes():
    """Costumes the build actually emits a pool blob for — the same set
    build_crt.render_npc_costume_pool iterates (the `costumes` LIST, not the
    scalar `costume`). Curating anything outside it bakes nothing."""
    try:
        cfg = json.load(open(STATE['gp'].actor_config))
    except Exception:
        return set()
    out = set()
    for rm in (cfg.get('rooms') or {}).values():
        for a in (rm.get('actors') or {}).values():
            if a.get('role') != 'sprite':
                continue
            for co in (a.get('costumes') or []):
                out.add(int(co))
            if a.get('costume') is not None:
                out.add(int(a['costume']))
    # ...plus the ego's non-primary costumes and the chore-only props, which
    # render_npc_costume_pool adds to the same set.
    out |= {int(c) for c in (cfg.get('ego') or {}).get('pool_costumes') or []}
    out |= {int(c) for c in cfg.get('chore_only_costumes') or []}
    return out


def _row_facing(costume):
    """The saved `facing` override for this costume's sprite row, if any."""
    for r in (STATE['rows'] or []):
        if r.get('backend') == 'sprite' and r.get('costume') == int(costume):
            return r.get('facing')
    return None


def _emit_catalog():
    """Write the merged rows to animation_catalog.json — the file the BUILD reads.

    The GUI writes decisions to animation_overrides.json, but build_crt takes
    frames_keep, facing and the sprite colour from the EMITTED catalog, which
    only tools/curation/gen_animation_catalog.py ever wrote.  So every decision made here
    since the last manual emit was invisible to the cart: co033's catalog row
    still said include=false / facing=null / spr=null on 2026-08-14 while the
    override said true / '0' / 6, and the curated colour "did not show up in the
    game".  Emitting on save closes that gap for all three at once, through the
    emitter's own writer (gac.write_catalog), so the file is the same whichever
    tool wrote it: the GUI's display fields (rooms, who) stay in memory.
    """
    rows = STATE['rows'] or []
    total = sum(r.get('cost_bytes') or 0 for r in rows if r.get('include'))
    gac.write_catalog(STATE['gp'].animation_catalog, rows, total,
                      STATE['gp'].recipe_stack())


def _row_spr(costume):
    """The curator's per-sprite colour ($D027) for this costume, or None = auto.

    A multicolour sprite has three inks; two are the SHARED registers (black /
    white, POKEd once in game.c), so this third one is the only per-costume
    choice.  Read from the row so the preview, its price and the cart bake all
    quantize against the same three inks — changing it re-quantizes the frames,
    it is not a palette swap after the fact.

    With a saved `spr_lo` (the lower sprite's own ink, the per-half fourth
    colour) this is an (upper, lower) pair; upper None = the auto pick.
    """
    try:
        cid = int(costume)
    except (TypeError, ValueError):
        return None
    if cid == _ego_costume():
        return _ego_spr()
    spec = _compositor_spec(cid)
    if spec is not None:                 # the compositor's own ink (None = auto)
        return None if spec.get('ink') is None else int(spec['ink'])
    # Same rule as the build (build_crt._load_sprite_colors): a costume can sit
    # on several sprite rows (its own coNNN.sprite plus per-room chore rows),
    # and only rows that CARRY an ink count -- the costume's own row first.
    # Taking the first row with this costume read CO_001's room row (no ink)
    # and showed Guybrush on the auto pick while the cart baked his 10.
    cands = [r for r in (STATE['rows'] or [])
             if r.get('backend') == 'sprite' and r.get('costume') == cid
             and (r.get('spr') is not None or r.get('spr_lo') is not None)]
    cands.sort(key=lambda r: r.get('id') != f'co{cid:03d}.sprite')
    if not cands:
        return None
    r = cands[0]
    up = None if r.get('spr') is None else int(r['spr'])
    lo = None if r.get('spr_lo') is None else int(r['spr_lo'])
    if lo is None:
        return up
    return rc.norm_spr((up, lo)) if up is not None else (None, lo)


def _ego_costume():
    try:
        return int(STATE['gp'].manifest()['ego']['costume'])
    except Exception:
        return None


def _ego_spr():
    """The ego's inks, game.json ego.spr (default 10): an int or a pair.
    game.c sets $D028/$D029 from them and the build bakes every ego frame
    against them, so for the ego's costume they ARE the curated inks."""
    v = STATE['gp'].manifest().get('ego', {}).get('spr', 10)
    if isinstance(v, list):
        return rc.norm_spr((int(v[0]), int(v[1])))
    return int(v)


def _write_ego_spr(value):
    """Write ego.spr into the active recipe's game.json overlay (the ego's
    inks are curation, not the port profile; docs/archive/plan_vanilla_and_recipes.md
    M4): the top of the recipe stack, else data/<game>/recipes/reference.
    value: int or (upper, lower)."""
    gp = STATE['gp']
    dirs = gp.recipe_dirs()
    p = (dirs[-1] if dirs else gp.base / 'recipes' / 'reference') / 'game.json'
    ov = json.loads(p.read_text()) if p.exists() else {}
    ov.setdefault('ego', {})['spr'] = (list(value) if isinstance(value, tuple)
                                       else int(value))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(ov, indent=2, ensure_ascii=False) + '\n')
    got = gp.manifest().get('ego', {}).get('spr')
    want = list(value) if isinstance(value, tuple) else int(value)
    if got != want:
        raise ValueError(f'{p}: ego.spr reads back as {got!r}, wanted {want!r} '
                         '(a later recipe in the stack overrides it?)')



# ------------------------------------------------- limb compositor costumes --
# Costumes the runtime limb compositor draws (data/<game>/limb_compositor.json,
# docs/archive/design_runtime_limb_compositor.md): up to three hardware sprites per
# actor, one ink for the whole figure, quantized by tools/graphics/limb_compositor.py.
# Their colours are that file's per-costume `ink` and `ega_map` (EGA colours
# pinned to a role: 'mc0' / 'mc1' are the shared inks, 'ink' the costume's
# own), not the catalog's spr -- the curator reads and writes them there.
def _compositor_path():
    return STATE['gp'].limb_compositor_decl


def _compositor_decl():
    p = _compositor_path()
    try:
        return json.loads(p.read_text()) if p.exists() else None
    except Exception:
        return None


def _compositor_spec(costume):
    d = _compositor_decl()
    try:
        return (d or {}).get('costumes', {}).get(str(int(costume)))
    except (TypeError, ValueError):
        return None


def _compositor_pins(costume):
    """{ega: role-or-colour} of a compositor costume ({} for any other)."""
    spec = _compositor_spec(costume) or {}
    return {int(k): v for k, v in (spec.get('ega_map') or {}).items()}


def _write_compositor(costume, **changes):
    """Update one costume's entry in limb_compositor.json.  A value of None
    removes the key.  The file is written as tools/graphics/limb_compositor.py and the
    curator keep it (json, indent 1), checked to round-trip first."""
    p = _compositor_path()
    text = p.read_text()
    d = json.loads(text)
    if json.dumps(d, indent=1, ensure_ascii=False) + '\n' != text:
        raise ValueError(f'{p.name} is not in its canonical layout; edit it by hand')
    spec = d['costumes'][str(int(costume))]
    for k, v in changes.items():
        if v is None:
            spec.pop(k, None)
        else:
            spec[k] = v
    p.write_text(json.dumps(d, indent=1, ensure_ascii=False) + '\n')


def _apply_pins(codes, cell, costume, mc0, mc1, spr):
    """quantize_codes + a compositor costume's ega_map: pinned EGA colours
    take their role's code instead of the nearest ink (what
    limb_compositor.measure_costume bakes)."""
    pins = _compositor_pins(costume)
    if not pins:
        return codes
    import limb_compositor as _lc
    ink = rc.spr_halves(spr)[0]
    code_of = {mc0: 1, ink: 2, mc1: 3}
    for y, row in enumerate(cell):
        for x, ega in enumerate(row):
            if ega in pins:
                c = code_of.get(_lc.pin_colour(pins[ega], mc0, mc1, ink))
                if c is not None:
                    codes[y][x] = c
    return codes


@app.post('/api/compositor_pin')
def api_compositor_pin():
    """Pin (or unpin) one EGA colour of a compositor costume to a role.
    body: {costume, ega, to: 'auto' | 'mc0' | 'mc1' | 'ink'}."""
    body = request.get_json(force=True)
    co, ega, to = int(body['costume']), int(body['ega']), body.get('to', 'auto')
    spec = _compositor_spec(co)
    if spec is None:
        return jsonify({'error': f'CO_{co:03d} is not a limb compositor costume'}), 400
    import limb_compositor as _lc
    if to != 'auto' and to not in _lc.PIN_ROLES:
        return jsonify({'error': f'unknown role {to!r}'}), 400
    pins = {str(k): v for k, v in (spec.get('ega_map') or {}).items()}
    if to == 'auto':
        pins.pop(str(ega), None)
    else:
        pins[str(ega)] = to
    _write_compositor(co, ega_map=dict(sorted(pins.items(), key=lambda kv: int(kv[0]))) or None)
    _STRIP_CACHE.clear()
    return jsonify({'ega_map': pins})

def _spr_resolve(costume, live_up=None, live_lo=None):
    """The inks to render with, from a LIVE try-out over the saved row.

    live_up: None (keep saved), 'auto' (the auto pick -- the saved override
    must NOT win), or a colour.  live_lo, the per-half fourth ink (the LOWER
    sprite's own colour, docs/plans/plan_sprite_budget_fourth_colour.md section 1):
    None (keep saved), 'same' (one ink for both halves), or a colour.
    Returns an int, None (auto) or an (upper, lower) pair whose upper may be
    None (auto); anim_frames.enumerate_costume resolves it."""
    saved = _row_spr(costume)
    s_up, s_lo = (saved if isinstance(saved, tuple) else (saved, None))
    up = s_up
    if live_up not in (None, ''):
        if live_up == 'auto':
            up = None
        else:
            try:
                up = int(live_up)
            except (TypeError, ValueError):
                pass
    lo = s_lo
    if live_lo not in (None, ''):
        if live_lo == 'same':
            lo = None
        else:
            try:
                lo = int(live_lo)
            except (TypeError, ValueError):
                pass
    if lo is None:
        return up
    return rc.norm_spr((up, lo)) if up is not None else (None, lo)


def _spr_for(costume, req=None):
    """The per-sprite colour(s) to render with: a LIVE `?spr=` / `?spr_lo=`
    from the request if the curator is trying one out, else the saved row
    override, else None (auto).  Same shape as _mirror_for so preview, strips
    and cost never disagree."""
    if req is None:
        return _row_spr(costume)
    return _spr_resolve(costume, req.args.get('spr'), req.args.get('spr_lo'))


def _mirror_for(costume, req=None):
    """(mirror, why, facing) for a costume — the ONE place the preview, the
    strips and the cost model agree with the baker on the X-flip."""
    facing = None
    if req is not None:
        facing = req.args.get('facing')
    if facing in (None, '') and req is not None and req.args.get('planted'):
        # A planted row previews the flip its shipped entry BAKES with; the
        # sprite row's facing never reaches it.
        try:
            r, a = (int(v) for v in req.args['planted'].split(':'))
            e = _aa_entry(r, a, int(costume))
        except ValueError:
            e = None
        if e is not None:
            mirror, why = _entry_mirror(e)
            return mirror, f'shipped planted bake: {why}', None
    if req is None or not (req.args.get('planted') or req.args.get('backend') == 'planted'):
        # A sprite row: every frame flips by its own anim's facing, as the
        # pool bake does (anim_frames.sprite_mirror) — no costume-wide flip.
        mirror, why = anim_frames.sprite_mirror(costume)
        return mirror, why, None
    if facing in (None, ''):
        facing = _row_facing(costume)
    mirror, why = anim_frames.resolve_mirror(costume, game=STATE['game'],
                                             override=facing)
    return mirror, why, facing


@app.post('/api/bake_plan')
def api_bake_plan():
    """Price a kept set the way the BUILD will.

    Computed here, never in the page. The cost model has now changed twice under
    the GUI in two days — v2's contiguous CX rows (within-chore dedup, no pool
    credit) and then v3's frame directory (global dedup WITH pool credit) — and
    each time a copy of the arithmetic in JavaScript silently went stale while
    looking fine. anim_frames.bake_plan is pinned to the emitter by
    test_bake_cost_matches_emitter, so there must be exactly one implementation
    and this is it."""
    b = request.get_json(force=True)
    try:
        _spr = _spr_resolve(b['costume'], b.get('spr'), b.get('spr_lo'))
        mirror = (anim_frames.resolve_mirror(
                      int(b['costume']), game=STATE['game'],
                      override=b.get('facing') or _row_facing(b['costume']))[0]
                  if b.get('backend') == 'planted'
                  else anim_frames.sprite_mirror(int(b['costume']))[0])
        enum = anim_frames.enumerate_costume(
            int(b['costume']), game=STATE['game'], mirror=mirror, spr=_spr)
    except Exception as exc:
        return jsonify({'error': str(exc)}), 404
    props = anim_frames.chore_only_costumes(STATE['game'])
    plan = anim_frames.bake_plan(enum, b.get('keep') or [],
                                 anim_frames.render_class_filter(STATE['game']),
                                 chore_only=int(b['costume']) in props)
    plan['chore_only'] = int(b['costume']) in props
    # Which picks are free (already a pool cell) vs a repeat of one already
    # counted — global, because the v3 directory points every reference at one
    # physical frame.
    by_id = anim_frames.hashes_by_id(enum)
    keep_ids = b.get('keep') or []
    ctx = anim_frames._keep_ctx(enum, keep_ids)
    pool = anim_frames.pool_hashes(enum)
    free_ids, dup_ids, seen = [], [], set()
    for fid in keep_ids:
        h = anim_frames.fid_hash(enum, fid, by_id, ctx)   # composite-aware
        if h is None:
            continue
        if h in pool:
            free_ids.append(fid)
        elif h in seen:
            dup_ids.append(fid)
        seen.add(h)
    plan['free_ids'] = free_ids
    plan['dup_ids'] = dup_ids
    return jsonify(plan)


@app.get('/api/frame.png')
def api_frame_png():
    """One rendered frame.  mode=c64 is the 12x42 cell that actually ships;
    mode=ega is the full-resolution source figure it was reduced from."""
    cid = int(request.args['costume'])
    anim = int(request.args['anim'])
    step = int(request.args.get('step', 0))
    mode = request.args.get('mode', 'c64')
    scale = int(request.args.get('scale', 3))

    path = anim_frames.find_costume(cid, STATE['game'])
    if path is None:
        return jsonify({'error': 'costume not found'}), 404
    c = _costume(cid)
    mirror = anim_frames.flip_for(c, anim, _mirror_for(cid, request)[0])
    try:
        if request.args.get('under') not in (None, ''):
            # a planted sequence's `under`: the frame the baker makes, that
            # pose's limbs with this anim's on top
            import planted_sequences as ps
            fig = rc.render_limb_state(c, [ps.parse_under(request.args['under']),
                                           (anim, step)], mirror=mirror)
        elif _egotalk(request):
            fig = _ego_talk_fig(c, anim, step)
        else:
            fig = rc.render_composite(c, _preview_layers(c, anim, request),
                                      step=step, mirror=mirror)
    except Exception:
        fig = None
    if fig is None:
        return jsonify({'error': 'nothing to draw'}), 404

    if mode == 'ega':
        img = rc.figure_to_rgb(fig, scale=max(1, scale - 1), bg=CHROMA)
    else:
        enum = anim_frames.enumerate_costume(cid, game=STATE['game'],
                                             mirror=_mirror_for(cid, request)[0],
                                             spr=_spr_for(cid, request))
        mc0, mc1, spr, scale_ = enum['mc0'], enum['mc1'], enum['spr'], enum['scale']
        if _egotalk(request) and cid == _ego_cid():
            mc0, mc1, spr = rc.SHARED_MC0, rc.SHARED_MC1, _ego_ink()
            scale_ = rc.costume_cell_scale(enum['path'])
        cell = rc.scale_figure_to_cell(fig, scale_)
        img = rc.codes_preview(_shipped_codes(cell, cid, mc0, mc1, spr),
                               mc0, mc1, spr, scale=scale, bg=CHROMA)
    return _png(_dechroma(img))


def _shipped_codes(cell, cid, mc0, mc1, spr):
    """A cell's codes as the cart gets them: quantized, the compositor's
    pins (compositor costumes), then the curator's pixel retouch."""
    codes = rc.quantize_codes(cell, mc0, mc1, spr)
    if request.args.get('raw') != '1':
        codes = rc.retouch_codes(codes, cid)
    return _apply_pins(codes, cell, cid, mc0, mc1, spr)


# ------------------------------------------------------- pixel retouch --
# A curator's hand edits to single converted frames (render_costume
# "Pixel retouch"; docs/sprite_retouch.md).  The editor works on the 12x42
# cell of 2-bit codes the cart stores; edits are kept per costume, keyed by
# the frame's hash as converted, in the top recipe's sprite_retouch.json.

def _retouch_refusal(cid, req):
    """Why this frame grid cannot be retouched, or None."""
    try:
        import tall_sprites
        if tall_sprites.enabled():
            return ('this game bakes tall sprites (tall_sprites.py packs its own '
                    'cells); pixel retouch covers the 12x42 cell only')
    except Exception:
        pass
    if _compositor_spec(cid) is not None:
        return 'the limb compositor draws this costume from limbs, not frames'
    if req.args.get('planted'):
        return 'planted figures bake as object images, not sprite frames'
    if not STATE['gp'].recipe_dirs():
        return 'vanilla build (no recipe stack): there is no recipe to keep edits in'
    return None


def _retouched_fids(cid, enum):
    """Grid ids that ship a retouched cell: the ids each edit was made
    through, plus every plain frame converting to an edited hash (identical
    cells share one edit: a W and an E stand often do)."""
    frames = _retouch_doc().get('costumes', {}).get(str(cid)) or {}
    out = {f for e in frames.values() for f in e.get('fids') or []}
    out |= {k for k, v in anim_frames.hashes_by_id(enum).items() if v in frames}
    out |= {t['fid'] for t in _ego_talk_frames(cid) if t['hash'] in frames}
    return sorted(out, key=anim_frames.fid_sort_key)


# The ego's talk frames.  build_crt bakes the ego's own frame set (stand, walk
# and 2 talk frames per facing, $AC00), and its talk frames are NOT any grid
# frame: render_costume.emit_actor_talk_pair draws the stand body with only
# the talk anim's HEAD limb at the two steps pick_talk_steps finds most
# distinct, in the ego's ink (game.json ego.spr) and cell scale.  The grid's
# "+ stand" composite lays the whole talk anim over the stand, a few pixels
# off.  So the grid gets an extra row of exactly those frames: fid
# "ego-talk:<anim>:<step>", requests carry `egotalk=1`.

def _ego_cid():
    try:
        return int(STATE['gp'].manifest()['ego']['costume'])
    except Exception:
        return None


def _ego_ink():
    """build_crt._ego_sprite_ink: game.json ego.spr, one colour or a pair."""
    v = STATE['gp'].manifest()['ego'].get('spr', 10)
    if isinstance(v, list):
        u, lo = int(v[0]), int(v[1])
        return u if u == lo else (u, lo)
    return int(v)


def _egotalk(req):
    return req is not None and req.args.get('egotalk') == '1'


def _ego_talk_fig(c, anim, step):
    """emit_actor_talk_pair's figure for talk anim `anim` (16 + oldDir)."""
    if not 16 <= anim <= 19:
        raise ValueError(f'ego talk frames are anims 16-19, not {anim}')
    od = anim % 4
    mir = od == 0 and not c.mirror                  # scumm_facing_render
    return rc.render_talk_frame(c, 4 + od, 16 + od, step, mirror=mir)


_EGO_TALK_CACHE = {}


def _ego_talk_frames(cid):
    """[{fid, anim, step, facing, hash}] of the 8 talk frames the ego bake
    ships, hashed as converted (no retouch); [] for any other costume."""
    if cid != _ego_cid():
        return []
    path = anim_frames.find_costume(cid, STATE['game'])
    if path is None:
        return []
    ink = _ego_ink()
    key = (str(path), os.path.getmtime(path), ink,
           rc._cell_anchor_drops().get(cid, 0), rc._cell_shrink().get(cid))
    hit = _EGO_TALK_CACHE.get(key)
    if hit is not None:
        return hit
    c = _costume(cid)
    scale = rc.costume_cell_scale(str(path))
    out = []
    for od in range(4):                              # W E S N, as the grid
        for st in sorted(set(rc.pick_talk_steps(c, od, scale))):
            fig = _ego_talk_fig(c, 16 + od, st)
            packed = rc._figure_to_frame(c, fig, rc.SHARED_MC0, rc.SHARED_MC1,
                                         ink, scale, retouch=False)
            if packed:
                out.append({'fid': f'ego-talk:{16 + od}:{st}', 'anim': 16 + od,
                            'step': st, 'facing': 'WESN'[od],
                            'hash': rc.frame_hash(packed)})
    _EGO_TALK_CACHE.clear()
    _EGO_TALK_CACHE[key] = out
    return out


def _retouch_frame(cid, req):
    """(enum, base codes, identity hash) of the frame a frame.png request names."""
    anim = int(req.args['anim'])
    step = int(req.args.get('step', 0))
    c = _costume(cid)
    enum = anim_frames.enumerate_costume(cid, game=STATE['game'],
                                         mirror=_mirror_for(cid, req)[0],
                                         spr=_spr_for(cid, req))
    if _egotalk(req):
        # the ego bake's talk frame: its own figure, ink and scale
        if cid != _ego_cid():
            raise ValueError(f'costume {cid} is not the ego costume')
        fig = _ego_talk_fig(c, anim, step)
        enum = dict(enum, mc0=rc.SHARED_MC0, mc1=rc.SHARED_MC1, spr=_ego_ink(),
                    scale=rc.costume_cell_scale(enum['path']))
    else:
        mirror = anim_frames.flip_for(c, anim, _mirror_for(cid, req)[0])
        fig = rc.render_composite(c, _preview_layers(c, anim, req), step=step,
                                  mirror=mirror)
    if fig is None:
        raise ValueError('this frame draws nothing')
    cell = rc.scale_figure_to_cell(fig, enum['scale'])
    base = rc.quantize_codes(cell, enum['mc0'], enum['mc1'], enum['spr'])
    return enum, base, rc.frame_hash(rc.pack_two_cells(base))


def _retouch_doc():
    p = rc.retouch_path()
    if p.exists():
        return json.loads(p.read_text())
    return {'_doc': ['Pixel edits to converted sprite frames, written by the curation GUI '
                     '(tools/curation/curate.py, "retouch").  See docs/sprite_retouch.md.',
                     'costumes.<cid>.<hash>: <hash> = the frame as converted; rows: '
                     "'.' keeps the converted pixel, 0-3 sets its 2-bit code "
                     '(0 transparent, 1 mc0, 2 sprite ink, 3 mc1).'],
            'costumes': {}}


def _write_retouch_doc(doc):
    """Into the TOP recipe (curation GUIs write to the top of the stack), with
    whatever the stack read before carried along."""
    dirs = STATE['gp'].recipe_dirs()
    if not dirs:
        raise ValueError('vanilla build: no recipe to write to')
    out = dirs[-1] / 'sprite_retouch.json'
    doc['costumes'] = {k: v for k, v in sorted(doc.get('costumes', {}).items(),
                                               key=lambda kv: int(kv[0])) if v}
    out.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + '\n')
    rc.reload_retouches()
    STATE['retouch_gen'] = STATE.get('retouch_gen', 0) + 1
    _STRIP_CACHE.clear()
    return out


def _c64_hex(i):
    return '#%02x%02x%02x' % tuple(rc.C64_PALETTE[i])


@app.get('/api/retouch')
def api_retouch_get():
    """The editor's view of one frame: the converted codes, the saved edit,
    the four colours each code shows as (code 2 per sprite half)."""
    cid = int(request.args['costume'])
    why = _retouch_refusal(cid, request)
    if why:
        return jsonify({'error': why}), 400
    enum, base, h = _retouch_frame(cid, request)
    up, lo = rc.spr_halves(enum['spr'])
    saved = _retouch_doc().get('costumes', {}).get(str(cid), {}).get(h) or {}
    return jsonify({
        'costume': cid, 'hash': h,
        'w': rc.SPR_W, 'h': rc.SPR_H, 'split': rc.SPLIT_ROW,
        'mirror_axis': int(2 * rc.CELL_ANCHOR_X),     # _mirror_px: x -> axis - x
        'base': base,
        'px': rc.rows_to_px(saved.get('rows') or []),
        'fids': saved.get('fids') or [],
        # other plain frames that convert to this very cell: the edit is theirs too
        'shares': sorted((k for k, v in anim_frames.hashes_by_id(enum).items() if v == h),
                         key=anim_frames.fid_sort_key),
        'colors': {'mc0': _c64_hex(enum['mc0']), 'mc1': _c64_hex(enum['mc1']),
                   'spr_up': _c64_hex(up), 'spr_lo': _c64_hex(lo)},
        'inks': {'mc0': enum['mc0'], 'mc1': enum['mc1'], 'spr_up': up, 'spr_lo': lo},
        'file': str(rc.retouch_path().relative_to(STATE['gp'].root)),
    })


@app.post('/api/retouch')
def api_retouch_set():
    """Save (or, with no pixels, drop) the edit of one frame, keyed by the
    hash /api/retouch returned.  The frame is re-rendered here, so an edit
    can never be filed under a hash the current conversion does not give it."""
    b = request.get_json(force=True)
    cid = int(b['costume'])
    req = _ReqArgs(b.get('args') or {})
    why = _retouch_refusal(cid, req)
    if why:
        return jsonify({'error': why}), 400
    enum, base, h = _retouch_frame(cid, req)
    if b.get('hash') and b['hash'] != h:
        return jsonify({'error': f'the frame changed under the editor (hash {h}, '
                                 f'editor had {b["hash"]}): reopen it'}), 409
    # Keep only pixels that differ from the conversion: an edit painted back to
    # what the converter made is no edit.
    px = [(int(x), int(y), int(v) & 3) for x, y, v in (b.get('px') or [])
          if 0 <= int(y) < rc.SPR_H and 0 <= int(x) < rc.SPR_W
          and base[int(y)][int(x)] != (int(v) & 3)]
    doc = _retouch_doc()
    frames = doc.setdefault('costumes', {}).setdefault(str(cid), {})
    if px:
        old = frames.get(h) or {}
        # The ids this edit was made through (the grid's own, composite
        # "a+b:step" when layered): what re-attaches it after a detach.
        fid = b.get('fid') or f"{req.args['anim']}:{req.args.get('step', 0)}"
        fids = sorted(set(old.get('fids') or []) | {fid}, key=anim_frames.fid_sort_key)
        frames[h] = {'fids': fids,
                     'inks': [enum['mc0'], enum['mc1'], enum['spr']],
                     'rows': rc.px_to_rows(px)}
    else:
        frames.pop(h, None)
    out = _write_retouch_doc(doc)
    return jsonify({'ok': True, 'hash': h, 'pixels': len(px),
                    'file': str(out.relative_to(STATE['gp'].root)),
                    'retouched_fids': _retouched_fids(cid, enum)})


def _mirror_px(px):
    """Mirror edit pixels to the opposite facing: SCUMM draws W as E's cels
    flipped about the costume origin, and the cell pins the origin on column
    CELL_ANCHOR_X, so x -> 2*CELL_ANCHOR_X - x (measured exact on CO_001's
    stand and walk; a plain 11 - x flip is a column off).  Pixels whose mirror
    falls outside the cell (the leftmost column) are dropped."""
    axis = int(2 * rc.CELL_ANCHOR_X)
    kept, dropped = [], 0
    for x, y, v in px:
        mx = axis - x
        if 0 <= mx < rc.SPR_W:
            kept.append((mx, y, v))
        else:
            dropped += 1
    return kept, dropped


@app.post('/api/retouch_mirror')
def api_retouch_mirror():
    """Copy one anim's pixel edits onto its opposite facing (W <-> E), step by
    step, mirrored (_mirror_px) and laid over the destination's own
    conversion.  A copy, not a link: the destination's edits are replaced,
    and a source step without edits clears the destination step."""
    b = request.get_json(force=True)
    cid, src, dst = int(b['costume']), int(b['src']), int(b['dst'])
    base_args = {k: v for k, v in (b.get('args') or {}).items()
                 if k in ('facing', 'spr', 'spr_lo')}
    why = _retouch_refusal(cid, _ReqArgs(base_args))
    if why:
        return jsonify({'error': why}), 400
    c = _costume(cid)
    n = min(rc.anim_cycle_len(c, src), rc.anim_cycle_len(c, dst))
    doc = _retouch_doc()
    frames = doc.setdefault('costumes', {}).setdefault(str(cid), {})
    steps, enum = [], None
    for k in range(n):
        try:
            _e, _sb, hs = _retouch_frame(cid, _ReqArgs(dict(base_args, anim=src, step=k)))
            enum, bd, hd = _retouch_frame(cid, _ReqArgs(dict(base_args, anim=dst, step=k)))
        except ValueError:
            continue                                   # a step that draws nothing
        if hs == hd:
            steps.append({'step': k, 'skipped': 'both facings convert to the same cell'})
            continue
        src_px = rc.rows_to_px((frames.get(hs) or {}).get('rows') or [])
        mpx, dropped = _mirror_px(src_px)
        mpx = [(x, y, v) for x, y, v in mpx if bd[y][x] != v]
        # how far the two conversions are from mirror images, for the report
        sm = [[0] * rc.SPR_W for _ in range(rc.SPR_H)]
        for x, y, v in _mirror_px([(x, y, _sb[y][x]) for y in range(rc.SPR_H)
                                   for x in range(rc.SPR_W)])[0]:
            sm[y][x] = v
        base_diff = sum(sm[y][x] != bd[y][x] for y in range(rc.SPR_H) for x in range(rc.SPR_W))
        if mpx:
            old = frames.get(hd) or {}
            frames[hd] = {'fids': sorted(set(old.get('fids') or []) | {f'{dst}:{k}'},
                                         key=anim_frames.fid_sort_key),
                          'inks': [enum['mc0'], enum['mc1'], enum['spr']],
                          'mirrored_from': f'{src}:{k}',
                          'rows': rc.px_to_rows(mpx)}
        else:
            frames.pop(hd, None)
        steps.append({'step': k, 'pixels': len(mpx), 'dropped': dropped,
                      'base_diff': base_diff})
    out = _write_retouch_doc(doc)
    return jsonify({'ok': True, 'steps': steps,
                    'file': str(out.relative_to(STATE['gp'].root)),
                    'retouched_fids': _retouched_fids(cid, enum) if enum else []})


@app.get('/api/retouch_list')
def api_retouch_list():
    """Every edit of a costume and whether it still applies: an edit is
    DETACHED when no frame converts to its hash any more (the inks, the cell
    scale or the anchor changed).  Detached edits ship nothing."""
    cid = int(request.args['costume'])
    enum = anim_frames.enumerate_costume(cid, game=STATE['game'],
                                         mirror=_mirror_for(cid, request)[0],
                                         spr=_spr_for(cid, request))
    ctx = anim_frames._enum_render_ctx(enum)
    talk = {t['hash'] for t in _ego_talk_frames(cid)}
    out = []
    for h, e in (_retouch_doc().get('costumes', {}).get(str(cid)) or {}).items():
        fids = e.get('fids') or []
        # Attached = a frame it was made through still converts to its hash,
        # hashed as the bake hashes it (stand completion included).
        now = {f: anim_frames.fid_hash(enum, f, ctx=ctx) for f in fids
               if not f.startswith('ego-talk:')}
        out.append({'hash': h, 'fids': fids,
                    'pixels': len(rc.rows_to_px(e.get('rows') or [])),
                    'attached': (h in now.values() or h in talk
                                 or h in (enum.get('distinct') or {}))})
    return jsonify({'costume': cid, 'edits': out})


@app.post('/api/retouch_reattach')
def api_retouch_reattach():
    """Move a detached edit onto what frame `anim:step` converts to now: its
    pixels are laid over the new conversion unchanged (codes are ink roles)."""
    b = request.get_json(force=True)
    cid = int(b['costume'])
    req = _ReqArgs(b.get('args') or {})
    doc = _retouch_doc()
    frames = doc.get('costumes', {}).get(str(cid)) or {}
    old = frames.get(b['hash'])
    if old is None:
        return jsonify({'error': f'no edit {b["hash"]} for costume {cid}'}), 404
    enum, base, h = _retouch_frame(cid, req)
    if h in frames and h != b['hash']:
        return jsonify({'error': f'frame {h} already has its own edit'}), 409
    frames.pop(b['hash'])
    frames[h] = dict(old, inks=[enum['mc0'], enum['mc1'], enum['spr']])
    _write_retouch_doc(doc)
    return jsonify({'ok': True, 'hash': h})


class _ReqArgs:
    """A request-like holder for args POSTed as JSON, so the helpers that read
    `req.args` (_preview_layers, _mirror_for, _spr_for) serve both."""
    def __init__(self, args):
        self.args = {k: str(v) for k, v in args.items() if v is not None}


# ------------------------------------------------------------- animation --
_STRIP_CACHE = {}


def _overlays(req):
    """Parse the `layers` query param (comma-separated overlay anims) into a
    list; [] when absent.  A curated frame's composite is base anim + overlays,
    rendered by render_costume.render_composite (SCUMM limb persistence)."""
    v = req.args.get('layers')
    if not v:
        return []
    out = []
    for x in v.split(','):
        x = x.strip()
        if x != '':
            try:
                out.append(int(x))
            except ValueError:
                pass
    return out


_COSTUMES = {}


def _costume(cid):
    """The loaded costume `cid` (one object per file version, so
    anim_frames.stand_completion's per-costume cache keeps hitting)."""
    path = anim_frames.find_costume(int(cid), STATE['game'])
    if path is None:
        raise FileNotFoundError(f'costume {cid} not found')
    mt = os.path.getmtime(path)
    hit = _COSTUMES.get(str(path))
    if hit is None or hit[0] != mt:
        hit = (mt, rc.load_costume(str(path)))
        _COSTUMES[str(path)] = hit
    return hit[1]


def _preview_layers(c, anim, req):
    """The layer list a preview draws for `anim`: the curator's overlays when
    given; else, on a sprite row, the stand completion the pool bake applies
    (anim_frames.baked_fid — a talk head is drawn over its stand body), so the
    grid shows the frame that ships, not a floating head.  A planted row
    previews the anim as picked (its sequences composite over the rest pose
    at bake time, plan_planted_chore_sequences §5)."""
    overlays = _overlays(req)
    if overlays:
        return [anim, *overlays]
    if not req.args.get('planted') and req.args.get('complete', '1') != '0':
        stand = anim_frames.stand_completion(c, anim)
        if stand is not None:
            return [stand, anim]
    return [anim]


def _build_strip(cid, anim, mode, scale, steps, mirror=None, layers=None):
    """Render an anim's steps into ONE strip of uniform, ALIGNED cells.

    `layers` is the full layer list drawn at each step (base first, overlays on
    top — _preview_layers: the curator's layer, or the stand completion of a
    sprite talk head) — render_composite; None == [anim].

    Playback is the point: a lunge and a parry are near-identical frame by
    frame but obvious in motion.  Two things make that work —

    * **Alignment.** render_anim crops each figure to its own content bbox, so
      cycling the raw frames makes the figure jitter around its own outline.
      Every cell here is the union extent of the anim, with each frame placed
      by its ORIGIN (fig.ox/oy — the costume's feet anchor, the same point the
      runtime pins the sprite to), so the figure stays planted and only the
      limbs move.
    * **One image.** A 36-step anim would otherwise be 36 requests racing the
      frame timer; a strip is always internally consistent.

    C64 cells are already uniform (12x42 at a fixed anchor), so they only need
    the aspect correction, applied once to the finished strip.
    """
    from PIL import Image
    key = (cid, anim, mode, scale, tuple(steps), mirror, tuple(layers or ()),
           repr(_spr_for(cid, request)),      # the inks re-quantize the cells
           repr(sorted(_compositor_pins(cid).items())),
           STATE.get('retouch_gen', 0))        # a pixel retouch saved since
    if key in _STRIP_CACHE:
        return _STRIP_CACHE[key]

    path = anim_frames.find_costume(cid, STATE['game'])
    if path is None:
        raise FileNotFoundError(f'costume {cid} not found')
    c = rc.load_costume(str(path))
    enum = anim_frames.enumerate_costume(cid, game=STATE['game'], mirror=mirror,
                                        spr=_spr_for(cid, request))
    mc0, mc1, spr = enum['mc0'], enum['mc1'], enum['spr']

    layers = list(layers) if layers else [anim]
    figs = []
    for k in steps:
        try:
            figs.append(rc.render_composite(c, layers, step=k,
                                            mirror=anim_frames.flip_for(c, anim, mirror)))
        except Exception:
            figs.append(None)
    drawn = [f for f in figs if f is not None]
    if not drawn:
        raise ValueError(f'anim {anim} draws nothing')

    if mode == 'c64':
        cw, ch = rc.SPR_W * 2 * scale, rc.SPR_H * scale
        cells = []
        for fig in figs:
            if fig is None:
                cells.append(None)
                continue
            grid = rc.scale_figure_to_cell(fig, enum['scale'])
            cells.append(rc.codes_preview(_shipped_codes(grid, cid, mc0, mc1, spr),
                                          mc0, mc1, spr, scale=scale, bg=CHROMA))
    else:
        # union extent measured FROM THE ORIGIN, so every cell shares one anchor
        minx = min(-f.ox for f in drawn)
        maxx = max(f.w - f.ox for f in drawn)
        miny = min(-f.oy for f in drawn)
        maxy = max(f.h - f.oy for f in drawn)
        cw, ch = (maxx - minx) * scale, (maxy - miny) * scale
        cells = []
        for fig in figs:
            if fig is None:
                cells.append(None)
                continue
            sub = rc.figure_to_rgb(fig, scale=scale, bg=CHROMA)
            cell = Image.new('RGB', (cw, ch), CHROMA)
            cell.paste(sub, ((-fig.ox - minx) * scale, (-fig.oy - miny) * scale))
            cells.append(cell)

    strip = Image.new('RGB', (cw * len(cells), ch), CHROMA)
    for i, cell in enumerate(cells):
        if cell is not None:
            strip.paste(cell, (i * cw, 0))
    strip = _par(_dechroma(strip))         # keep alpha: the player supplies the backdrop
    # PAR stretches the whole strip; cells stay uniform, only the height moves.
    out = (strip, cw, strip.height)
    if len(_STRIP_CACHE) > 64:
        _STRIP_CACHE.clear()
    _STRIP_CACHE[key] = out
    return out


def _strip_steps(cid, anim, want):
    if want:
        return [int(s) for s in want.split(',') if s.strip() != '']
    enum = anim_frames.enumerate_costume(cid, game=STATE['game'],
                                        spr=_row_spr(cid))
    a = next((x for x in enum['anims'] if x['anim'] == anim), None)
    return [f['step'] for f in a['frames']] if a else [0]


@app.get('/api/anim_strip.json')
def api_anim_strip_json():
    cid = int(request.args['costume'])
    anim = int(request.args['anim'])
    mode = request.args.get('mode', 'c64')
    scale = int(request.args.get('scale', 3))
    want = request.args.get('steps')
    steps = _strip_steps(cid, anim, want)
    if not steps:
        return jsonify({'error': 'no frames selected for this anim',
                        'hint': 'Pick at least one frame of this anim to see '
                                'how it will move on the C64.'}), 400
    overlays = _overlays(request)
    try:
        _, cw, ch = _build_strip(cid, anim, mode, scale, steps,
                                 _mirror_for(cid, request)[0],
                                 _preview_layers(_costume(cid), anim, request))
    except Exception as exc:
        return jsonify({'error': str(exc)}), 400
    fq = request.args.get('facing')
    q = f'costume={cid}&anim={anim}&mode={mode}&scale={scale}' \
        f'&steps={",".join(str(s) for s in steps)}' \
        + (f'&layers={",".join(str(o) for o in overlays)}' if overlays else '') \
        + (f'&facing={fq}' if fq else '') \
        + (f"&planted={request.args['planted']}" if request.args.get('planted') else '') \
        + ''.join(f'&{k}={request.args[k]}' for k in ('spr', 'spr_lo')
                  if request.args.get(k))          # the inks being tried
    return jsonify({'cell_w': cw, 'cell_h': ch, 'count': len(steps),
                    'steps': steps, 'url': f'/api/anim_strip.png?{q}'})


@app.get('/api/anim_strip.png')
def api_anim_strip_png():
    cid = int(request.args['costume'])
    anim = int(request.args['anim'])
    mode = request.args.get('mode', 'c64')
    scale = int(request.args.get('scale', 3))
    steps = _strip_steps(cid, anim, request.args.get('steps'))
    strip, _, _ = _build_strip(cid, anim, mode, scale, steps,
                               _mirror_for(cid, request)[0],
                               _preview_layers(_costume(cid), anim, request))
    return _png(strip, par=False)          # already applied while building


# ---------------------------------------------------------------- object --
def _runtime_id_map():
    """SCUMM id -> runtime (compact) id, the map anim_object_recon mines with."""
    if STATE.get('id_map') is None:
        from objimg_hide_mine import _load_id_map
        STATE['id_map'] = _load_id_map(str(STATE['gp'].object_defs))
    return STATE['id_map']


def _sidecar_objects(room, runtime=True):
    """{obj_id: blob} for a room's .objimg sidecar.  The sidecar is keyed by
    SCUMM id, but catalog rows carry the RUNTIME ids the miner read out of the
    converted bytecode (r58 LS_203: obj 502 ships as compact 144), so by default
    re-key exactly as anim_object_recon does; runtime=False keeps SCUMM ids."""
    for d in sorted(STATE['gp'].rooms.glob(f'room_{room:03d}_*')):
        p = Path(f'{d}/{d.name}.objimg')
        if p.exists():
            id_map = _runtime_id_map() if runtime else {}
            return {id_map.get(oid, oid): blob
                    for _, oid, blob in ocs.parse_sidecar(p.read_bytes())}
    return {}


@app.get('/api/objimg.png')
def api_objimg_png():
    room = int(request.args['room'])
    obj = int(request.args['obj'])
    scale = int(request.args.get('scale', 2))
    blob = _sidecar_objects(room).get(obj)
    if blob is None:
        return jsonify({'error': f'obj {obj} not baked in room {room}'}), 404
    img, meta = ocs.render_object(blob)
    if img is None:
        return jsonify({'error': 'empty blob (bbox-only eraser)'}), 404
    img = img.resize((img.width * scale, img.height * scale), 0)
    return _png(img)                       # object frames are 320x200-space too


def _build_obj_strip(room, objs, scale):
    """Strip of an object-animation's frames, composited into the group's UNION
    bbox so they line up.  Same-bbox groups (what the 2026-07-04 union re-bake
    produces) align trivially; groups whose frames have different bboxes would
    otherwise jump around, which reads as a broken animation rather than a
    differently-placed one."""
    from PIL import Image
    blobs = _sidecar_objects(room)
    have = [(o, blobs[o]) for o in objs if o in blobs]
    if not have:
        raise ValueError(f'none of objs {objs} are baked in room {room}')

    boxes = [(b[0], b[1], b[2], b[3]) for _, b in have]   # col0,row0,cols,rows
    c0 = min(x[0] for x in boxes)
    r0 = min(x[1] for x in boxes)
    c1 = max(x[0] + x[2] for x in boxes)
    r1 = max(x[1] + x[3] for x in boxes)
    cw, ch = (c1 - c0) * 8 * scale, (r1 - r0) * 8 * scale

    cells = []
    for oid, blob in have:
        img, meta = ocs.render_object(blob)
        cell = Image.new('RGBA', (cw, ch), (0, 0, 0, 0))
        if img is not None:
            img = img.convert('RGBA')
            if scale > 1:
                img = img.resize((img.width * scale, img.height * scale),
                                 Image.NEAREST)
            cell.paste(img, ((blob[0] - c0) * 8 * scale,
                             (blob[1] - r0) * 8 * scale))
        cells.append((oid, cell))

    strip = Image.new('RGBA', (cw * len(cells), ch), (0, 0, 0, 0))
    for i, (_, cell) in enumerate(cells):
        strip.paste(cell, (i * cw, 0))
    strip = _par(strip)
    return strip, cw, strip.height, [o for o, _ in cells]


@app.get('/api/obj_strip.json')
def api_obj_strip_json():
    room = int(request.args['room'])
    objs = [int(x) for x in request.args['objs'].split(',') if x.strip()]
    scale = int(request.args.get('scale', 3))
    try:
        _, cw, ch, got = _build_obj_strip(room, objs, scale)
    except Exception as exc:
        return jsonify({'error': str(exc)}), 400
    q = f'room={room}&objs={",".join(str(o) for o in objs)}&scale={scale}'
    return jsonify({'cell_w': cw, 'cell_h': ch, 'count': len(got),
                    'objs': got, 'missing': [o for o in objs if o not in got],
                    'url': f'/api/obj_strip.png?{q}'})


@app.get('/api/obj_strip.png')
def api_obj_strip_png():
    room = int(request.args['room'])
    objs = [int(x) for x in request.args['objs'].split(',') if x.strip()]
    scale = int(request.args.get('scale', 3))
    strip, _, _, _ = _build_obj_strip(room, objs, scale)
    return _png(strip, par=False)


@app.get('/api/objinfo')
def api_objinfo():
    room = int(request.args['room'])
    objs = _sidecar_objects(room)
    want = request.args.get('objs', '')
    ids = [int(x) for x in want.split(',') if x.strip()]
    out = []
    for o in ids:
        b = objs.get(o)
        if b is None:
            out.append({'obj': o, 'status': 'missing'})
            continue
        import struct
        n = struct.unpack_from('<H', b, 4)[0]
        out.append({'obj': o, 'status': 'empty' if n == 0 else 'baked',
                    'cells': n, 'bytes': len(b)})
    return jsonify({'room': room, 'objects': out})


def _measure_hint(stderr, req):
    """Turn the probe's failure into something the curator can act on."""
    if 'BM.ppm' in stderr:
        return (f"Room {req.get('room')} has no background bitmap in the source "
                "data at all — some rooms are logical/degenerate (room 88 "
                "'Fighting' is width 1280, height 0, 0 objects). Measure the "
                "pose in a room that has a real view instead (the swordfight "
                "rooms with backgrounds are 60, 61 and 62).")
    if 'dir not found' in stderr:
        return (f"Room {req.get('room')} has not been converted yet — there is "
                "no data/<game>/rooms/room_NNN_* directory for it.")
    if 'costume' in stderr and 'not found' in stderr:
        return (f"No {req.get('costume')}.dmp under the unpacked game data. "
                "Costume ids are the CO_NNN file numbers; the picker lists "
                "every one the game ships.")
    if 'draws nothing' in stderr:
        return (f"Anim {req.get('anim')} of {req.get('costume')} has no cels to "
                "draw. Chore groups: 0-3 init, 4-7 stand, 8-11 walk, 16-19 "
                "talk (facing = anim % 4). Try 4.")
    if 'off the room background' in stderr:
        return (f"The figure landed entirely outside the room at "
                f"({req.get('x')},{req.get('y')}). Those are SCUMM/BM pixels "
                "in the room's own 320-wide space, not screen coordinates.")
    return None


# --------------------------------------------------------------- planted --
@app.post('/api/measure_set')
def api_measure_set():
    """Measure EVERY pose of a planted animation, not just one.

    A planted anim is N separate placements — each pose is its own blob of
    changed cells, and they differ (a lunge covers more ground than a stand).
    Costing one pose and multiplying is how a budget quietly goes wrong, so
    this probes each and returns the real total alongside the per-pose split.
    """
    b = request.get_json(force=True)
    poses = b.get('poses') or [{'anim': b.get('anim', 4), 'step': 0}]
    results, total, failed = [], 0, []
    for p in poses:
        one = dict(b)
        one['anim'] = p['anim']
        one['step'] = p.get('step', 0)
        m, err = _measure_one(one)
        if m is None:
            failed.append({'anim': p['anim'], 'step': p.get('step', 0),
                           'error': err.get('error')})
            continue
        results.append(m)
        total += m['cost_bytes']
    strip = None
    if len(results) > 1:
        try:
            strip = _build_planted_strip(results, int(b.get('scale', 2)))
        except Exception as exc:
            app.logger.warning('planted strip failed: %s', exc)
    return jsonify({'poses': results, 'failed': failed, 'strip': strip,
                    'total_bytes': total, 'count': len(results)})


def _build_planted_strip(results, scale=2):
    """Strip of the measured poses AS THEY SIT IN THE ROOM, all cropped to one
    common region.

    Each pose's own `crop` preview is cut to that pose's bounding box, so
    playing them back would shift the viewport every frame and every pose would
    look like it teleported.  Cropping every pose to the UNION of their pixel
    bboxes (plus a margin) keeps the room still and lets the figure move inside
    it — the same reason the sprite strips align on the costume origin.
    """
    from PIL import Image
    boxes = [m['px_bbox'] for m in results]
    pad = 8
    x0 = max(0, min(b[0] for b in boxes) - pad)
    y0 = max(0, min(b[1] for b in boxes) - pad)
    x1 = max(b[2] for b in boxes) + pad
    y1 = max(b[3] for b in boxes) + pad

    cells = []
    for m in results:
        d = Path(m.get('preview_dir') or '')
        p = d / f"room{m['room']}_actor_quant.png"
        if not p.exists():
            continue
        im = Image.open(p).convert('RGB')
        cell = im.crop((x0, y0, min(x1, im.width), min(y1, im.height)))
        cells.append(cell)
    if not cells:
        raise FileNotFoundError('no quantized previews to build a strip from')

    cw, ch = cells[0].size
    cw, ch = cw * scale, ch * scale
    strip = Image.new('RGB', (cw * len(cells), ch))
    for i, c in enumerate(cells):
        strip.paste(c.resize((cw, ch), Image.NEAREST), (i * cw, 0))
    strip = _par(strip)

    key = hashlib.sha1(
        ('|'.join(m['tag'] for m in results) + f'|{scale}').encode()
    ).hexdigest()[:16]
    out = STATE['gp'].root / 'build' / 'curate' / 'measure' / 'strips'
    out.mkdir(parents=True, exist_ok=True)
    strip.save(out / f'{key}.png')
    return {'url': f'/api/planted_strip.png?key={key}', 'cell_w': cw,
            'cell_h': strip.height, 'count': len(cells)}


@app.get('/api/planted_strip.png')
def api_planted_strip_png():
    key = request.args['key']
    if not key.isalnum():
        return jsonify({'error': 'bad key'}), 400
    p = (STATE['gp'].root / 'build' / 'curate' / 'measure' / 'strips'
         / f'{key}.png')
    if not p.exists():
        return jsonify({'error': 'strip expired; measure again'}), 404
    return send_file(str(p), mimetype='image/png')


def _measure_mirror(b):
    """The X-flip a planted measure should bake with (Slice E): explicit
    b['mirror'] True/False wins; else resolve from b['facing'] via the same
    resolve_mirror authority the bake uses; else None (per-anim inference)."""
    if b.get('mirror') in (True, False):
        return b['mirror']
    facing = b.get('facing')
    if facing in (None, '', 'auto'):
        facing = None                        # 'auto' = derive from scripts
    try:
        cid = anim_frames.costume_number(
            anim_frames.find_costume(b['costume'], STATE['game']))
        m, _why = anim_frames.resolve_mirror(cid, game=STATE['game'],
                                             override=facing)
        return m
    except Exception:
        return None


def _measure_one(b):
    """(measurement, None) or (None, error_payload)."""
    out_dir = STATE['gp'].root / 'build' / 'curate' / 'measure'
    out_dir.mkdir(parents=True, exist_ok=True)
    step = int(b.get('step', 0))
    tag = f"r{b['room']}_{b['costume']}_a{b['anim']}s{step}"
    jpath = out_dir / f'{tag}.json'

    env = dict(os.environ)
    env['PATH'] = env.get('PATH', '') + os.pathsep + str(
        STATE['gp'].root / 'tools' / 'node_modules' / '.bin')
    env['SCUMM64_GAME'] = STATE['game']
    cmd = [sys.executable, str(_TOOLS / 'graphics/gen_actor_patches.py'),
           '--room', str(b['room']), '--costume', str(b['costume']),
           '--anim', str(b['anim']), '--step', str(step),
           '--x', str(b['x']), '--y', str(b['y']),
           '--measure-only', '--json', str(jpath),
           '--preview', str(out_dir / tag)]
    # X-flip (Slice E): an explicit mirror wins; otherwise resolve it from the
    # `facing` control through the SAME resolve_mirror authority the bake uses, so
    # the measured preview shows the orientation that will bake.  A None resolution
    # (no scripted facing) passes no flag, letting the CLI's per-anim inference
    # stand — exactly what resolve_mirror==None means.
    mir = _measure_mirror(b)
    if mir is True:
        cmd.append('--mirror')
    elif mir is False:
        cmd.append('--no-mirror')

    if jpath.exists():
        jpath.unlink()                       # never report a stale measurement
    p = subprocess.run(cmd, capture_output=True, text=True, env=env,
                       cwd=str(STATE['gp'].root), timeout=900)
    if not jpath.exists():
        # Surface the tool's OWN diagnosis; "measure failed" alone is useless.
        why = [ln for ln in p.stderr.splitlines() if ln.startswith('error:')]
        return None, {'error': why[0][7:].strip() if why else 'measure failed',
                      'hint': _measure_hint(p.stderr, b),
                      'stderr': p.stderr[-4000:],
                      'stdout': p.stdout[-2000:]}
    m = json.loads(jpath.read_text())
    m['tag'] = tag
    m['preview_url'] = f'/api/measure.png?tag={tag}&which=crop'
    return m, None


@app.post('/api/measure')
def api_measure():
    """Single-pose probe (kept for the simple case).  Writes no sidecar."""
    b = request.get_json(force=True)
    m, err = _measure_one(b)
    if m is None:
        return jsonify(err), 500
    return jsonify(m)


@app.get('/api/measure.png')
def api_measure_png():
    tag = request.args['tag']
    which = request.args.get('which', 'crop')
    d = STATE['gp'].root / 'build' / 'curate' / 'measure' / tag
    room = tag.split('_')[0][1:]
    p = d / f'room{room}_actor_{which}.png'
    if not p.exists():
        return jsonify({'error': f'no preview at {p}'}), 404
    from PIL import Image
    img = Image.open(str(p)).convert('RGB')
    scale = int(request.args.get('scale', 2))
    if scale > 1:
        img = img.resize((img.width * scale, img.height * scale), Image.NEAREST)
    return _png(img)                       # room views are 320x200-space too


@app.get('/api/placements')
def api_placements():
    """Where the game itself puts this costume — room, x, y, and (for curated
    bitmap actors) the exact anim.  Removes the guesswork from planted costing;
    see tools/graphics/costume_placements.py."""
    cid = int(request.args['costume'])
    places = [dict(p) for p in costume_placements.for_costume(cid, STATE['game'])]
    # The X-flip the BAKE will use (Slice E): the same resolve_mirror authority the
    # planted default (_planted_mirror) and the sprite pool use, so the measured
    # preview matches what bakes.  Exposed here so the planted pane can default its
    # facing control.
    mir, why, fac = _mirror_for(cid, request)   # honours ?planted=R:A
    if mir == anim_frames.SCUMM_FLIP:
        mir = None             # a planted probe bakes one flip: per-anim default
    place_meta = {'mirror': mir, 'mirror_why': why, 'facing': fac or 'auto'}
    try:
        sf = costume_placements.scripted_facing(cid, STATE['game'])
        place_meta['scripted_facing'] = sf
    except Exception:
        place_meta['scripted_facing'] = None

    # Cross-check the recorded anim against what the costume can actually
    # draw. actor_config carries anims that were never exercised (CO_048 is
    # filed under anim 3, which draws nothing, and room 38 has no baked
    # synthetic objects at all), and defaulting the probe to one of those is
    # an immediate "draws nothing" dead end.
    try:
        enum = anim_frames.enumerate_costume(cid, game=STATE['game'],
                                             spr=_row_spr(cid))
        drawable = {a['anim'] for a in enum['anims']}
        moving = [a['anim'] for a in enum['anims'] if a['cycle'] > 1]
        suggest = (moving or sorted(drawable) or [None])[0]
        for p in places:
            p['anim_draws'] = p.get('anim') in drawable if p.get('anim') is not None else None
            if not p.get('anim_draws'):
                p['suggest_anim'] = suggest
        return jsonify({'costume': cid, 'placements': places,
                        'drawable_anims': sorted(drawable),
                        'moving_anims': moving, 'suggest_anim': suggest,
                        **place_meta})
    except Exception:
        return jsonify({'costume': cid, 'placements': places, **place_meta})


def _ego_actor():
    """The game's ego actor id (actor_config "ego"), 1 when unstated."""
    try:
        return int(json.load(open(STATE['gp'].actor_config))
                   .get('ego', {}).get('actor', 1))
    except Exception:
        return 1


# ------------------------------------------------------ make it reachable --
def _actor_overrides():
    p = STATE['gp'].actor_overrides
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except ValueError:
        return {}


def _enable_plan(costume, keep=None):
    """What would have to change for this costume's curated frames to actually
    REACH THE SCREEN, derived rather than guessed.

    Curating frames is not enough on its own, and the three gates are all
    knowable here:
      * the build only emits a pool blob for costumes an actor wears with
        `role: sprite` (build_crt.render_npc_costume_pool);
      * the runtime resolves (room, actor) -> costume through the AC table,
        which build_ac_table fills ONLY from role: sprite actors — miss it and
        _load_npc_costume_frame returns $FF and you get the placeholder;
      * a chore whose render class is not SPRITE is dropped by the build.
    The GUI knew all three and merely WARNED about them, which left the curator
    hand-editing two files per costume.  This computes the edits; /api/enable
    applies them.
    """
    cid = int(costume)
    try:
        cfg = json.load(open(STATE['gp'].actor_config))
    except Exception as exc:
        return {'error': f'actor_config unreadable: {exc}'}

    actions, warnings = [], []

    # 1) an actor that wears it, preferably one actor_config already knows
    places = [p for p in costume_placements.for_costume(cid, STATE['game'])
              if p.get('room') is not None and p.get('actor') is not None]
    # The ego never draws from the NPC sprite pool (it has its own Bank-3
    # frames), so making it role: sprite would enable nothing — a costume only
    # the ego wears (a cutscene's: room 83's CO_060) ships as a planted figure.
    ego = _ego_actor()
    ego_rooms = sorted({p['room'] for p in places if p['actor'] == ego})
    places = [p for p in places if p['actor'] != ego]
    # EVERY (room, actor) that wears it — the AC table is keyed per room, so
    # being role: sprite in one room does nothing for another.  CO_033 is
    # already sprite in room 83 and still showed the placeholder in room 38.
    cfg_rooms = cfg.get('rooms') or {}
    targets, seen = [], set()
    for p in places:
        sig = (p['room'], p['actor'])
        if sig in seen:
            continue
        e = (cfg_rooms.get(str(p['room'])) or {}).get('actors', {}).get(str(p['actor']))
        seen.add(sig)
        # e is None for an actor only a GLOBAL cutscene dresses — never mined,
        # so never in actor_config, so no AC row and a placeholder on screen.
        # Target it anyway; the enable creates the entry.
        targets.append({'room': p['room'], 'actor': p['actor'],
                        'role': (e or {}).get('role'),
                        'create': e is None,
                        'name': ((e or {}).get('name') or '').strip('"') or None})
    ego_pool = {int(c) for c in (cfg.get('ego') or {}).get('pool_costumes') or []}
    if not targets and ego_rooms:
        # Only the ego wears it.  The ego's PRIMARY costume draws from Bank 3,
        # but every other costume its scripts put it in resolves through the
        # shared pool (sprite_rom.s _load_ego_frame -> ego_pool_frame), driven
        # by actor_config's ego.pool_costumes (CO_003/CO_004 map figures,
        # CO_035 pole climbing) — curated chores play on it too (ec_chore).
        # So a walking costume of the ego (room 18's top-down CO_079, which
        # the climb scripts also swing on the rope) is pooled, not planted;
        # a planted figure is only right for a static cutscene pose (CO_060).
        # This used to be an error telling the curator to plant it.
        if cid not in ego_pool:
            actions.append({'kind': 'ego_pool', 'costume': cid,
                            'rooms': ego_rooms,
                            'why': 'only the ego wears this costume (room '
                                   + ', '.join(map(str, ego_rooms)) + '); the '
                                   'build pools a non-primary ego costume only '
                                   'when actor_config ego.pool_costumes lists '
                                   'it, and _load_ego_frame falls back to the '
                                   'primary figure (CO_001) when it is not '
                                   'pooled.  A planted figure would be wrong: '
                                   'the ego walks in it.'})
        targets = [{'room': ego_rooms[0], 'actor': ego, 'role': 'sprite',
                    'create': False, 'name': 'ego'}]
    if not targets and _compositor_spec(cid) is not None:
        return {'costume': cid, 'error':
                f'drawn by the limb compositor ({_compositor_path().name}), '
                'not through actor_config: it reaches the screen when its '
                'declared scripts dress an actor in it.  Nothing to enable here.',
                'places': places}
    if not targets:
        return {'costume': cid, 'error':
                'no actor_config actor wears this costume — nothing to enable; '
                'the AC table is keyed on (room, actor) and there is no entry '
                'to flip.', 'places': places}
    # An only_costumes game: the engine draws the costume the scripts dress the
    # actor in (ACTOR_COSTUME, sprite_rom.s npc_pool_body); the AC row is only
    # the fallback for an actor nothing ever dressed.  So a pooled costume
    # needs nothing more, and one that is not pooled needs a row listing it,
    # whatever role the row already has for another costume.
    only = 'only_costumes' in _actor_overrides()
    pooled = cid in _pooled_costumes()
    for tgt in targets:
        if not pooled if only else tgt['role'] != 'sprite':
            actions.append({'kind': 'role', 'room': tgt['room'],
                            'actor': tgt['actor'], 'from': tgt['role'],
                            'to': 'sprite',
                            'why': (f"CO_{cid:03d} is not in the sprite pool; "
                                    "listing it on this actor pools it"
                                    if only else
                                    f"AC table needs a ({tgt['room']},{tgt['actor']})"
                                    f" -> {cid} row; build_ac_table only emits "
                                    "role: sprite actors")
                                   + (" (no mined entry — a global cutscene "
                                      "or a script's start arg picks this "
                                      "actor; it will be created)"
                                      if tgt.get('create') else "")})
    room = targets[0]['room']
    actor = targets[0]['actor']

    # 2) render class — would the build drop the curated frames?
    class_ok = anim_frames.render_class_filter(STATE['game'])
    anims = sorted({int(str(f).split(':')[0].split('+')[0])
                    for f in (keep or [])})
    dropped = [a for a in anims if not class_ok(cid, a)]
    if dropped or not anims:
        rc_e = (cfg.get('render_classes', {}).get('costumes', {}) or {}).get(str(cid))
        cur = (rc_e or {}).get('default_class')
        if dropped:
            actions.append({'kind': 'render_class', 'costume': cid,
                            'from': cur, 'to': 'SPRITE', 'anims': dropped,
                            'why': f'{len(dropped)} curated anim(s) are not '
                                   'SPRITE class and build_crt drops them'})

    # 3) stand/walk grid — a pooled costume carries 4 stands + 4 walks unless it
    # is a chore-only prop, and the build SKIPS (one log line, no error) any
    # costume whose grid will not render.  A costume that never walks (CO_015,
    # seated, stand anim 6 only) can only ship as a prop.
    if cid not in anim_frames.chore_only_costumes(STATE['game']):
        grid = path = None
        try:
            path = anim_frames.find_costume(cid, STATE['game'])
            if path is not None:
                grid, _ = rc.emit_npc_pool_blob(str(path))
        except Exception:
            grid = None
        if grid is None:
            missing = []
            for a in range(4, 12):
                try:
                    ok = rc.emit_actor_sprite(str(path), a, 0, 1, 10, None) \
                        if path is not None else None
                except Exception:
                    ok = None
                if not ok:
                    missing.append(a)
            actions.append({'kind': 'chore_only', 'costume': cid,
                            'missing': missing,
                            'why': 'no stand/walk grid (anims '
                                   f"{', '.join(map(str, missing))} draw nothing)"
                                   ' — build_crt skips the costume unless it '
                                   'ships as a chore-only prop, which plays '
                                   'only the curated chores (the first one '
                                   'loops as its rest pose)'})

    # 4) things it must NOT decide
    for r in sorted({t['room'] for t in targets if t['role'] != 'sprite'}):
        here = {p['actor'] for p in places if p['room'] == r}
        mine = {t['actor'] for t in targets if t['room'] == r}
        if len(here) > 2 or (len(here) > 1 and here - mine):
            warnings.append(f"room {r} places {len(here)} actors and has "
                            "only 2 sprite slots — enabling this can starve "
                            "another actor there")
    return {'costume': cid, 'targets': targets, 'room': room, 'actor': actor,
            'pooled': pooled,
            'ego_only': not any(t.get('name') != 'ego' for t in targets),
            'actions': actions, 'warnings': warnings}


@app.get('/api/enable_plan/<int:costume>')
def api_enable_plan(costume):
    row = next((r for r in (STATE['rows'] or [])
                if r.get('backend') == 'sprite' and r.get('costume') == costume), None)
    return jsonify(_enable_plan(costume, (row or {}).get('frames_keep')))


def _pins_yield(gp, path, value):
    """Curation beats a pin: actor_pins.json (applied last by gen_actor_config,
    freezing the old hand-maintained actor_config) must not undo a field the
    curator just set.  Ops at or under `path` are removed; an op that sets a
    whole parent (e.g. a pinned actor entry) gets `value` written inside it."""
    pp = gp.base / 'actor_pins.json'
    if not pp.exists():
        return
    doc = json.loads(pp.read_text())
    keep = []
    for op in doc.get('ops', []):
        q = [str(x) for x in op['path']]
        t = [str(x) for x in path]
        if q[:len(t)] == t:
            continue                        # at or under the curated field
        if t[:len(q)] == q and not op.get('drop') and isinstance(op.get('value'), dict):
            node = op['value']
            for k in t[len(q):-1]:
                node = node.setdefault(k, {})
            node[t[-1]] = value
        keep.append(op)
    if len(keep) != len(doc.get('ops', [])) or keep:
        doc['ops'] = keep
        pp.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + '\n')


def _regen_actor_config(gp):
    """actor_config.json is generated (gen_actor_config: mined draft +
    actor_overrides.json + actor_pins.json); rerun it after an overrides edit."""
    import subprocess
    r = subprocess.run([sys.executable, str(gp.root / 'tools' / 'graphics/gen_actor_config.py'),
                        '--game', gp.game], cwd=gp.root, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError('gen_actor_config failed:\n' + r.stderr[-2000:])


@app.post('/api/enable')
def api_enable():
    """Apply an enable plan to actor_overrides.json (the durable record of the
    curator's decisions), retire any actor_pins.json op it supersedes, and
    regenerate actor_config.json from them (plan_vanilla_and_recipes.md M4)."""
    b = request.get_json(force=True)
    plan = _enable_plan(int(b['costume']), b.get('keep'))
    if plan.get('error'):
        return jsonify(plan), 400
    gp = STATE['gp']
    ovp = gp.actor_overrides
    ov = json.loads(ovp.read_text()) if ovp.exists() else {}
    cfg = json.load(open(gp.actor_config))
    why = b.get('why') or 'curation GUI: enable curated sprite frames'

    if 'only_costumes' in ov:            # the allowlist must follow the click
        ov['only_costumes'] = sorted(
            {int(c) for c in ov['only_costumes']} | {int(plan['costume'])})

    for a in plan['actions']:
        if a['kind'] == 'role':
            r, ac = str(a['room']), str(a['actor'])
            ov.setdefault('rooms', {}).setdefault(r, {}).setdefault(ac, {})
            ov['rooms'][r][ac]['role'] = 'sprite'
            ov['rooms'][r][ac]['_why'] = why
            # An actor a global CUTSCENE dresses has no mined entry at all
            # (gen_actor_config walks room dirs only); the override then
            # carries the costume, and the generator creates the entry from it.
            known = ac in ((cfg.get('rooms') or {}).get(r, {}).get('actors') or {})
            ent, co = ov['rooms'][r][ac], int(plan['costume'])
            if 'only_costumes' in ov:
                # One row, several costumes: keep the ones enabled before.
                # Overwriting `costume` un-enabled the last one (room 9's
                # actor 5: 48, then 52).
                if ent.get('costume') is None and not known:
                    ent['costume'] = co
                elif ent.get('costume') != co:
                    ent['costumes'] = sorted({int(c) for c in ent.get('costumes') or []}
                                             | {co})
            elif not known:
                ent['costume'] = co
            _pins_yield(gp, ['rooms', r, 'actors', ac, 'role'], 'sprite')
        elif a['kind'] == 'render_class':
            co = str(a['costume'])
            ov.setdefault('render_classes', {}).setdefault('costumes', {})[co] = {
                'force_class': 'SPRITE', '_why': why}
            _pins_yield(gp, ['render_classes', 'costumes', co], None)
        elif a['kind'] == 'chore_only':
            co = int(a['costume'])
            ov['chore_only_costumes'] = sorted(
                {int(c) for c in (ov.get('chore_only_costumes') or [])} | {co})
            _pins_yield(gp, ['chore_only_costumes'], None)
        elif a['kind'] == 'ego_pool':
            co = int(a['costume'])
            have = {int(c) for c in ((ov.get('ego') or {}).get('pool_costumes') or [])}
            ov.setdefault('ego', {})['pool_costumes'] = sorted(have | {co})
            # keep a hand-written note on which costume is which; just add this one
            old_why = ov['ego'].get('_why')
            if old_why and co not in have:
                ov['ego']['_why'] = f"{old_why} [+{co}: {why}]"
            elif not old_why:
                ov['ego']['_why'] = why
            _pins_yield(gp, ['ego', 'pool_costumes'], None)

    ovp.write_text(json.dumps(ov, indent=1) + '\n')
    _regen_actor_config(gp)
    rebuild()
    plan['applied'] = True
    plan['totals'] = totals()
    return jsonify(plan)


# ------------------------------------------------------------ cell anchor --
# actor_overrides.json "cell_anchor_drop": {costume: rows}.  The C64 sprite cell
# is 42 rows with the costume's origin on its bottom row, so a figure that
# reaches below its origin loses that part (Loom's CO_004 sparkles, CO_007).
# `rows` raises the origin inside the cell; the sprite is then drawn that much
# too high, which the engine corrects for the costumes listed in
# "cell_anchor_drop_engine" (npc_dy.s, a table generated by gen_game_limits)
# and the game's data corrects for the others (MI1's CO_056: a source patch).
def _anchor_engine_list(ov):
    eng = ov.get('cell_anchor_drop_engine') or []
    return [int(c) for c in (eng if isinstance(eng, list) else [eng])]


def _anchor_state(costume):
    ov = _actor_overrides()
    rows = int((ov.get('cell_anchor_drop') or {}).get(str(costume), 0))
    engine = costume in _anchor_engine_list(ov)
    above = below = 0
    try:
        c = _costume(costume)
        for a in range(256):
            try:
                fig = rc.render_anim(c, a)
            except Exception:
                break
            if fig is None:
                continue
            above = max(above, int(fig.oy))
            below = max(below, int(fig.h) - int(fig.oy) - 1)
    except FileNotFoundError:
        pass
    shrink = (ov.get('cell_shrink') or {}).get(str(costume))
    fit_pct = None
    try:                    # what shrink "auto" would draw at, vs the world scale
        path = str(anim_frames.find_costume(int(costume), STATE['game']))
        rc._CELL_SHRINK = {k: v for k, v in rc._cell_shrink().items() if k != costume}
        base = rc.costume_cell_scale(path)
        rc._CELL_SHRINK = None
        fit = rc.costume_fit_scale(rc.load_costume(path))
        fit_pct = min(100, int(fit / base * 100))
    except Exception:
        rc._CELL_SHRINK = None
    return {'costume': costume, 'rows': rows, 'engine': engine,
            'data_compensated': bool(rows) and not engine,
            'above': above, 'below': below, 'cell_rows': 42,
            'shrink': None if shrink is None else int(shrink), 'fit_pct': fit_pct}


@app.get('/api/anchor_drop/<int:costume>')
def api_anchor_drop(costume):
    """The costume's cell_anchor_drop and how far its frames reach above and
    below the origin (what the 42-row cell has to hold)."""
    return jsonify(_anchor_state(costume))


@app.post('/api/anchor_drop')
def api_anchor_drop_set():
    """Write cell_anchor_drop for a costume (0 removes it) to actor_overrides.json
    and regenerate actor_config.json, as /api/enable does.  A NEW entry is
    engine-compensated (cell_anchor_drop_engine); an existing one keeps how it
    is compensated unless `engine` says otherwise.  The cart needs a rebuild."""
    b = request.get_json(force=True)
    co = int(b['costume'])
    rows = int(b.get('rows', 0))
    if not 0 <= rows <= 41:
        return jsonify({'error': 'rows must be 0..41 (the cell is 42 rows)'}), 400
    gp = STATE['gp']
    ovp = gp.actor_overrides
    ov = json.loads(ovp.read_text()) if ovp.exists() else {}
    drops = {str(k): int(v) for k, v in (ov.get('cell_anchor_drop') or {}).items()}
    eng = _anchor_engine_list(ov)
    had = str(co) in drops
    engine = bool(b['engine']) if 'engine' in b else (co in eng if had else True)
    if rows:
        drops[str(co)] = rows
    else:
        drops.pop(str(co), None)
        engine = False
    eng = sorted(set(eng) - {co}) + ([co] if engine else [])
    eng = sorted(eng)
    if drops:
        ov['cell_anchor_drop'] = dict(sorted(drops.items(), key=lambda kv: int(kv[0])))
    else:
        ov.pop('cell_anchor_drop', None)
    if eng:
        ov['cell_anchor_drop_engine'] = eng
    else:
        ov.pop('cell_anchor_drop_engine', None)
    ovp.write_text(json.dumps(ov, indent=1) + '\n')
    _regen_actor_config(gp)
    # every cached cell of this costume is stale now
    rc._ANCHOR_DROPS = None
    _COSTUMES.clear()
    anim_frames._costume_cache.clear()
    _STRIP_CACHE.clear()
    rebuild()
    out = _anchor_state(co)
    out['saved'] = True
    return jsonify(out)


@app.post('/api/cell_shrink')
def api_cell_shrink_set():
    """Write cell_shrink for a costume to actor_overrides.json: `percent` of the
    world scale (1..100), 0 = shrink until every frame fits the cell whole, or
    null to remove it (clip the sides at the world scale, the default).
    Regenerates actor_config.json; the cart needs a rebuild."""
    b = request.get_json(force=True)
    co = int(b['costume'])
    pct = b.get('percent')
    if pct is not None:
        pct = int(pct)
        if not 0 <= pct <= 100:
            return jsonify({'error': 'percent must be 0 (fit) .. 100'}), 400
    gp = STATE['gp']
    ovp = gp.actor_overrides
    ov = json.loads(ovp.read_text()) if ovp.exists() else {}
    sh = {str(k): int(v) for k, v in (ov.get('cell_shrink') or {}).items()}
    if pct is None:
        sh.pop(str(co), None)
    else:
        sh[str(co)] = pct
    if sh:
        ov['cell_shrink'] = dict(sorted(sh.items(), key=lambda kv: int(kv[0])))
    else:
        ov.pop('cell_shrink', None)
    ovp.write_text(json.dumps(ov, indent=1) + '\n')
    _regen_actor_config(gp)
    rc._CELL_SHRINK = None
    _COSTUMES.clear()
    anim_frames._costume_cache.clear()
    _STRIP_CACHE.clear()
    rebuild()
    out = _anchor_state(co)
    out['saved'] = True
    return jsonify(out)


# ---------------------------------------------------------- hidden actors --
# actor_obj_map.json "hidden": true (bit 6 of the bundle's actor byte): the
# actor never takes an NPC sprite slot in that room, so it draws nothing
# instead of the placeholder silhouette (drain_putact.s).  The runtime table
# holds 3 rows per room (build_room.py asserts it), presence rows included.
_AOM_CAP = 3


def _aom_path():
    return STATE['gp'].base / 'actor_obj_map.json'


def _room_actors(room):
    """Every non-ego actor known to be in `room`: actor_config's entries, the
    placements' wearers, the scripts' literal putActorInRoom targets and the
    rows already hidden — each with its costumes and whether it is hidden."""
    import costume_placements as cp
    room, ego = int(room), _ego_actor()
    out = {}

    def rec(a):
        return out.setdefault(int(a), {'actor': int(a), 'costumes': set(),
                                       'role': None, 'hidden': False})
    try:
        cfg = json.load(open(STATE['gp'].actor_config))
        for a, e in ((cfg.get('rooms') or {}).get(str(room)) or {}).get('actors', {}).items():
            r = rec(a)
            r['role'] = e.get('role')
            r['costumes'] |= {int(c) for c in (e.get('costumes') or [])}
            if e.get('costume') is not None:
                r['costumes'].add(int(e['costume']))
    except Exception:
        pass
    for co, rows in cp.placements(STATE['game']).items():
        for p in rows:
            if p.get('room') == room and p.get('actor') is not None:
                rec(p['actor'])['costumes'].add(int(co))
    lit, comp = cp.room_puts(STATE['game'])
    for r_, a in lit:
        if r_ == room:
            rec(a)
    try:
        rows = STATE['gp'].actor_obj_map().get(str(room)) or []
    except Exception:
        rows = []
    for e in rows:
        if e.get('hidden'):
            rec(e['actor_id'])['hidden'] = True
    out.pop(ego, None)
    return {'room': room,
            'actors': [dict(v, costumes=sorted(v['costumes']))
                       for _, v in sorted(out.items())],
            'computed_puts': room in comp,
            'rows': len(rows), 'cap': _AOM_CAP}


@app.get('/api/room_actors')
def api_room_actors():
    return jsonify(_room_actors(request.args['room']))


def _aom_recipe_path():
    """The curation rows' file: the top recipe's actor_obj_map.json (else the
    reference recipe's).  The port file keeps the clickable-actor rows."""
    gp = STATE['gp']
    dirs = gp.recipe_dirs()
    return (dirs[-1] if dirs else gp.base / 'recipes' / 'reference') / 'actor_obj_map.json'


@app.post('/api/actor_hidden')
def api_actor_hidden():
    """Add or drop a room's "hidden" row for one actor.  Hiding is curation,
    so the row goes to the recipe's actor_obj_map.json (merged over the port
    file by GamePaths.actor_obj_map; plan_vanilla_and_recipes.md M4); the
    room's bundle picks it up at the next build."""
    b = request.get_json(force=True)
    room, actor, hide = int(b['room']), int(b['actor']), bool(b['hidden'])
    if actor == _ego_actor():
        return jsonify({'error': 'the ego is not an NPC sprite actor'}), 400
    if not 0 < actor < 0x40:
        return jsonify({'error': f'actor {actor} out of range 1..63'}), 400
    merged = STATE['gp'].actor_obj_map().get(str(room)) or []
    mine = [e for e in merged if int(e.get('actor_id', -1)) == actor]
    path = _aom_recipe_path()
    m = json.loads(path.read_text()) if path.exists() else {}
    rows = m.get(str(room)) or []
    if hide:
        if any(e.get('presence') for e in mine):
            return jsonify({'error': f'actor {actor} is presence-gated in room '
                                     f'{room}; it already draws no sprite'}), 400
        if any(e.get('hidden') for e in mine):
            return jsonify(_room_actors(room))
        if not mine and len(merged) >= _AOM_CAP:
            return jsonify({'error': f'room {room} already has {len(merged)} '
                                     f'actor_obj_map rows; the engine holds '
                                     f'{_AOM_CAP} per room'}), 400
        # an actor the port file maps keeps its row: the recipe row only adds
        # the flag (the merge updates by actor_id)
        row = {'actor_id': actor, 'hidden': True} if mine else \
              {'actor_id': actor, 'obj_id': 0, 'hidden': True}
        row['_comment'] = 'curation GUI: hidden — no sprite in this room (no placeholder)'
        rows.append(row)
    else:
        rows = [e for e in rows if int(e.get('actor_id', -1)) != actor]
        if any(e.get('hidden') for e in mine) and \
                not any(e.get('hidden') for e in (m.get(str(room)) or [])
                        if int(e.get('actor_id', -1)) == actor):
            return jsonify({'error': f'actor {actor} is hidden by the port file '
                                     f'(data/<game>/actor_obj_map.json), not by '
                                     f'curation; edit that file'}), 400
    if rows:
        m[str(room)] = rows
    else:
        m.pop(str(room), None)
    doc = {k: v for k, v in m.items() if k.startswith('_')}
    doc.update(sorted(((k, v) for k, v in m.items() if not k.startswith('_')),
                      key=lambda kv: int(kv[0])))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + '\n')
    return jsonify(_room_actors(room))


# ---------------------------------------------------------- planted bake --
def _entry_obj_span(e):
    """The object ids a planted v2 entry owns (synth_claims.entry_obj_span)."""
    import synth_claims
    return synth_claims.entry_obj_span(e)


def _synth_ids_in_use(room, exclude=None, exclude_ids=()):
    """Every synthetic object id already spoken for: actor_config static poses,
    driver frame blocks (chore_map / cycles / idle), and this room's baked
    sidecar objects."""
    import synth_claims
    used = synth_claims.claimed_ids(STATE['gp'])
    used |= {o for o in _sidecar_objects(int(room), runtime=False) if o >= 1000}
    if exclude is not None:
        used.discard(int(exclude))
    used -= {int(o) for o in exclude_ids}
    return used


def _alloc_base_obj(room, n, requested=None):
    """A FREE block of synthetic object ids — never a reused one.

    The first version inherited actor_config's `synthetic_obj_id`. That is not
    a spare id: for the room-28 pirates it is 1500, which gen_actor_patches
    documents as "must match drain_putact.s SYNTH_PIRATE_OBJ" — the engine's
    own handle on that actor's STATIC pose. Handing it to a driver idle cycle
    (which build_crt then forces default-OFF) hung the game entering room 28.
    Safe for the fire only because nothing else referenced 1514; generalising
    from that one case was the bug.  A presence-gated actor is the ONE case
    that deliberately bakes at the static id — see _plant_plan.
    """
    used = _synth_ids_in_use(room)

    if requested is not None:
        r = int(requested)
        clash = [o for o in range(r, r + n) if o in used]
        if clash:
            return None, (f'base {r} collides with existing synthetic obj(s) '
                          f'{clash} — pick another')
        return r, f'curator-specified base {r}'
    b = 1600
    while any(o in used for o in range(b, b + n)):
        b += n
    return b, (f'allocated base {b} (first free block of {n}; '
               f'{len(used)} synthetic ids already in use)')


def _presence_gated_objs():
    """Synthetic obj ids the ENGINE owns: actor_obj_map.json "presence": true.

    The presence hook (drain_putact.s) shows and hides these from
    putActorInRoom, so no driver may claim their default state — build_crt
    enforces one owner per object.  A planted animation for such an actor is
    baked AT the gated object (frame 0 IS it) and the driver gates its cycling
    on that object's live state (`presence_obj` in the RA payload).
    """
    try:
        m = STATE['gp'].actor_obj_map()
    except Exception:
        return set()
    return {int(e['obj_id']) for entries in m.values() for e in entries
            if e.get('presence') and e.get('obj_id') is not None}


def _aa_spans(raw, room, actor, costume):
    """Text spans of the actor_animations entries for one (room, actor, costume).

    Brace-matched over the raw document (strings and escapes respected) so a
    re-bake can replace ONE entry without reserialising the file.
    """
    key = raw.find('"animations"')
    lb = raw.find('[', key) if key >= 0 else -1
    if lb < 0:
        return []
    spans, i, depth, start, instr, esc = [], lb + 1, 0, None, False, False
    while i < len(raw):
        c = raw[i]
        if instr:
            if esc:
                esc = False
            elif c == '\\':
                esc = True
            elif c == '"':
                instr = False
        elif c == '"':
            instr = True
        elif c in '{[':
            if depth == 0 and c == '{':
                start = i
            depth += 1
        elif c in '}]':
            if depth == 0:                       # the array's own ]
                break
            depth -= 1
            if depth == 0 and start is not None:
                try:
                    e = json.loads(raw[start:i + 1])
                except Exception:
                    e = {}
                if (e.get('room') == room and e.get('actor') == actor
                        and e.get('costume') == costume):
                    spans.append((start, i + 1))
                start = None
        i += 1
    return spans


def _aa_entry(room, actor, costume):
    """The shipped actor_animations entry for one (room, actor, costume), or None."""
    try:
        for e in json.loads(STATE['gp'].actor_animations.read_text()).get('animations', []):
            if (e.get('room'), e.get('actor'), e.get('costume')) == (room, actor, costume):
                return e
    except Exception:
        pass
    return None


def _header_mirror(cid):
    p = anim_frames.find_costume(f'CO_{int(cid):03d}', game=STATE['game'])
    return bool(rc.load_costume(str(p)).mirror) if p else False


def _facing_mirror(cid, facing):
    """The X-flip the planted bake gives a curated facing: resolve_mirror with the
    costume header, exactly what gen_actor_patches._planted_mirror computes from
    an entry `facing`.  (mirror, why); mirror is None for 'auto'."""
    if facing in (None, '', 'auto'):
        return None, None
    return anim_frames.resolve_mirror(cid, game=STATE['game'], override=facing,
                                      header_mirror=_header_mirror(cid))


def _entry_mirror(e):
    """(mirror, why) the bake uses for a shipped entry — gen_actor_patches.
    _planted_mirror, read-only.  An explicit `mirror` WINS over every facing, so
    a facing saved anywhere else (the catalog, the sprite row) never reaches a
    planted figure; the curation GUI has to edit this entry to flip it."""
    if 'mirror' in e:
        return bool(e['mirror']), 'explicit "mirror" in actor_animations.json'
    m, why = anim_frames.resolve_mirror(e['costume'], game=STATE['game'],
                                        override=e.get('facing'),
                                        header_mirror=_header_mirror(e['costume']))
    return (bool(m) if m is not None else False), why


def _set_top_key(text, key, literal):
    """Set a TOP-LEVEL key of one JSON object given as text, keeping every other
    byte (the entry may be a hand-formatted one-liner with long _comment strings,
    which can themselves mention the key).  Inserts after `{` when absent."""
    i, depth, instr, esc, tok = 0, 0, False, False, None
    while i < len(text):
        c = text[i]
        if instr:
            if esc:
                esc = False
            elif c == '\\':
                esc = True
            elif c == '"':
                instr = False
                if depth == 1 and text[tok + 1:i] == key:
                    j = i + 1
                    while text[j] in ' \t\r\n':
                        j += 1
                    if text[j] == ':':
                        v0 = j + 1
                        while text[v0] in ' \t\r\n':
                            v0 += 1
                        v1 = v0
                        while text[v1] not in ',}\r\n \t':
                            v1 += 1
                        return text[:v0] + literal + text[v1:]
        elif c == '"':
            instr, tok = True, i
        elif c in '{[':
            depth += 1
        elif c in '}]':
            depth -= 1
        i += 1
    lb = text.index('{') + 1
    ws = text[lb:len(text) - len(text[lb:].lstrip())] or ' '
    return text[:lb] + ws + f'"{key}": {literal},' + text[lb:]


def _q_sources(q):
    """Every script that puts a placement row there (placements() folds
    duplicates into the first row's `also`)."""
    return [str(q.get('source', ''))] + [str(s) for s in q.get('also') or []]


def _spot_rank(q, room):
    """Sort key for a scripted placement of an actor in `room`: the room's own
    entry/local scripts (ir:LF_<room>/...) before global scripts."""
    own = f'ir:LF_{int(room):03d}/'
    return 0 if any(s.startswith(own) for s in _q_sources(q)) else 1


def _q_scripted(q):
    return any(s.startswith('ir:') for s in _q_sources(q))


def _q_source(q, room):
    """The script to name for a row: the room's own first."""
    own = f'ir:LF_{int(room):03d}/'
    srcs = [s for s in _q_sources(q) if s.startswith('ir:')]
    srcs.sort(key=lambda s: 0 if s.startswith(own) else 1)
    return srcs[0][3:] if srcs else str(q.get('source', ''))


def _actor_spots(room, actor, costume):
    """Every distinct place the scripts put `actor` in `room` while it wears
    `costume`, the room's own scripts first: [{x, y, source}].  A planted
    entry has ONE place, so more than one means the figure is drawn at the
    entry's spot even while the actor stands at the others."""
    rows = []
    for q in costume_placements.placements(STATE['game']).get(int(costume), []):
        if (q['room'] == int(room) and q.get('actor') == int(actor)
                and q.get('x') is not None and not q.get('ambiguous')
                and _q_scripted(q)):
            rows.append(q)
    rows.sort(key=lambda q: _spot_rank(q, room))
    out, seen = [], set()
    for q in rows:
        k = (int(q['x']), int(q['y']))
        if k not in seen:
            seen.add(k)
            out.append({'x': k[0], 'y': k[1], 'source': _q_source(q, room)})
    return out


def _plant_plan(costume, keep, room=None, x=None, y=None, base=None, facing=None,
                actor=None):
    """The concrete bake for a planted animation — every value resolved.

    The bake card used to print a template with N/K/.. placeholders, which is a
    worksheet, not automation: the GUI already knows the room, the position, the
    poses picked and the mirror.  It also omitted the half that makes a planted
    animation actually MOVE — without an actor_animations.json entry the frames
    are baked objects nothing ever cycles.
    """
    cid = int(costume)
    fids = [f for f in (keep or [])]
    if not fids:
        return {'error': 'no frames picked — pick the poses first'}
    # Keep every pick as its own frame id ("anim:step" or "body+head:step") —
    # the baker renders exactly these.  This used to record only the FIRST
    # anim and a frame count, so the baker decimated that one anim over N
    # frames: a 1-step anim shipped N identical stills (the troll's 27).
    parsed = {}
    for f in fids:
        pf = anim_frames.parse_fid(f)
        if pf is None:
            continue
        layers, step = pf
        parsed['+'.join(str(a) for a in layers) + f':{step}'] = (tuple(layers), step)
    if not parsed:
        return {'error': f'could not parse frame ids: {fids[:3]}'}
    pose_ids = sorted(parsed, key=lambda k: parsed[k])
    poses = [(parsed[k][0][0], parsed[k][1]) for k in pose_ids]

    pl = costume_placements.for_costume(cid, STATE['game'])
    cfg = json.load(open(STATE['gp'].actor_config))
    pick = None
    ego = _ego_actor()
    if actor is not None:
        # The sequence editor names the actor: room 5's three fires wear one
        # costume, and the room's first placement put all three on one spot.
        mine = [p for p in pl if p.get('actor') == int(actor)
                and (room is None or p['room'] == int(room))]
        if mine:
            pl = mine
    for p in pl:
        e = (cfg.get('rooms', {}).get(str(p['room'])) or {}).get('actors', {}) \
            .get(str(p['actor']))
        if e is None and p.get('actor') == ego:
            # the ego has no per-room entry; its spot is the script's own
            # putActor (costume_placements, e.g. SC_062's (136, 121))
            e = {}
        if e is not None and (room is None or p['room'] == int(room)):
            pick = (p, e)
            break
    if pick is None and actor is not None:
        # Not in actor_config (an only_costumes game lists sprite wearers only):
        # the script's own putActor is the spot.
        pick = next(((p, {}) for p in sorted(pl, key=lambda q: _spot_rank(q, q['room']))
                     if p.get('actor') == int(actor)
                     and p.get('x') is not None
                     and (room is None or p['room'] == int(room))), None)
    if pick is None:
        return {'error': 'no actor_config actor wears this costume — a planted '
                         'bake needs a (room, actor) to attach to'}
    p, e = pick
    R = int(room if room is not None else p['room'])
    A = int(p['actor'])
    ex, ey = e.get('x'), e.get('y')
    if not ({'x', 'y'} & set(e.get('_manual') or [])):
        # actor_config keeps ONE spot per actor; an actor that wears several
        # costumes here stands where the script dressing it in THIS one puts
        # it (room 53's actor 8: CO_086 at (280, 116), CO_088 at (547, 28)).
        # An only_costumes game's row lists just the enabled costumes, so the
        # spot of a one-costume row may still be another costume's: Loom room
        # 9's actor 7 lists CO_041 alone, at CO_044's (172, 100).
        # A `role: sprite` row carries no spot at all (the sprite is placed at
        # runtime), so the script's own putActor is the only position there
        # is: room 80's cannon (actor 11, CO_057) is put at (203, 121) by the
        # entry script, and without this it baked at the (160, 130) fallback.
        spots = {}                      # costume -> the spots scripts put it at
        for co, rows in costume_placements.placements(STATE['game']).items():
            for q in rows:
                if (q['room'] == R and q.get('actor') == A
                        and _q_scripted(q)
                        and q.get('x') is not None and not q.get('ambiguous')):
                    spots.setdefault(int(co), []).append(
                        (_spot_rank(q, R), q['x'], q['y']))
        # The room's own scripts first: where the actor stands when you walk
        # in.  A global cutscene may put it elsewhere in the same room later
        # (Loom room 8: SC_046 regroups the Elders after the trial, and its
        # spots came first, so the first planted Elder landed on Hetchel's).
        spots = {co: [xy[1:] for xy in sorted(v, key=lambda t: t[0])]
                 for co, v in spots.items()}
        own = spots.get(cid) or []
        listed = e.get('costumes') or []
        if own and (ex is None or len(listed) > 1
                    or cid not in (listed or [cid])
                    or ((ex, ey) not in own
                        and any((ex, ey) in v for v in spots.values()))):
            ex, ey = own[0]
    X = int(x if x is not None else (ex if ex is not None else p.get('x') or 160))
    Y = int(y if y is not None else (ey if ey is not None else p.get('y') or 130))
    # The flip: the curator's facing control -> the shipped entry's (a re-bake
    # keeps it) -> actor_config -> resolve_mirror.  This used to ignore both of
    # the first two, so a re-bake silently reverted a flip.
    shipped = _aa_entry(R, A, cid)
    mirror, m_why = _facing_mirror(cid, facing)
    if mirror is None and shipped is not None:
        mirror, m_why = _entry_mirror(shipped)
    if mirror is None and e.get('mirror') is not None:
        # A generated `mirror` is the flip of the row's own widest anim, so
        # _seq_draft follows its sequences' anims instead (Loom room 9's actor
        # 6: anim 4 faces W, flipped; the planted anim 26 faces S, as stored).
        mirror = e['mirror']
        m_why = ('actor_config "mirror"' if 'mirror' in (e.get('_manual') or [])
                 else 'generated actor_config "mirror"')
    if mirror is None:
        mirror, m_why = anim_frames.resolve_mirror(cid, game=STATE['game'])

    # PRESENCE-GATED actor: the engine's presence hook owns its static object
    # (shown/hidden from putActorInRoom). Declaring `presence_obj` hands that id
    # to the RA driver, which renders it as FRAME 0 and only cycles while the
    # object is live — so one owner draws the resting figure, and the animation
    # stops when the scripts take the actor out of the room. Frames 1.. are an
    # ordinary allocated block (synthetic statics are packed 1500,1501,.., so the
    # block can NOT simply start at the presence id).
    static = e.get('synthetic_obj_id')
    gated = static is not None and int(static) in _presence_gated_objs()
    B, b_note = _alloc_base_obj(R, len(poses), base)
    if B is None:
        return {'error': b_note}

    entry = {
        'room': R, 'actor': A, 'costume': cid, 'x': X, 'y': Y,
        'mirror': bool(mirror),
        '_why': f'curation GUI: planted animation from {len(poses)} curated pose(s)'
                + (f'; presence-gated — frame 0 is baked on obj {int(static)}, the '
                   f'object the putActorInRoom hook shows and hides, and the driver '
                   f'only cycles while it is live' if gated else ''),
        'chore_map': {'base_obj_id': B, 'chores': []},
        'idle': {'poses': pose_ids, 'frames': len(pose_ids),
                 'base_obj_id': B, 'tick': 8},
    }
    if gated:
        entry['presence_obj'] = int(static)
    return {'costume': cid, 'room': R, 'actor': A, 'x': X, 'y': Y,
            'base_obj_id': B, 'mirror': bool(mirror), 'mirror_why': m_why,
            'shipped_mirror': (_entry_mirror(shipped)[0]
                               if shipped is not None else None),
            'poses': [{'anim': a, 'step': st, 'fid': k}
                      for (a, st), k in zip(poses, pose_ids)],
            'objs': ([int(static)] + [B + k for k in range(1, len(poses))]
                     if gated else [B + k for k in range(len(poses))]),
            'entry': entry, 'base_note': b_note,
            'presence_gated': bool(gated),
            'warnings': ([] if e.get('width_forced') else
                         ['this actor is not width_forced in actor_config, so '
                          '`--from-config` would not have baked it; the entry '
                          'below is what makes it bake and cycle'])
                       + ([f'actor {A} is presence-gated: frame 0 REPLACES the static '
                           f'pose baked at obj {int(static)}, and the animation only '
                           f'runs while the scripts have the actor in the room']
                          if gated else []),
            'commands': ['python3 tools/graphics/gen_actor_patches.py --animations',
                         'cd src && make GAME=mi1-ega']}


@app.post('/api/plant_plan')
def api_plant_plan():
    """Plan from the LIVE picks. Reading frames_keep off the saved row meant an
    unsaved selection — the normal case while curating — always reported
    "no frames picked"."""
    b = request.get_json(force=True)
    cid = int(b['costume'])
    keep = b.get('keep')
    if not keep:
        row = next((r for r in (STATE['rows'] or [])
                    if r.get('costume') == cid and r.get('frames_keep')), None)
        keep = (row or {}).get('frames_keep')
    return jsonify(_plant_plan(cid, keep, room=b.get('room'),
                               x=b.get('x'), y=b.get('y'),
                               facing=b.get('facing')))


@app.post('/api/plant_bake')
def api_plant_bake():
    """Write the driver entry and RUN the bake.  Unlike every other write in
    this app this one touches a room sidecar, so it is explicit, it reports the
    git diff, and the entry it adds is the reviewable record of what it did."""
    b = request.get_json(force=True)
    plan = _plant_plan(int(b['costume']), b.get('keep'), b.get('room'),
                       b.get('x'), b.get('y'), b.get('base_obj_id'),
                       facing=b.get('facing'))
    if plan.get('error'):
        return jsonify(plan), 400
    shipped = _aa_entry(plan['room'], plan['actor'], plan['costume'])
    if shipped is not None and 'sequences' in shipped:
        # This bake writes a looping idle of the picks and replaces the entry:
        # on a sequence entry it deletes every chore and plays the picks (talk
        # frames, say) forever.  The sequence editor owns those entries.
        return jsonify({'error': 'room %d actor %d has chore sequences; edit them '
                                 'in the sequence editor (this bake would replace '
                                 'them with a looping idle)'
                                 % (plan['room'], plan['actor'])}), 400

    gp = STATE['gp']
    # SPLICE the entry in rather than re-serialising: actor_animations.json is a
    # hand-formatted document (multi-key lines, long _comment rationales) and a
    # json.dump reflowed all of it — 149 insertions for one added entry, plus
    # ensure_ascii mangling every em-dash. Existing entries stay byte-identical.
    _stamp_carts(plan['entry'], shipped)
    raw = gp.actor_animations.read_text()
    body = json.dumps(plan['entry'], indent=2, ensure_ascii=False)
    body = '\n'.join('  ' + ln for ln in body.splitlines())
    # A re-bake (the same room/actor/costume baked twice) used to take a
    # json.dump path that reflowed the WHOLE document — 143 insertions for one
    # replaced entry, and every hand-written multi-key line lost. Delete the old
    # entry by its TEXT SPAN so untouched entries stay byte-identical either way.
    for start, end in reversed(_aa_spans(raw, plan['room'], plan['actor'],
                                         plan['costume'])):
        tail = raw[end:]
        cut = len(tail) - len(tail.lstrip(' \t\r\n'))
        if tail[cut:cut + 1] == ',':                  # eat the following comma
            end += cut + 1
        else:                                         # last element: the one before
            head_ws = raw[:start].rstrip()
            if head_ws.endswith(','):
                start = len(head_ws) - 1
        raw = raw[:start] + raw[end:]
    close = raw.rstrip().rfind(']')
    head = raw[:close].rstrip()
    sep = ',\n' if head.rstrip().endswith(('}', ']')) else '\n'
    gp.actor_animations.write_text(head + sep + body + '\n ]\n}\n')

    plan.update(_bake_one(plan['room'], plan['actor']))
    rebuild()
    return jsonify(plan)


def _curating_cart():
    """The cart being curated: `--cart`, else the cart whose freemap the
    budget meter reads (carts[0], falling back to cart1)."""
    if STATE.get('cart'):
        return STATE['cart']
    _, path, _, _ = _freemap()
    return Path(path).name.split('.')[0] if path else None


def _stamp_carts(entry, shipped=None):
    """Cart ownership of a NEW planted row (build_crt planted_row_on_cart):
    in a room several carts hold, the row ships only on the cart being
    curated, so planting a shared room for cart 1 no longer fills cart 2.
    A re-bake keeps the shipped row's `carts`; a room on one cart is left
    unstamped (it ships wherever its room does)."""
    if shipped is not None and 'carts' in shipped:
        entry['carts'] = list(shipped['carts'])
        return
    if 'carts' in entry:
        return
    room = int(entry['room'])
    holders = [c['id'] for c in STATE['gp'].manifest()['carts']
               if any(int(r['scumm_id']) == room for r in c.get('rooms', []))]
    cur = _curating_cart()
    if len(holders) > 1 and cur in holders:
        entry['carts'] = [cur]


def _write_and_bake(raw, room, actor, purge=()):
    """Write actor_animations.json as `raw` and re-bake that one entry; when
    the bake fails, put the previous file back.  A failed bake leaves the room
    sidecar as it was, so keeping the new entry paired it with frames baked
    for the old one: the build then gave every chore another sequence's
    object ids (room 29: the leg chore drew the hands-up frame)."""
    path = STATE['gp'].actor_animations
    before = path.read_text()
    path.write_text(raw)
    res = _bake_one(room, actor, purge)
    if not res['ok']:
        path.write_text(before)
        res['rolled_back'] = True
    return res


def _bake_one(room, actor, purge=()):
    """Re-bake ONE actor_animations entry into its room sidecar.  `make` never
    runs gen_actor_patches, so an entry edit reaches the cart only through this.
    `purge`: object ids the entry owned before the edit and no longer does."""
    gp = STATE['gp']
    env = dict(os.environ)
    env['PATH'] = env.get('PATH', '') + os.pathsep + str(
        gp.root / 'tools' / 'node_modules' / '.bin')
    env['SCUMM64_GAME'] = STATE['game']
    proc = subprocess.run(
        [sys.executable, str(_TOOLS / 'graphics/gen_actor_patches.py'), '--animations',
         '--only', f'{room}:{actor}']
        + (['--purge-objs', ','.join(str(o) for o in sorted(purge))] if purge else []),
        capture_output=True, text=True, env=env, cwd=str(gp.root), timeout=1800)
    diff = subprocess.run(['git', 'diff', '--stat', '--',
                           str(gp.rooms), str(gp.actor_animations)],
                          capture_output=True, text=True, cwd=str(gp.root))
    return {'ok': proc.returncode == 0, 'stdout': proc.stdout[-4000:],
            'stderr': proc.stderr[-2000:], 'git_diff': diff.stdout[-2000:]}


@app.post('/api/planted_mirror')
def api_planted_mirror():
    """Flip a SHIPPED planted animation: set `mirror` on its actor_animations
    entry and re-bake that entry.  Poses, object ids and timing are untouched —
    /api/plant_bake would replace the entry from the live frame picks and
    allocate a new id block, which is not what turning a figure round means.

    The curator's facing is turned into an explicit `mirror` (not stored as
    `facing`) because the bake lets an explicit mirror win, and hand-tuned
    entries already carry one."""
    b = request.get_json(force=True)
    room, actor, cid = int(b['room']), int(b['actor']), int(b['costume'])
    shipped = _aa_entry(room, actor, cid)
    if shipped is None:
        return jsonify({'error': f'no actor_animations entry for room {room} '
                                 f'actor {actor} CO_{cid:03d} — bake it first'}), 400
    if b.get('mirror') is not None:      # the sequence editor's flip control
        mirror, why = bool(b['mirror']), 'set in the sequence editor'
    else:
        mirror, why = _facing_mirror(cid, b.get('facing'))
    if mirror is None:
        return jsonify({'error': 'pick a facing (auto keeps the shipped flip)'}), 400
    before = _entry_mirror(shipped)[0]
    out = {'room': room, 'actor': actor, 'mirror': bool(mirror),
           'mirror_why': why, 'was': before}
    if bool(mirror) == before:
        out.update(ok=True, unchanged=True)
        return jsonify(out)

    gp = STATE['gp']
    raw = gp.actor_animations.read_text()
    spans = _aa_spans(raw, room, actor, cid)
    for start, end in reversed(spans):
        raw = raw[:start] + _set_top_key(raw[start:end], 'mirror',
                                         'true' if mirror else 'false') + raw[end:]
    out.update(_write_and_bake(raw, room, actor))
    rebuild()
    return jsonify(out)


# ------------------------------------------------------- planted sequences --
# A planted row is curated PER
# SEQUENCE (rest, the talk pair, each scripted chore), saved as the v2
# `sequences` form of its actor_animations.json entry and re-baked alone.

def _seq_clean(sequences):
    """The draft `sequences` object as the page sends it, normalised to the
    entry form planted_sequences reads: keys as strings, rest first, only the
    keys the format knows, derived values left out unless overridden."""
    # the order every shipped entry writes its keys in, whatever order the
    # page's edits left them in, so an unchanged sequence re-saves identically
    keep = ('anim', 'steps', 'under', 'poses', 'crop', 'glide', 'offset', 'clip_objects',
            'under_objects', 'erase_to_objects', 'over_objects', 'delta', 'overlay', 'as_rest', 'as', 'mode',
            'tick', 'unify', 'mirror', 'scale')
    out = {}
    items = list((sequences or {}).items())
    items.sort(key=lambda kv: (kv[0] != 'rest',))
    for k, sq in items:
        k = str(k)
        sq = {kk: v for kk, v in (sq or {}).items() if kk in keep and v is not None}
        if sq.get('as_rest'):
            out[k] = {'as_rest': True}
            continue
        if sq.get('as') is not None:
            out[k] = {'as': str(sq['as'])}
            continue
        if 'poses' in sq:
            sq.pop('anim', None)
            sq.pop('steps', None)
            sq.pop('under', None)
        if sq.get('overlay') is False:
            sq.pop('overlay')
        if sq.get('unify') is True:
            sq.pop('unify')
        out[k] = {kk: sq[kk] for kk in keep if kk in sq}   # one canonical key order
    return out


_KIND0_KEYS = ('cycles', 'trigger_chore', 'gate')
_OLD_FORM_KEYS = ('chore_map', 'idle', 'layers', 'frames', 'tick')


def _seq_own_ids(entry):
    """Every object id an entry owns, so a re-save can keep its block and a
    bake can purge the ones it drops: a v2 entry's frame_objs; an older
    chore_map/idle entry's blocks (gen_actor_patches' kind-1 layout)."""
    import planted_sequences as ps
    if entry is None:
        return set()
    if 'sequences' in entry:
        try:
            c = _costume(entry['costume'])
            return set(ps.frame_objs(entry, ps.resolve_sequences(entry, c)).values())
        except Exception:
            return set()
    out = set()
    cm = entry.get('chore_map') or {}
    if cm.get('base_obj_id') is not None:
        for ch in cm.get('chores') or []:
            out.add(int(cm['base_obj_id']) + int(ch['chore'] if isinstance(ch, dict) else ch))
    idle = entry.get('idle') or {}
    if idle.get('base_obj_id') is not None:
        b = int(idle['base_obj_id'])
        out.update(range(b, b + int(idle.get('frames', 1) or 1)))
    return out


def _seq_seed(entry):
    """Starting sequences for an older kind-1 entry: its idle poses as the
    rest, each chore_map pose as that chore's one frame."""
    out = {}
    idle = entry.get('idle') or {}
    if idle.get('poses'):
        out['rest'] = {'poses': list(idle['poses'])}
    for ch in (entry.get('chore_map') or {}).get('chores') or []:
        if isinstance(ch, dict):
            layers = [int(ch['anim'])] if 'anim' in ch else ch.get('layers', [ch['chore']])
            step = int(ch.get('frame', 0) or 0)
            out[str(int(ch['chore']))] = {'poses': ['+'.join(str(a) for a in layers)
                                                    + f':{step}']}
        else:
            out[str(int(ch))] = {'poses': [f'{int(ch)}:0']}
    return out


def _seq_facing_anim(seqs):
    """The anim whose facing a new entry's flip follows: the rest's, else the
    first chore's (a pose's base anim when the sequence is curated poses)."""
    order = sorted(seqs, key=lambda k: (k != 'rest', k))
    for k in order:
        sq = seqs[k]
        if sq.get('anim') is not None:
            return int(sq['anim'])
        if sq.get('poses'):
            return int(str(sq['poses'][0]).split(':')[0].split('+')[0])
    return None


def _seq_draft(room, actor, costume, sequences):
    """The full entry a save would write: the shipped entry (every other key
    kept, position, flip, gates, comments) with `sequences` replaced, its id
    block kept when the new frame count still fits there.  A new entry takes
    its position and flip the way _plant_plan does.  Returns (entry, note,
    error)."""
    import planted_sequences as ps
    seqs = _seq_clean(sequences)
    if not seqs:
        return None, None, 'no sequences'
    shipped = _aa_entry(room, actor, costume)
    if shipped is not None and any(k in shipped for k in _KIND0_KEYS):
        return None, None, ('this entry is the retired kind 0 '
                            '(cycles/gate/trigger_chore), which the build now '
                            'rejects — rewrite it as `sequences` by hand (the '
                            'room-36 dogs and meat show how, plan M7)')
    own = _seq_own_ids(shipped)
    if shipped is not None:
        # Keep every key but the old frame forms: position, flip, gates,
        # comments; an old entry's block start is the first candidate.
        entry = {k: v for k, v in json.loads(json.dumps(shipped)).items()
                 if k not in _OLD_FORM_KEYS}
        if entry.get('base_obj_id') is None and own:
            entry['base_obj_id'] = min(own - {int(shipped.get('presence_obj') or 0)}
                                       or own)
        entry['sequences'] = seqs
    else:
        plan = _plant_plan(costume, ['0:0'], room=room, actor=actor)
        if plan.get('error'):
            return None, None, plan['error']
        entry = {k: plan['entry'][k] for k in ('room', 'actor', 'costume', 'x', 'y',
                                                'mirror')}
        entry['room'], entry['actor'] = room, actor
        if not str(plan.get('mirror_why', '')).startswith('actor_config'):
            # The flip from the anims the sequences show, as SCUMM draws them
            # (only West is flipped).  _plant_plan's facing rule gives
            # ScummVM's _mirror, which is the opposite of a planted entry's
            # `mirror` for West: Otis (CO_013 anims 4/16) baked facing east.
            fa = _seq_facing_anim(seqs)
            if fa is not None:
                entry['mirror'] = bool(anim_frames.flip_for(
                    _costume(costume), fa, anim_frames.SCUMM_FLIP))
        entry['_why'] = 'curation GUI: planted chore sequences (M6)'
        if actor == _ego_actor():
            # Shown, and the ego sprite hidden, only while the ego wears this
            # costume here; build_crt infers that gate for NPCs, not the ego.
            entry['costume_gated'] = True
        if plan.get('presence_gated'):
            entry['presence_obj'] = plan['entry']['presence_obj']
        entry['base_obj_id'] = None
        entry['sequences'] = seqs
        _stamp_carts(entry)
    # frame count -> id block
    c = _costume(costume)
    probe = dict(entry, base_obj_id=entry.get('base_obj_id') or 0)
    try:
        resolved = ps.resolve_sequences(probe, c)
    except Exception as exc:
        return entry, None, str(exc)
    n = sum(0 if r['alias'] else r['frames'] for r in resolved)
    used = _synth_ids_in_use(room, exclude_ids=own)
    b = entry.get('base_obj_id')
    if b is not None and not any(o in used for o in range(int(b), int(b) + n)):
        note = f'keeps its id block {b}..{int(b) + n - 1}'
    else:
        b, note = _alloc_base_obj(room, n)
        if b is None:
            return entry, None, note
        # _alloc_base_obj counts this entry's own ids as taken too, so a grown
        # entry moves to a wholly fresh block (its old frames are dropped from
        # the sidecar by the bake: _bake_v2 keeps only ids it re-emits).
        note = 'new id block: ' + note
    entry['base_obj_id'] = int(b)
    return entry, note, None


def _seq_resolve(entry):
    """Per-sequence rows for the page: what the baker and the engine will do
    with the draft — the derived mode/tick next to any override."""
    import planted_sequences as ps
    c = _costume(entry['costume'])
    rows = ps.resolve_sequences(entry, c)
    plain = json.loads(json.dumps(entry))
    for sq in plain['sequences'].values():
        sq.pop('mode', None)
        sq.pop('tick', None)
    derived = {r['name']: r for r in ps.resolve_sequences(plain, c)}
    names = {v: k for k, v in ps.MODE_NAMES.items()}
    objs = ps.frame_objs(entry, rows)
    out = []
    for i, r in enumerate(rows):
        d = derived.get(r['name'], r)
        out.append({'name': r['name'], 'chore': r['chore'], 'alias': r['alias'],
                    'anim': r['anim'], 'steps': r['steps'], 'frames': r['frames'],
                    'tick': r['tick'], 'mode': names.get(r['mode'], r['mode']),
                    'derived_tick': d['tick'],
                    'derived_mode': names.get(d['mode'], d['mode']),
                    'overlay': r['overlay'], 'unify': r['unify'],
                    'dropped': r.get('dropped') or [],
                    'cycle': rc.anim_cycle_len(c, r['anim']) if r['anim'] is not None else None,
                    'objs': [] if r['alias'] else [objs[(i, k)] for k in range(r['frames'])]})
    return out


def _seq_req():
    b = request.get_json(force=True) if request.method == 'POST' else request.args
    return int(b['room']), int(b['actor']), int(b['costume']), b


@app.get('/api/planted_seq')
def api_planted_seq():
    """A planted row's sequence editor state: the shipped v2 sequences (or
    none), the chores the scripts post (costume_placements.chores_for), and
    the costume's anims with their loop flags."""
    import costume_placements as cp
    room, actor, cid, _b = _seq_req()
    shipped = _aa_entry(room, actor, cid)
    c = _costume(cid)
    out = {'room': room, 'actor': actor, 'costume': cid,
           'shipped': shipped,
           'v2': bool(shipped and 'sequences' in shipped),
           'sequences': (shipped or {}).get('sequences') or {},
           'chores': cp.chores_for(room, actor, STATE['game']),
           'anims': [{'anim': a, 'cycle': rc.anim_cycle_len(c, a),
                      'play_once': bool(rc.anim_play_once(c, a)),
                      # limbs the anim draws or hides: an anim whose limbs are
                      # a subset of the rest anim's can be an overlay (a talk
                      # head drawn over the rest pose, plan §6.2)
                      'limbs': sorted(i for i, l in enumerate(rc.decode_anim(c, a))
                                      if l.active),
                      # draws nothing on its own (CO_049's anims 4, 5, 7)
                      'empty': rc.render_limb_state(c, [(a, 0)]) is None}
                     for a in range(c.num_anim) if rc.anim_cycle_len(c, a) > 0]}
    try:
        out['spots'] = _actor_spots(room, actor, cid)
    except Exception:
        out['spots'] = []
    try:
        import costume_placements as _cp2
        # this room and actor first: the costume may face elsewhere in
        # another room (CO_049: W in room 87, S at the room-83 dock)
        sf = _cp2.scripted_facing(cid, STATE['game'], room=room, actor=actor) \
            or _cp2.scripted_facing(cid, STATE['game'])
        out['facing'] = sf['olddir'] if sf else None
    except Exception:
        out['facing'] = None
    if out['v2']:
        try:
            out['resolved'] = _seq_resolve(shipped)
        except Exception as exc:
            out['error'] = str(exc)
    elif shipped is not None and any(k in shipped for k in _KIND0_KEYS):
        out['error'] = ('a retired kind-0 entry (cycles/gate/trigger_chore): '
                        'the build rejects it; rewrite it as `sequences` (plan M7)')
    elif shipped is not None:
        out['sequences'] = _seq_seed(shipped)
        out['note'] = ('this entry uses the older idle/chore_map form; its picks '
                       'are loaded as sequences, and saving rewrites it as v2')
    return jsonify(out)


@app.get('/api/planted_targets')
def api_planted_targets():
    """The (room, actor) pairs a costume can be curated as a planted figure
    at: its shipped actor_animations entries first, then its placements."""
    import costume_placements as cp
    cid = int(request.args['costume'])
    out, seen = [], set()
    try:
        for e in json.loads(STATE['gp'].actor_animations.read_text()).get('animations', []):
            if e.get('costume') == cid and (e['room'], e['actor']) not in seen:
                seen.add((e['room'], e['actor']))
                out.append({'room': e['room'], 'actor': e['actor'], 'shipped': True,
                            'v2': 'sequences' in e})
    except Exception:
        pass
    for p in cp.for_costume(cid, STATE['game']):
        if p.get('actor') is None or (p['room'], p['actor']) in seen:
            continue
        seen.add((p['room'], p['actor']))
        out.append({'room': p['room'], 'actor': p['actor'], 'shipped': False,
                    'v2': False, 'source': p.get('source')})
    return jsonify(out)


@app.post('/api/planted_seq_resolve')
def api_planted_seq_resolve():
    room, actor, cid, b = _seq_req()
    entry, note, err = _seq_draft(room, actor, cid, b.get('sequences'))
    if err:
        return jsonify({'error': err, 'entry': entry}), 400
    try:
        rows = _seq_resolve(entry)
    except Exception as exc:
        return jsonify({'error': str(exc), 'entry': entry}), 400
    frames = sum(len(r['objs']) for r in rows)
    shipped = _aa_entry(room, actor, cid)
    return jsonify({'entry': entry, 'base_note': note, 'resolved': rows,
                    'frames': frames, 'og_bytes': 5 * frames,
                    'unchanged': shipped == entry})


@app.post('/api/planted_seq_strip')
def api_planted_seq_strip():
    """One sequence's frames exactly as the baker composites them
    (planted_sequences.frame_figure: the rest limbs, then the chore's), as an
    aligned strip — the motion preview of a planted chore."""
    import base64
    import io
    import planted_sequences as ps
    from PIL import Image
    room, actor, cid, b = _seq_req()
    entry, _note, err = _seq_draft(room, actor, cid, b.get('sequences'))
    if err:
        return jsonify({'error': err}), 400
    c = _costume(cid)
    try:
        rows = ps.resolve_sequences(entry, c)
    except Exception as exc:
        return jsonify({'error': str(exc)}), 400
    key = str(b.get('key'))
    sq = next((r for r in rows if r['name'] == key), None)
    if sq is None:
        return jsonify({'error': f'no sequence {key!r}'}), 400
    mirror = _entry_mirror(entry)[0]
    figs = [ps.frame_figure(c, spec, mirror) for spec in sq['specs']]
    # an AlwaysClip actor is drawn behind the room's z-planes, as the bake does
    import gen_actor_patches as gap
    import gen_object_patches as gop
    ro = gop.find_room_dir(room)
    occ = gap.entry_occ(entry, ro)
    if sq.get('clip_objects'):          # and behind those objects' z-planes
        _bg, W, H = gop.ega_indices_from_ppm(ro / 'BM.ppm')
        occ = gap.load_object_zplanes(ro, sq['clip_objects'], occ, (W, H))
    if sq.get('under_objects'):         # and out of those objects' rectangles
        _bg, W, H = gop.ega_indices_from_ppm(ro / 'BM.ppm')
        occ = gap.load_object_rects(ro, sq['under_objects'], occ, (W, H))
    if occ is not None:
        figs = [gap.zclip_figure(f, occ, int(entry['x']), int(entry['y']))
                if f is not None else None for f in figs]
    drawn = [f for f in figs if f is not None]
    if not drawn:
        return jsonify({'error': f'sequence {key} draws nothing'}), 400
    scale = int(b.get('scale', 3))
    minx = min(-f.ox for f in drawn); maxx = max(f.w - f.ox for f in drawn)
    miny = min(-f.oy for f in drawn); maxy = max(f.h - f.oy for f in drawn)
    cw, ch = (maxx - minx) * scale, (maxy - miny) * scale
    strip = Image.new('RGB', (cw * len(figs), ch), CHROMA)
    for i, fig in enumerate(figs):
        if fig is not None:
            strip.paste(rc.figure_to_rgb(fig, scale=scale, bg=CHROMA),
                        (i * cw + (-fig.ox - minx) * scale, (-fig.oy - miny) * scale))
    strip = _par(_dechroma(strip))
    buf = io.BytesIO()
    strip.save(buf, 'PNG')
    names = {v: k for k, v in ps.MODE_NAMES.items()}
    return jsonify({'url': 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode(),
                    'cell_w': cw, 'cell_h': strip.height, 'count': len(figs),
                    'tick': sq['tick'], 'mode': names.get(sq['mode'], sq['mode']),
                    'alias': sq['alias']})


def _seq_dry_bake(entry, previews=False):
    """Bake a draft entry in memory (gen_actor_patches --dry-run) and return
    its per-sequence stats — the real cost, retropixels and all.  `previews`:
    also each sequence's frames AS BAKED (C64 colours, over the room), as
    strips the page plays — see _baked_strips."""
    import tempfile
    gp = STATE['gp']
    env = dict(os.environ)
    env['PATH'] = env.get('PATH', '') + os.pathsep + str(
        gp.root / 'tools' / 'node_modules' / '.bin')
    env['SCUMM64_GAME'] = STATE['game']
    with tempfile.TemporaryDirectory() as td:
        ej, sj = Path(td) / 'entry.json', Path(td) / 'stats.json'
        ej.write_text(json.dumps(entry))
        proc = subprocess.run(
            [sys.executable, str(_TOOLS / 'graphics/gen_actor_patches.py'), '--animations',
             '--entry-json', str(ej), '--dry-run', '--json', str(sj)]
            + (['--preview', str(Path(td) / 'pv')] if previews else []),
            capture_output=True, text=True, env=env, cwd=str(gp.root), timeout=1800)
        stats = json.loads(sj.read_text()) if sj.exists() else []
        out = {'ok': proc.returncode == 0 and bool(stats),
               'stats': (stats[0]['sequences'] if stats else []),
               'stdout': proc.stdout[-3000:], 'stderr': proc.stderr[-2000:]}
        if previews and out['ok']:
            out['baked'] = _baked_strips(entry, Path(td) / 'pv')
    return out


def _baked_strips(entry, pv):
    """{sequence name: strip meta} from the bake's preview PNGs (the whole
    room, quantized, with that frame on it — what the screen shows once the
    frame is drawn), cropped to the figure's reach over every frame.  The
    motion preview otherwise shows costume colours on nothing, which is not
    what a planted figure looks like."""
    import base64
    import io
    import planted_sequences as ps
    from PIL import Image
    c = _costume(int(entry['costume']))
    seqs = ps.resolve_sequences(entry, c)
    mirror = _entry_mirror(entry)[0]
    X, Y = int(entry['x']), int(entry['y'])
    box = None
    for sq in seqs:
        for spec in (sq['specs'] or []):
            f = ps.frame_figure(c, spec, mirror)
            if f is None:
                continue
            b = (X - f.ox, Y - f.oy, X - f.ox + f.w, Y - f.oy + f.h)
            box = b if box is None else (min(box[0], b[0]), min(box[1], b[1]),
                                         max(box[2], b[2]), max(box[3], b[3]))
    if box is None:
        return {}
    room = entry['room']
    out = {}
    for sq in seqs:
        if sq['alias']:
            continue
        files = [pv / f"room{room}_{sq['name']}_f{k}.png" for k in range(sq['frames'])]
        if not all(f.exists() for f in files):
            continue
        frames = []
        for f in files:
            im = Image.open(f).convert('RGB')
            pad = 16                     # some room around her for context
            frames.append(im.crop((max(0, box[0] - pad), max(0, box[1] - pad),
                                   min(im.width, box[2] + pad), min(im.height, box[3] + pad))))
        scale = 3
        cw, ch = frames[0].width * scale, frames[0].height * scale
        strip = Image.new('RGB', (cw * len(frames), ch))
        for i, fr in enumerate(frames):
            strip.paste(fr.resize((cw, ch), Image.NEAREST), (i * cw, 0))
        strip = _par(strip)
        buf = io.BytesIO()
        strip.save(buf, 'PNG')
        out[sq['name']] = {'url': 'data:image/png;base64,'
                                  + base64.b64encode(buf.getvalue()).decode(),
                           'cell_w': strip.width // len(frames), 'cell_h': strip.height,
                           'count': len(frames), 'tick': sq['tick']}
    return out


@app.post('/api/planted_seq_price')
def api_planted_seq_price():
    room, actor, cid, b = _seq_req()
    entry, note, err = _seq_draft(room, actor, cid, b.get('sequences'))
    if err:
        return jsonify({'error': err}), 400
    out = _seq_dry_bake(entry, previews=True)
    out['frames'] = sum(len(s.get('objs') or []) for s in out['stats'])
    out['og_bytes'] = 5 * out['frames']
    out['total_bytes'] = sum(s.get('bytes', 0) for s in out['stats'])
    return jsonify(out)


def _aa_dump(entry):
    """An entry as actor_animations.json holds GUI-written entries: indent 1
    under the array's two-space indent (the troll's M3 text)."""
    body = json.dumps(entry, indent=1, ensure_ascii=False)
    return '\n'.join(('' if i == 0 else '  ') + ln
                     for i, ln in enumerate(body.splitlines()))


@app.post('/api/planted_seq_save')
def api_planted_seq_save():
    """Write the draft entry in place (text splice: every other entry, and
    this one's position in the file, stay byte-identical) and re-bake it
    alone.  An unchanged draft writes nothing and bakes nothing."""
    room, actor, cid, b = _seq_req()
    entry, note, err = _seq_draft(room, actor, cid, b.get('sequences'))
    if err:
        return jsonify({'error': err}), 400
    shipped = _aa_entry(room, actor, cid)
    if shipped == entry:
        return jsonify({'ok': True, 'unchanged': True, 'entry': entry})
    if shipped is not None and 'sequences' not in shipped \
            and str(entry.get('_why', '')).startswith('curation GUI'):
        # converting an older idle/chore_map entry: its note described that form
        entry['_why'] = 'curation GUI: planted chore sequences (M6)'
        if actor == _ego_actor():
            # Shown, and the ego sprite hidden, only while the ego wears this
            # costume here; build_crt infers that gate for NPCs, not the ego.
            entry['costume_gated'] = True
    gp = STATE['gp']
    raw = gp.actor_animations.read_text()
    spans = _aa_spans(raw, room, actor, cid)
    if len(spans) > 1:
        return jsonify({'error': f'{len(spans)} entries for room {room} actor '
                                 f'{actor} CO_{cid:03d} — merge them by hand first'}), 400
    if spans:
        start, end = spans[0]
        raw = raw[:start] + _aa_dump(entry) + raw[end:]
    else:
        close = raw.rstrip().rfind(']')
        head = raw[:close].rstrip()
        raw = head + ('' if head.endswith('[') else ',') + '\n  ' + _aa_dump(entry) + '\n ]\n}\n'
    json.loads(raw)                                   # never write a broken file
    out = {'entry': entry, 'base_note': note}
    out['purged'] = sorted(_seq_own_ids(shipped) - _seq_own_ids(entry))
    out.update(_write_and_bake(raw, room, actor, purge=set(out['purged'])))
    rebuild()
    return jsonify(out)


@app.get('/api/costumes')
def api_costumes():
    """Every costume .dmp the game ships — the picker for a manual planted row."""
    out = []
    for p in STATE['gp'].costume_files():
        out.append({'costume': anim_frames.costume_number(p),
                    'name': p.stem, 'path': str(p)})
    seen, uniq = set(), []
    for e in out:
        if e['costume'] in seen:
            continue
        seen.add(e['costume'])
        uniq.append(e)
    return jsonify(sorted(uniq, key=lambda e: e['costume']))


def _freemap():
    """(leftover_bytes, path, mtime) from the freemap the BUILD writes.

    build_crt writes it beside the output cart (`<cart>.freemap.json`,
    build_crt.py:3632). The GUI used to read `src/scumm64game.freemap.json`, a
    legacy path left behind by the multigame move — that copy was three weeks
    stale and 9 KB out, which is exactly the kind of number a budget tool must
    not quietly show.

    Which cart: `--cart <id>` (an id from game.json carts[]), else carts[0].
    Every MI1 cart has its own pool and its own sidecar (cart1 / cart2 /
    cart3.freemap.json), so curating a part-2 room against cart 1's meter
    reads the wrong budget."""
    name = STATE.get('cart')               # --cart cart2: meter another cart
    if not name:
        try:
            cart = STATE['gp'].manifest()['carts'][0]
            name = cart.get('id', 'cart1')
        except Exception:
            name = 'cart1'
    for p in (STATE['gp'].root / 'build' / STATE['game'] / f'{name}.freemap.json',
              STATE['gp'].root / 'build' / STATE['game'] / 'cart1.freemap.json'):
        if p.exists():
            d = json.loads(p.read_text())
            total = sum(g[2] for g in d.get('leftover') or [])
            return total, str(p), p.stat().st_mtime, d
    return None, None, None, None


@app.get('/api/freemap')
def api_freemap():
    """The cart's measured free space, so the meter is grounded in the real
    packer bookkeeping rather than only the pinned DEFAULT_BUDGET."""
    total, path, mtime, d = _freemap()
    if total is None:
        return jsonify({'error': 'no freemap sidecar; build the cart first'}), 404
    return jsonify({'leftover_bytes': total, 'path': path, 'mtime': mtime,
                    'gaps': len(d.get('leftover') or []),
                    'pinned_default': gac.DEFAULT_BUDGET})


ANIM_BUDGET_COLUMNS = ('costume', 'ega_raw_bytes', 'num_anims',
                       'c64_distinct_frames', 'c64_sprite_bytes')


def _seed_missing_inputs(gp):
    """Create, with no entries, the inputs the catalog cannot be mined without,
    so a game nobody has curated yet opens instead of crashing.  An empty
    actor_config builds the same cart as an absent one (empty NPC pool).

    Not for a file the game's provenance.json claims: there, missing means
    `make derived` has not run (or the checkout is incomplete), and an empty
    stand-in would quietly drop every NPC."""
    empty = {
        gp.actor_config: json.dumps(
            {'version': 1,
             '_comment': 'Empty: created by tools/curation/curate.py because the game had '
                         'none. tools/graphics/gen_actor_config.py mines the real one.',
             'rooms': {}, 'render_classes': {'costumes': {}}}, indent=1) + '\n',
        gp.anim_budget_csv: ','.join(ANIM_BUDGET_COLUMNS) + '\n',
        # The planted editor splices its entries into this file's list.
        gp.actor_animations: '{\n "animations": [\n ]\n}\n',
    }
    claimed = set()
    prov = gp.base / 'provenance.json'
    if prov.exists():
        def walk(node):
            if isinstance(node, dict):
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)
            elif isinstance(node, str):
                claimed.add(node)
        walk(json.loads(prov.read_text()))
    for path, text in empty.items():
        if path.exists():
            continue
        if path.name in claimed:
            sys.exit(f'{path} is missing, and {prov.name} lists it as part of '
                     f'this game: run `make GAME={gp.game} derived` from src/ '
                     f'(or restore it from git) first.')
        path.write_text(text)
        print(f'  created {path} (no entries)')


def main():
    ap = argparse.ArgumentParser(description='SCUMM64 animation curation GUI')
    add_game_arg(ap)
    ap.add_argument('--port', type=int, default=5064)
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--budget-bytes', type=int, default=gac.DEFAULT_BUDGET)
    add_cart_arg(ap)        # which cart's freemap grounds the meter (default carts[0])
    args = ap.parse_args()
    curate_games.run_guarded(lambda: _start(args), args.game)


def _start(args):
    STATE['game'] = args.game
    STATE['gp'] = GamePaths(args.game)
    STATE['cart'] = args.cart
    curate_bg.init(args.game)
    STATE['budget'] = args.budget_bytes
    # Ground the meter in the LIVE freemap the last build wrote, not the pinned
    # constant, unless the user passed one explicitly. The pin drifts every
    # time the cart grows or the pool layout changes (80,839 -> 55,571 in a day
    # across Phase 4 + the frame directory).
    if args.budget_bytes == gac.DEFAULT_BUDGET:
        live, path, _mt, _d = _freemap()
        if live:
            STATE['budget'] = live
            if live != gac.DEFAULT_BUDGET:
                print(f'  budget from live freemap: {live} B '
                      f'(pinned default says {gac.DEFAULT_BUDGET}) — {path}')
        else:
            print(f'  !! no freemap sidecar for cart {args.cart or "carts[0]"}; '
                  f'build it first (meter falls back to the pinned default)')

    _seed_missing_inputs(STATE['gp'])
    print(f'mining {args.game} …')
    rebuild()
    t = totals()
    print(f"  {t['rows']} rows, {t['included']} included, "
          f"{t['total']} B of {t['budget']} B pool used")
    print(f'  overrides -> {STATE["gp"].animation_overrides}')
    print(f'\n  open  http://{args.host}:{args.port}\n')
    app.run(host=args.host, port=args.port, debug=False, threaded=True)


if __name__ == '__main__':
    main()
