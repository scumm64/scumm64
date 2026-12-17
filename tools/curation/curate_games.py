"""Game switcher shared by the curation GUIs (curate.py, music_curate.py).

Each GUI serves one game, fixed when it starts: several modules it imports
bind the game at import time (gen_actor_config/_GP, gen_actor_patches/_GP,
tools/build/build_crt.py), so the game cannot change inside a running process.  A
switch therefore restarts the server on the same host/port with the new
--game and $SCUMM64_GAME (os.execve).  Every fd above stderr is closed first:
werkzeug marks its listening socket inheritable, and an inherited one keeps
the port busy for the new server.  The page polls /api/games until the new
game answers, then reloads.

If the new game fails to start, the restarted process starts the previous
game again and reports the error through /api/games (`error`), which the
dropdown shows.

    install(app, STATE_GAME_GETTER)        # routes /api/games, /api/switch-game,
                                           # /curate_games.js
    run_guarded(start_fn, game)            # in main(): fallback on failure
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import json
import os
import sys
import threading
import time
from pathlib import Path

from flask import jsonify, request, send_from_directory

_TOOLS = TOOLS
_REPO = _TOOLS.parent

_ENV_FALLBACK = 'SCUMM64_CURATE_FALLBACK'     # game to return to if this one fails
_ENV_ERROR = 'SCUMM64_CURATE_SWITCH_ERROR'    # message for the page after a fallback


def available_games(usable=None):
    """[{id, title, why_not}] for every data/<id>/game.json, by id.
    `usable(game_id)` returns None when this tool can open the game, else a
    short reason (the dropdown shows such a game greyed out)."""
    out = []
    for gj in sorted((_REPO / 'data').glob('*/game.json')):
        try:
            title = json.loads(gj.read_text()).get('title') or gj.parent.name
        except (OSError, ValueError):
            continue
        why = None
        if usable is not None:
            try:
                why = usable(gj.parent.name)
            except Exception as e:          # noqa: BLE001 — report, don't crash the list
                why = f'{type(e).__name__}: {e}'
        out.append({'id': gj.parent.name, 'title': title, 'why_not': why})
    return out


def _restart(game, fallback, error=None):
    """Replace this process with the same tool serving `game`.  Arguments
    that only make sense for one game (--game, --cart, --budget-bytes) are
    dropped; host/port and the rest are kept."""
    argv, skip = [], False
    for a in sys.argv[1:]:
        if skip:
            skip = False
            continue
        name = a.split('=', 1)[0]
        if name in ('--game', '--cart', '--budget-bytes'):
            skip = '=' not in a
            continue
        argv.append(a)
    env = dict(os.environ)
    env['SCUMM64_GAME'] = game
    if fallback:
        env[_ENV_FALLBACK] = fallback
    else:
        env.pop(_ENV_FALLBACK, None)
    if error:
        env[_ENV_ERROR] = error
    else:
        env.pop(_ENV_ERROR, None)
    # werkzeug marks its listening socket inheritable (for its own reloader),
    # so it would survive the exec and keep the port busy for the new server.
    env.pop('WERKZEUG_SERVER_FD', None)
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        maxfd = os.sysconf('SC_OPEN_MAX')
    except (ValueError, OSError):
        maxfd = 4096
    os.closerange(3, maxfd)
    os.execve(sys.executable,
              [sys.executable, os.path.abspath(sys.argv[0]), '--game', game] + argv,
              env)


def install(app, current_game, usable=None):
    """Add the switcher routes to a Flask app.  `current_game()` returns the
    game this process serves; `usable` as in available_games()."""

    @app.get('/api/games')
    def _api_games():
        return jsonify({'current': current_game(), 'games': available_games(usable),
                        'error': os.environ.get(_ENV_ERROR) or None})

    @app.post('/api/switch-game')
    def _api_switch_game():
        game = (request.get_json(silent=True) or {}).get('game')
        games = {g['id']: g for g in available_games(usable)}
        if game not in games:
            return jsonify({'error': f'unknown game {game!r}'}), 400
        if games[game]['why_not']:
            return jsonify({'error': f"{game}: {games[game]['why_not']}"}), 400
        if game == current_game():
            os.environ.pop(_ENV_ERROR, None)     # re-picking it clears an old error
            return jsonify({'ok': True, 'current': game})
        prev = current_game()
        # Answer first, restart a moment later so the response gets out.
        threading.Thread(target=lambda: (time.sleep(0.3), _restart(game, prev)),
                         daemon=True).start()
        return jsonify({'ok': True, 'switching_to': game})

    @app.get('/curate_games.js')
    def _games_js():
        r = send_from_directory(_TOOLS / 'curation', 'curate_games.js')
        r.headers['Cache-Control'] = 'no-store'
        return r


def run_guarded(start, game):
    """Run the tool's start-up `start()` (mining, loading, app.run).  When
    this process came from a switch and the new game fails before serving,
    go back to the game it was switched from, with the error for the page."""
    fallback = os.environ.pop(_ENV_FALLBACK, None)
    try:
        start()
    except (Exception, SystemExit) as e:   # noqa: BLE001 — any start-up failure
        if not fallback or fallback == game:
            raise
        msg = f'{game} could not start: {type(e).__name__}: {e}'.strip()
        print(f'\n  !! {msg}\n  !! back to {fallback}\n', flush=True)
        _restart(fallback, None, msg[:600])
