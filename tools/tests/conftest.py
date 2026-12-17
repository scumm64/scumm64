"""pytest configuration: the converter fixtures."""
import sys
from pathlib import Path

# Insert tools/ into sys.path so convert_scripts can be imported as a module
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import toolpath  # noqa: E402,F401  (every tools/ folder on sys.path)

import pytest
import convert_scripts


# ---------------------------------------------------------------------------
# Converter test fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def conv():
    """Fresh ScriptConverter with default settings."""
    return convert_scripts.ScriptConverter()


@pytest.fixture
def conv_half():
    """ScriptConverter with x_scale=0.5 (typical C64 room)."""
    return convert_scripts.ScriptConverter(x_scale=0.5)
