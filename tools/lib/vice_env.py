"""Which X display the tools open VICE (and xdotool/import) on.

$DISPLAY when the caller has one, else $SCUMM64_DISPLAY (for sessions with no
display of their own, e.g. a headless Xvfb or an agent's shell), else none:
the tool stops and says so instead of guessing a display number.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import os
import sys


def display():
    """$DISPLAY, else $SCUMM64_DISPLAY, else None."""
    return os.environ.get("DISPLAY") or os.environ.get("SCUMM64_DISPLAY") or None


def require_display(tool="vice"):
    d = display()
    if not d:
        sys.exit(f"[{tool}] no X display: set DISPLAY, or SCUMM64_DISPLAY for a "
                 f"session without one (e.g. SCUMM64_DISPLAY=:1 for an Xvfb on :1)")
    return d


def display_env(tool="vice", base=None):
    """A copy of `base` (default os.environ) with DISPLAY set."""
    return dict(os.environ if base is None else base, DISPLAY=require_display(tool))
