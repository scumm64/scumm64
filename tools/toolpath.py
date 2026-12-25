"""Where the tools are: puts every tools/ folder on sys.path, and names the
two directories tools compute paths from.

    TOOLS  the tools/ directory
    ROOT   the repository root

A tool starts with

    import sys, pathlib
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))  # tools/
    from toolpath import TOOLS, ROOT  # noqa: E402

after which `import game_paths` (lib/), `import render_costume` (graphics/)
and the rest work from any folder.  A module name is unique across tools/.
"""
import shutil
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent

# The folders, as in tools/README.md.  convert/ also holds the scumm2mi64
# package; its modules are imported as scumm2mi64.<name>.
FOLDERS = ('lib', 'unpack', 'convert', 'build', 'graphics', 'audio', 'curation',
           'checks', 'emulator', 'perf', 'games', 'third_party')
SEARCH = [TOOLS / d for d in FOLDERS] + [TOOLS]

for _p in reversed(SEARCH):
    if str(_p) not in sys.path:
        sys.path.insert(1, str(_p))


# descumm (ScummVM tools): wherever PATH has it (Homebrew: /opt/homebrew/bin),
# else Debian's /usr/games, which is not on a non-login PATH.
DESCUMM = shutil.which("descumm") or "/usr/games/descumm"


def tool(*parts):
    """Path of a file under tools/: tool('graphics', 'gen_object_patches.py')."""
    return TOOLS.joinpath(*parts)
