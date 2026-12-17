"""SCUMM64 SCUMM script converter package."""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

from .opcodes import *
from .opcodes import bit_to_var_and_bit

from .util import (
    ScriptConverter, adjust_message_ids,
    _var_literal, _var_global_id, _var_local_id, _var_bit_id,
    _emit_var_load, _emit_var_store, _emit_var_store_check,
    _eval_constant_expression, _global_remap,
)

from .oc import convert_oc_binary

from .ls import (
    convert_script_binary, scan_called_scripts_binary,
    scan_script_meta_binary,
    _scan_bytecode_for_start_scripts, _scan_oc_called_scripts,
)
