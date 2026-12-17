#!/usr/bin/env python3
"""Check the active game's reserved-global placement (game.json
"global_space") against its own script usage; --propose lists free slots.
See tools/convert/scumm2mi64/global_space.py.  Game: --game or $SCUMM64_GAME."""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import os
import sys
from pathlib import Path

sys.path.insert(0, str(TOOLS))
if '--game' in sys.argv:
    i = sys.argv.index('--game')
    os.environ['SCUMM64_GAME'] = os.environ['MI64_GAME'] = sys.argv[i + 1]
    del sys.argv[i:i + 2]
from scumm2mi64.global_space import main  # noqa: E402

main()
