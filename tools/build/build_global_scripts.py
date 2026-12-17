#!/usr/bin/env python3
"""Build global script ROM banks for SCUMM64.

Scans SCUMM data directories for SC_xxx.dmp (global script) files,
converts each to MI64 bytecode using the same binary converter as room
scripts, and packs them into 8KB ROM bank images with an index table.

ROM bank layout:
  Bank 34 ROML: index table (1280 bytes) + script data
  Bank 34 ROMH: script data (overflow)
  Bank 35+:     additional script data as needed

Index table (1280 bytes at start of Bank 34 ROML):
  256 entries × 5 bytes each: [bank, offset_lo, offset_hi, msg_off_lo, msg_off_hi]
  bank == 0 means script not present.
  offset is relative to $8000 (ROML) or $A000 (ROMH) within that bank.
  msg_off is the offset from script start to the inline message table.
  msg_off == 0 means no messages.

Inline message table format (appended after bytecode):
  [num_msgs: 1 byte]
  [str_off_0: 2 bytes] [str_off_1: 2 bytes] ... [str_off_{N-1}: 2 bytes]
  [string_0\0] [string_1\0] ...
  strings_base = msg_table_addr + 1 + num_msgs * 2
  String N address = strings_base + str_off_N

Output:
  data/global_scripts/global_scripts.bin   — concatenated bank data
  data/global_scripts/index.json           — human-readable index
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import os
import struct
import sys
from pathlib import Path

# Add tools dir and tools/convert/re dir to path
TOOLS_DIR = TOOLS
sys.path.insert(0, str(TOOLS_DIR))
sys.path.insert(0, str(TOOLS_DIR / 'convert/re'))

from convert_scripts import ScriptConverter, convert_script_binary

CHIP_SIZE = 8192       # 8KB per CHIP
# Largest global script: two EF banks, message table spilling into the second
# (conv_fetch_global.s).  $8000 + 32 KB - 1 = $FFFF keeps the fetch's 16-bit
# address math from wrapping.
MAX_SCRIPT_SIZE = 4 * CHIP_SIZE
INDEX_ENTRIES = 256    # Max script number (0-255)
INDEX_ENTRY_SIZE = 5   # bank, offset_lo, offset_hi, msg_off_lo, msg_off_hi
INDEX_SIZE = INDEX_ENTRIES * INDEX_ENTRY_SIZE  # 1280 bytes
# Starting EasyFlash bank for global scripts — from the active game's
# game.json (single source of truth shared with build_crt.py).
from game_paths import GamePaths as _GamePaths
FIRST_BANK = _GamePaths().manifest()['gscript_first_bank']
MSG_BUFFER_SIZE = 164  # Max message length (must match C side)


def find_global_scripts(data_dirs):
    """Find all SC_xxx.dmp files across data directories.
    Returns dict: script_num -> file_path (deduped, first occurrence wins).
    """
    scripts = {}
    for data_dir in data_dirs:
        data_path = Path(data_dir)
        if not data_path.exists():
            print(f"Warning: {data_dir} not found, skipping")
            continue
        # SC files are in LF_xxx directories (alongside room data)
        for sc_file in sorted(data_path.glob('LE/LF_*/SC_*.dmp')):
            # Extract script number from filename: SC_025.dmp -> 25
            stem = sc_file.stem  # "SC_025"
            try:
                script_num = int(stem.split('_')[1])
            except (IndexError, ValueError):
                print(f"Warning: can't parse script number from {sc_file.name}")
                continue
            if script_num not in scripts:
                scripts[script_num] = sc_file
    return scripts


def _gate_open(entry, active_flags):
    """A patch entry applies when its optional "when" flag is active and its
    optional "unless" flag is not (e.g. a cart-1 seam patch that must stay
    out of the cart-2 boot blob: "unless": "cart2_boot")."""
    when, unless = entry.get('when'), entry.get('unless')
    if when and not active_flags.get(when):
        return False
    if isinstance(unless, list):
        return not any(active_flags.get(u) for u in unless)
    return not (unless and active_flags.get(unless))


def _source_patch_replacement(num, body):
    """The stack's source patches for SC_<num>.dmp, applied to a scumm_hex
    replacement of that script.  A replacement is built from the original
    bytes (Zak's SC_002 = the intro plus a cart-trip probe, from
    tools/games/zak_seams.py), so a find/replace patch written against the
    original file still finds its bytes there; without this the converter
    never saw it while `recipe.py check` reported it as applying.  A variant
    that does not carry the patched code (a boot stub) skips it; any other
    hit count is an error, as for a file.  Whole-file patches cannot apply
    to a replacement and stop the build."""
    import fnmatch
    from source_patches import _entries
    rel = f'SC_{num:03d}.dmp'
    for p in _entries():
        if not fnmatch.fnmatchcase(rel, p['file'].rsplit('/', 1)[-1]):
            continue
        if 'file_hex' in p:
            raise SystemExit(f"source_patches: {p['file']} is a whole-file "
                             f"patch, but SC_{num:03d} is a scumm_hex "
                             f"replacement in patches.json")
        find, repl = bytes.fromhex(p['find_hex']), bytes.fromhex(p['replace_hex'])
        n = body.count(find)
        if n == 0:
            print(f"  SC_{num:03d}: source patch not in this replacement "
                  f"variant, skipped ({p['desc'][:50]}...)")
            continue
        if n != p['count']:
            raise SystemExit(f"source_patches: SC_{num:03d} replacement: "
                             f"expected {p['count']} hit(s), found {n}")
        body = body.replace(find, repl)
        print(f"  SC_{num:03d}: source patch applied to the replacement "
              f"({p['desc'][:50]}...)")
    return body


def _load_patches(patches_path, active_flags=None):
    """Load the per-game patch config (data/<game>/patches.json).

    Returns (replacements, patches, appends, adopt):
      replacements: {script_num: (bytecode_bytes, messages)} — hand-authored
        SCUMM64 bodies substituted for the script's conversion wholesale.
      patches: post-conversion byte-patches [{script, find_hex, count, desc}]
        already filtered by their optional "when" flag (e.g. skip_intro).
      appends: post-conversion bytecode-append-and-repoint specs (the global
        analogue of regenerate_scripts.sh's room-83 seam patch), already
        filtered by their optional "when" flag (e.g. cart2_boot). See
        _apply_appends for the spec format.
      adopt: room-local scripts hoisted into the global blob, already
        filtered by their optional "when" flag.  Each entry is
        {"as": <free global num>, "from_room": <room>, "local_script":
        <LS num>, ...}; see adopted_script_paths().

    This is the global-script analogue of regenerate_scripts.sh's per-room
    scripts.json byte-patch blocks: ALL game-specific knowledge lives in the
    JSON, none in this tool.
    """
    import json
    active_flags = active_flags or {}
    with open(patches_path) as f:
        cfg = json.load(f)
    replacements = {}
    for num_str, value in cfg.get('global_script_replacements', {}).items():
        # A value is one entry, or a list of "when"-gated variants of the
        # same script (e.g. one boot stub per dev cart).  At most one may be
        # active for a given blob.
        active = [e for e in (value if isinstance(value, list) else [value])
                  if _gate_open(e, active_flags)]
        if not active:
            continue
        if len(active) > 1:
            raise SystemExit(
                f'global_script_replacements[{num_str}]: {len(active)} '
                f'variants active at once (when = '
                f'{[e.get("when") for e in active]})')
        entry = active[0]
        if 'scumm_hex' in entry:
            # Original-dialect SCUMM bytes: converted by the normal path
            # (prologue, boot seeds, x-scaling, remaps) instead of shipping
            # hand-assembled MI64 bytecode — see convert_global_script.
            body = _source_patch_replacement(int(num_str),
                                             bytes.fromhex(entry['scumm_hex']))
            replacements[int(num_str)] = ('scumm', body)
            _SCUMM_REPLACEMENTS[int(num_str)] = body
        else:
            replacements[int(num_str)] = (bytes.fromhex(entry['hex']),
                                          entry.get('messages', []))
    patches = []
    for p in cfg.get('global_script_patches', []):
        if not _gate_open(p, active_flags):
            continue
        patches.append(p)
    appends = []
    for a in cfg.get('global_script_appends', []):
        if not _gate_open(a, active_flags):
            continue
        appends.append(a)
    adopt = []
    for a in cfg.get('global_script_adopt', []):
        if not _gate_open(a, active_flags):
            continue
        adopt.append(a)
    return replacements, patches, appends, adopt


def adopted_script_paths(adopt, data_dirs):
    """Resolve "global_script_adopt" entries to {global_num: LS_*.dmp path}.

    A room-local script (LS_2xx, room-scoped) is hoisted into the global blob
    under a free global number so its room's bundle fits the 16KB one-bank cap.
    The conversion path needs no special case: convert_script_binary() already
    dispatches on the .dmp magic ('LS' skips the 1-byte script number, 'SC'
    does not), so an adopted LS converts exactly like a native SC.

    Game knowledge stays in patches.json — this helper is a pure path resolver.
    """
    resolved = {}
    for a in adopt:
        num = a['as']
        room = a['from_room']
        ls_num = a['local_script']
        rel = f'LE/LF_{room:03d}/RO/scripts/LS_{ls_num:03d}.dmp'
        for data_dir in data_dirs:
            cand = Path(data_dir) / rel
            if cand.exists():
                resolved[num] = cand
                break
        else:
            raise SystemExit(
                f"global_script_adopt: LS_{ls_num} of room {room} not found "
                f"as {rel} under any of {list(data_dirs)}")
    return resolved


def _apply_patches(script_num, bytecode, patches):
    """NOP-fill every occurrence of each patch's find_hex pattern in this
    script's converted bytecode. Exact-count asserted so a converter change
    that shifts the emitted bytes fails the build loudly instead of silently
    shipping an unpatched script (same discipline as regenerate_scripts.sh)."""
    mine = [p for p in patches if p['script'] == script_num]
    if not mine:
        return bytecode
    bc = bytearray(bytecode)
    for p in mine:
        pat = bytes.fromhex(p['find_hex'])
        hits = [i for i in range(len(bc) - len(pat) + 1)
                if bc[i:i+len(pat)] == pat]
        assert len(hits) == p['count'], (
            f"patch on SC_{script_num:03d} ({p['desc'][:60]}...): expected "
            f"{p['count']} hit(s) of {p['find_hex']}, found {len(hits)} at "
            f"{hits} — re-derive the pattern")
        for i in hits:
            bc[i:i+len(pat)] = b'\x00' * len(pat)   # OP_NOP fill
        print(f"  SC_{script_num:03d}: NOPed {len(hits)}x {p['find_hex']} "
              f"({str(p['desc'])[:70]})")
    return bytes(bc)


def _apply_appends(script_num, bytecode, messages, appends):
    """Append hand-authored bytecode + messages to a global script and repoint
    an anchor site to it — the global-script analogue of regenerate_scripts.sh's
    room-83 seam patch (append handshake, JMP the tail to it).

    Spec (patches.json "global_script_appends", per entry):
      script     : SC number this applies to
      anchor_hex : hex of the bytes to repoint (>= 3 bytes; e.g. a load_room);
                   its first 3 bytes become JMP<seam>, the rest OP_NOP.
      count      : exact number of anchor occurrences expected (asserted)
      messages   : strings appended to the script's inline message table
      code       : the appended body as a list of tokens, each either
                     - an int 0..255 (literal byte), or
                     - {"jr": N}  -> 2 bytes: (seam+N) lo,hi  (script-relative
                       jump target into the appended block), or
                     - {"msg": K} -> 1 byte: base_msg+K  (id of the K-th
                       appended message; PRINT/etc. reference it directly —
                       global-script msg ids are not converter-adjusted), or
                     - {"after_anchor": 1} -> 2 bytes: the address just past
                       the anchor (the block falls back into the script), or
                     - {"to_hex": H} -> 2 bytes: the address of the one
                       occurrence of hex H in the script as converted (a jump
                       back into the original body, e.g. resuming a script
                       part-way; asserted unique, never a hardcoded offset).
      when/unless/desc : optional flag gates (_gate_open) / comment.

    All game knowledge stays in the JSON; this executor is generic. Offsets in
    `code` are relative to the appended block's start, so the JSON is stable
    across converter changes that shift the script's size — only `anchor_hex`
    must stay findable.
    """
    mine = [a for a in appends if a['script'] == script_num]
    if not mine:
        return bytecode, messages
    bc = bytearray(bytecode)
    msgs = list(messages)
    for a in mine:
        anchor = bytes.fromhex(a['anchor_hex'])
        assert len(anchor) >= 3, (
            f"append on SC_{script_num:03d}: anchor_hex must be >= 3 bytes "
            f"(need room for a JMP), got {len(anchor)}")
        hits = [i for i in range(len(bc) - len(anchor) + 1)
                if bc[i:i+len(anchor)] == anchor]
        assert len(hits) == a['count'], (
            f"append on SC_{script_num:03d} ({str(a.get('desc',''))[:60]}): "
            f"expected {a['count']} hit(s) of {a['anchor_hex']}, found "
            f"{len(hits)} at {hits} — re-derive the anchor")

        base_msg = len(msgs)
        msgs.extend(a.get('messages', []))
        if base_msg + len(a.get('messages', [])) > 255:
            raise AssertionError(
                f"append on SC_{script_num:03d}: message table would exceed "
                "255 (1-byte msg-id limit)")

        seam = len(bc)
        body = bytearray()
        for tok in a['code']:
            if isinstance(tok, int):
                body.append(tok & 0xFF)
            elif 'jr' in tok:
                tgt = seam + tok['jr']
                body.append(tgt & 0xFF)
                body.append((tgt >> 8) & 0xFF)
            elif 'msg' in tok:
                body.append(base_msg + tok['msg'])
            elif 'after_anchor' in tok:
                assert len(hits) == 1, "after_anchor needs a single anchor"
                tgt = hits[0] + len(anchor)
                body.append(tgt & 0xFF)
                body.append((tgt >> 8) & 0xFF)
            elif 'to_hex' in tok:
                pat = bytes.fromhex(tok['to_hex'])
                at = [i for i in range(seam - len(pat) + 1)
                      if bc[i:i+len(pat)] == pat]
                assert len(at) == 1, (
                    f"append on SC_{script_num:03d}: to_hex {tok['to_hex']} "
                    f"found {len(at)} time(s) at {at}, expected exactly 1")
                body.append(at[0] & 0xFF)
                body.append((at[0] >> 8) & 0xFF)
            else:
                raise AssertionError(f"append: bad code token {tok!r}")
        bc.extend(body)

        for i in hits:
            bc[i]   = 0x18                 # OP_JMP
            bc[i+1] = seam & 0xFF
            bc[i+2] = (seam >> 8) & 0xFF
            for j in range(i + 3, i + len(anchor)):
                bc[j] = 0x00               # OP_NOP fill to the anchor's end
        print(f"  SC_{script_num:03d}: appended {len(body)} B at 0x{seam:04x} "
              f"(+{len(a.get('messages', []))} msgs), repointed "
              f"{len(hits)}x {a['anchor_hex']} ({str(a.get('desc',''))[:50]})")
    return bytes(bc), msgs


from scumm2mi64.util import wait_markers  # noqa: E402
from scumm2mi64.opcodes import (  # noqa: E402
    NO_PROLOGUE_SCRIPTS as _NO_PROLOGUE_SCRIPTS,
    NO_PROLOGUE_SCRIPT_ARGC as _NO_PROLOGUE_ARGC,
    SCRIPT_ARGS_FLAG as _SCRIPT_ARGS_FLAG,
    ARG_BASE,
)


def _emit_gated_arg_prologue(conv, script_num):
    """Prologue for a prologue-free global script (see opcodes.py
    NO_PROLOGUE_SCRIPT_ARGC).  Copies Global[20..] -> Local[0..] ONLY when a
    startScript call site set SCRIPT_ARGS_FLAG, and clears the flag as it
    consumes it, so the engine's sentence dispatch (which writes the locals
    itself) and chainScript (which inherits them) are untouched:

        if (Var[FLAG]) { Var[FLAG] = 0; Local[i] = Var[20+i] for i < argc; }
    """
    from convert_scripts import OP_LDG, OP_STG, OP_STL, OP_LDI, OP_JZ
    argc = _NO_PROLOGUE_ARGC[script_num]
    # The prologue may follow OP_LOCALS (scumm2mi64/high_locals.py: SC_002
    # uses Local[7]), so the JZ target is relative to where it starts.
    size = len(conv.bytecode) + 10 + 4 * argc   # LDG+JZ+LDI+STG, LDG/STL per arg
    conv.emit(OP_LDG, _SCRIPT_ARGS_FLAG)
    conv.emit(OP_JZ, size & 0xFF, (size >> 8) & 0xFF)
    conv.emit(OP_LDI, 0, 0)
    conv.emit(OP_STG, _SCRIPT_ARGS_FLAG)
    for ai in range(argc):
        conv.emit(OP_LDG, ARG_BASE + ai)
        conv.emit(OP_STL, ai)
    assert len(conv.bytecode) == size, (
        f"gated prologue for SC_{script_num:03d} is {len(conv.bytecode)} B, "
        f"expected {size} — the JZ target would be wrong")


def compute_prologue_arg_count(script_num):
    """Highest Local[N] a global script reads, +1 (capped at 5) — the number of
    args its prologue copies from Global[20..].  Used BOTH for the script's own
    prologue AND (via local_prologue_counts) so CALLERS zero-fill the unpassed
    arg slots.  Without that zero-fill a callee reads a stale Global[2x] left by
    an earlier call: SC_098's `if (Local[3]) startScript(85,...)` tripped on the
    stale Global[23]=123 that SC_110's y-coord arg left behind, spuriously
    running the SC_085 fighter-shove and drifting the ego off-screen during the
    sword-exercise.  SCUMM zeroes the locals array before copying args; this is
    the caller-side equivalent."""
    if script_num in _NO_PROLOGUE_SCRIPTS:
        return 1
    cap = _prologue_arg_cap(script_num)
    from game_paths import GamePaths
    ir_path = GamePaths().ir_dir / 'global' / f'SC_{script_num:03d}.json'
    if not (os.environ.get('SCUMM64_PROLOGUE_IR', os.environ.get('MI64_PROLOGUE_IR')) == '1' and ir_path.exists()):
        # The conservative "highest local referenced except as a write
        # target" rule, read from the bytecode -- every game, MI1 included
        # since plan_vanilla_and_recipes.md M2 (2026-11-16).  MI1's frozen
        # descumm IR (SCUMM64_PROLOGUE_IR=1, for comparison only) dropped
        # operands, so 13 MI1 counts were too LOW: the script read a local
        # its callers never zero-filled, i.e. a stale Global[2x] -- the
        # SC_098 class of bug described above.
        return max(_reader_max_local_ref_count(script_num, cap),
                   _decoded_arg_count(script_num, cap))
    try:
        import json as _json
        import re as _re
        _ir = _json.load(open(ir_path))
        _max_read = -1

        def _walk(x, is_var_target=False):
            nonlocal _max_read
            if isinstance(x, dict):
                if not is_var_target and x.get('type') == 'local':
                    idx = x.get('id', -1)
                    if idx > _max_read:
                        _max_read = idx
                for k, v in x.items():
                    _walk(v, is_var_target=(k == 'var'))
            elif isinstance(x, list):
                for it in x:
                    _walk(it)
            elif isinstance(x, str):
                # descumm-text fallback ops carry Local[N] inside a raw string.
                for m in _re.findall(r'Local\[(\d+)\]', x):
                    if int(m) > _max_read:
                        _max_read = int(m)

        for ins in _ir.get('instructions', []):
            _walk(ins)
        return max(min(cap, _max_read + 1) if _max_read >= 0 else 1,
                   _decoded_arg_count(script_num, cap))
    except Exception:
        return 1


def _prologue_arg_cap(script_num):
    """How many args SC_<n>'s prologue may copy: the engine window
    (Global[20..24]) plus the global_space.arg_overflow slots a call site
    with more args earns it (scumm2mi64/high_locals.global_arg_overflow).
    5 for every MI1 and Loom script.

    game.json dialect "prologue_clamp_to_callers" (Zak): also at most the
    most args any call site in the game passes.  SCUMM's runScript zeroes
    the locals before copying args, so an unpassed one reads 0; SCUMM64's
    callers can only zero-fill Global[20..21] (22/23 are the engine's verb
    channel), so a prologue that copies Global[22] hands the callee a stale
    value.  Zak's SC_022 (object under the cursor) reads Local[2] on a path
    that never wrote it: with Global[22] = 2 copied in it skipped findObject
    and every scene click chose object 2."""
    from scumm2mi64 import high_locals
    cap = (high_locals.ARG_WINDOW
           + len(high_locals.global_arg_overflow().get(script_num, {})))
    from scumm2mi64 import game_config as _gc
    if _gc.dialect_flag('prologue_clamp_to_callers'):
        passed = _max_args_passed().get(script_num)
        if passed is not None:
            cap = min(cap, max(passed, 1))
    return cap


_MAX_ARGS_PASSED = None


def _max_args_passed():
    """{global script id: most args any literal startScript/chainScript site
    passes}, over every script of the game (globals, room scripts, object
    verbs).  A script started through a variable is not in the map (no cap)."""
    global _MAX_ARGS_PASSED
    if _MAX_ARGS_PASSED is not None:
        return _MAX_ARGS_PASSED
    import glob as _glob
    from game_paths import GamePaths
    from scumm_reader import make_reader, oc_handlers
    from source_patches import dmp_bytes
    base = GamePaths().base / 'unpacked'
    bodies = []
    for f in _glob.glob(str(base / 'DISK*' / 'LE' / 'LF_*' / 'SC_*.dmp')):
        bodies.append(dmp_bytes(Path(f))[6:])
    for f in _glob.glob(str(base / 'DISK*' / 'LE' / 'LF_*' / 'RO' / 'scripts' / '*.dmp')):
        d = dmp_bytes(Path(f))
        bodies.append(d[6 if d[4:6] in (b'EN', b'EX') else 7:])
    for f in _glob.glob(str(base / 'DISK*' / 'LE' / 'LF_*' / 'RO' / 'objects' / '*' / 'OC.dmp')):
        bodies += [b for _o, b in oc_handlers(dmp_bytes(Path(f)))]
    # Active scumm_hex replacements call scripts too (Zak's world SC_107
    # starts the seam with three args).
    bodies += list(_SCUMM_REPLACEMENTS.values())
    out, engine_started = {}, set()
    for body in bodies:
        try:
            insts = make_reader(body).disasm_all()
        except Exception:
            continue
        for i in insts:
            res, val = i.get('result'), i.get('value')
            if (isinstance(res, dict) and res.get('type') == 'global'
                    and 28 <= res.get('id', -1) <= 36
                    and isinstance(val, dict) and val.get('type') == 'literal'):
                # VAR_ENTRY/EXIT_SCRIPT(2), VAR_VERB/SENTENCE/INVENTORY_SCRIPT,
                # VAR_CUTSCENE_START/END_SCRIPT: the ENGINE starts these with
                # its own args (the verb script gets area/code/mode in
                # Global[20..22]): never cap them.
                engine_started.add(val.get('value'))
            if i.get('type') not in ('start_script', 'chain_script'):
                continue
            sc = i.get('script')
            if isinstance(sc, dict) and sc.get('type') == 'literal':
                n = len(i.get('args') or [])
                out[sc['value']] = max(out.get(sc['value'], 0), n)
    for sc in engine_started:
        out.pop(sc, None)
    _MAX_ARGS_PASSED = out
    return out


# Active scumm_hex replacements ({script: original-dialect bytes}), set by
# _load_patches: a replaced script's prologue is sized from the bytes that
# ship, not from the game's original SC_<n>.dmp (Zak's SC_030 seam reads
# Local[1]; the dead original only Local[0], so the room arg was dropped).
_SCUMM_REPLACEMENTS = {}


def _sc_dmp_insts(script_num):
    """Decoded instructions of SC_<n>.dmp (first copy), or None.  An active
    scumm_hex replacement's bytes stand in for the file."""
    if script_num in _SCUMM_REPLACEMENTS:
        from scumm_reader import make_reader
        return make_reader(_SCUMM_REPLACEMENTS[script_num]).disasm_all()
    import glob as _glob
    from game_paths import GamePaths
    hits = _glob.glob(str(GamePaths().base / 'unpacked' / 'DISK*' / 'LE'
                          / 'LF_*' / f'SC_{script_num:03d}.dmp'))
    if not hits:
        return None
    from scumm_reader import make_reader
    with open(sorted(hits)[0], 'rb') as f:
        return make_reader(f.read()[6:]).disasm_all()


def _reader_max_local_ref_count(script_num, cap=5):
    """compute_prologue_arg_count's IR rule on decoded bytecode: highest
    Local[N] referenced anywhere except as a plain write target, +1, capped
    at `cap` (an indexed write's index is a read)."""
    insts = _sc_dmp_insts(script_num)
    if insts is None:
        return 1
    top = -1

    def _walk(x):
        nonlocal top
        if isinstance(x, dict):
            if x.get('type') == 'local':
                top = max(top, x.get('id', -1))
            for k, v in x.items():
                if k == 'result':
                    if isinstance(v, dict) and v.get('type') == 'indexed':
                        _walk(v.get('index'))
                    continue
                _walk(v)
        elif isinstance(x, list):
            for it in x:
                _walk(it)

    for inst in insts:
        _walk(inst)
    return min(cap, top + 1) if top >= 0 else 1


def _decoded_arg_count(script_num, cap=5):
    """Arg count from the script's own bytecode: highest Local[N] whose FIRST
    appearance is a read (a temporary is written before it is read), +1,
    capped at `cap`.  1 if the .dmp is missing or undecodable.

    Unioned (max) with the IR count above because the IR drops operands:
    SC_133's `putActor(9, Local[0], Local[1])` is `{"op": "put_actor"}` there,
    so it got a 1-arg prologue, LeChuck's y was never copied, and (with a
    stale VAR_ROOM) the fight's LeChuck had no sprite and no hotspot.  Taking
    the max only ever RAISES a count (SC_063, SC_067, SC_133 today), and the
    callers zero-fill up to it, so no existing prologue shrinks."""
    import glob as _glob
    from game_paths import GamePaths
    hits = _glob.glob(str(GamePaths().base / 'unpacked' / 'DISK*' / 'LE'
                          / 'LF_*' / f'SC_{script_num:03d}.dmp'))
    if not hits:
        return 1
    try:
        sys.path.insert(0, str(TOOLS / 'convert/re'))
        from scumm_reader import make_reader
        with open(hits[0], 'rb') as f:
            data = f.read()[6:]            # skip the 4-byte size + 'SC' tag
        first = {}

        def _collect(x, out, key=None):
            if isinstance(x, dict):
                if x.get('type') == 'local':
                    out.append((x.get('id', -1), key))
                    return
                for k, v in x.items():
                    _collect(v, out, k)
            elif isinstance(x, list):
                for it in x:
                    _collect(it, out, key)

        for inst in make_reader(data).disasm_all():
            refs = []
            _collect(inst, refs)
            for lid, key in refs:           # reads first: `L += 1` reads L
                if key != 'result':
                    first.setdefault(lid, 'r')
            for lid, key in refs:
                if key == 'result':
                    first.setdefault(lid, 'w')
        reads = [lid for lid, how in first.items() if how == 'r' and lid >= 0]
        return min(cap, max(reads) + 1) if reads else 1
    except Exception:
        return 1


def convert_global_script(sc_path, script_num, x_scale=0.5, global_script_set=None,
                          id_map=None, rooms_dir=None,
                          class_bit_map=None, boot_seeds=None,
                          replacements=None, local_prologue_counts=None):
    """Convert a single SC_xxx.dmp to MI64 bytecode.
    Returns (bytecode_bytes, messages_list) or (None, None) on failure.

    id_map: optional SCUMM obj_id → SCUMM64 compact id remap (same as LS/OC
    converters). Without it, global scripts that reference objects by SCUMM id
    (e.g. getObjectOwner(402)) emit the wrong byte and silently hit the
    obj_state[truncated_id] slot instead of the real object's slot.

    replacements: per-game hand-authored bodies from the --patches config
    ({script_num: (bytecode, messages)}) substituted for the conversion
    wholesale — e.g. MI1's GS31 door toggle. See _load_patches().
    """
    if id_map is None:
        id_map = {}
    if class_bit_map is None:
        class_bit_map = {}

    # GS25/GS26 (door open/close) convert normally since 2026-07:
    # the original hardcode predated the class-bit
    # system — classOfIs now emits runtime OP_CLASSOFIS, and VAR_ME
    # (Var[7]) is maintained by the converted SC_002 at sentence
    # dispatch, so the original scripts' state/class checks AND their
    # door-creak startSound(2)/(3) ship as authored.

    if replacements and script_num in replacements:
        if replacements[script_num][0] == 'scumm':
            # Swap the SCUMM body under the script's own header (size field
            # patched) and fall through to the normal conversion.
            import tempfile
            body = replacements[script_num][1]
            hdr = bytearray(Path(sc_path).read_bytes()[:6])
            hdr[0:4] = (6 + len(body)).to_bytes(4, 'little')
            tmp = Path(tempfile.mkdtemp()) / Path(sc_path).name
            tmp.write_bytes(bytes(hdr) + body)
            print(f"  SC_{script_num:03d}: SCUMM body from patches config "
                  f"({len(body)} bytes), converted")
            sc_path = tmp
        else:
            bytecode, messages = replacements[script_num]
            print(f"  SC_{script_num:03d}: hand-authored body from patches "
                  f"config ({len(bytecode)} bytes)")
            return bytecode, messages

    # Mark all global scripts as "called" so they get the g[20]→l[0] prologue.
    # Many global scripts (e.g., door open/close 25/26) are called with arguments
    # via START_GLOBAL after setting g[20]. The prologue is harmless for scripts
    # that don't use arguments (just copies 0 to Local[0]).
    #
    # Exception: Scripts started by checkAndRunSentenceScript (SC_002) or
    # chainScript (SC_003) receive arguments via locals, not G20. The prologue
    # would clobber Local[0] (the verb argument).
    # Size the prologue to the highest Local[N] the script reads (SC_110 =
    # actor,x,y,room+flag needs 5).  The SAME count feeds callers'
    # local_prologue_counts so they zero-fill unpassed args — see
    # compute_prologue_arg_count().
    prologue_arg_count = compute_prologue_arg_count(script_num)

    conv = ScriptConverter(
        x_scale=x_scale,
        y_scale=1.0,
        rooms_dir=rooms_dir,
        id_map=id_map,
        script_offsets={},
        called_scripts={script_num},
        class_bit_map=class_bit_map,
        global_script_set=global_script_set or set(),
        local_prologue_counts=local_prologue_counts,
    )
    conv.is_called_script = True
    conv.is_global_script = True    # no room message table: templates go inline
    conv.script_num = script_num
    # Local[7+]: OP_LOCALS first, ahead of the arg prologue (nothing for
    # scripts using only Local[0..6]).  See scumm2mi64/high_locals.py.
    from scumm2mi64 import high_locals
    high_locals.begin_script(conv, ('G', script_num))

    if script_num in _NO_PROLOGUE_SCRIPTS:
        # Engine-dispatched / chained scripts: the copy must be gated, see
        # _emit_gated_arg_prologue.
        _emit_gated_arg_prologue(conv, script_num)
    else:
        from convert_scripts import OP_LDG, OP_STL
        from scumm2mi64.util import arg_stage_global
        for ai in range(prologue_arg_count):
            # Global[20..24], then the arg_overflow slots (args 5..) a
            # wider call site earned this script (_prologue_arg_cap).
            conv.emit(OP_LDG, arg_stage_global(script_num, ai))
            conv.emit(OP_STL, ai)

    # One-time boot seeds for dynamic-class Var-bits.
    #
    # An object whose class is mutable at runtime gets a packed Var-bit
    # (class_bit_map), not the immutable static class table — but VM globals
    # boot to 0, so a class the original game starts SET (DOBJ has it) must
    # be seeded here. Script 1 is the SCUMM boot script and runs once before
    # any room is entered, so this is the faithful analogue of "load initial
    # class from DOBJ". The seed list is GENERATED by scumm2mi64.class_alloc
    # from dobj.xml.
    if script_num == 1 and boot_seeds:
        from convert_scripts import emit_bit_write
        for var_idx, bit_num, val in boot_seeds:
            emit_bit_write(conv, var_idx, bit_num, val)
        print(f"  SC_001: injected {len(boot_seeds)} class-bit boot seeds")

    success = convert_script_binary(
        sc_path, conv,
        x_scale=x_scale, y_scale=1.0,
        id_map=id_map,
        script_offsets={},
        class_bit_map=class_bit_map,
        rooms_dir=rooms_dir,
        global_script_set=global_script_set or set(),
    )

    if not success:
        return None, None

    # Resolve jump fixups
    conv.resolve_fixups()

    return bytes(conv.bytecode), conv.messages


def build_inline_messages(messages, base=None, boundary=None):
    """Build inline message table bytes to append after bytecode.

    Format (<= 255 messages — unchanged, byte-identical for every existing
    script):
      [num_msgs: 1 byte]
      [str_off_0: 2 bytes LE] ... [str_off_{N-1}: 2 bytes LE]
      [string_0\\0] [string_1\\0] ...

    Format (> 255 messages — oversized global scripts, currently only SC_056):
      [0x00 sentinel] [num_msgs: 2 bytes LE] [offsets...] [strings...]
    The 0x00 sentinel is unambiguous: a 0-message table emits no header at all,
    so a leading 0x00 can only mean "16-bit count follows".  The reader
    (conv_fetch_global_impl) keys off this byte.

    base/boundary (a script over 16 KB, see pack_into_banks): the table
    starts `base` bytes into its script, and no string may straddle script
    offset `boundary` (the next EF bank).  The fetch (conv_fetch_global.s)
    moves to the next bank once per string, so a string that crossed would
    read RAM past $BFFF; strings are reached through offsets, so padding
    before one is invisible to the reader.  The header and offset table must
    end before `boundary` (asserted).

    Returns bytes, or empty bytes if no messages.
    """
    if not messages:
        return b''

    num_msgs = len(messages)
    wide_count = num_msgs > 255
    if num_msgs > 65535:
        print(f"  WARNING: {num_msgs} messages exceeds 65535, truncating")
        num_msgs = 65535
        messages = messages[:65535]

    # Encode all strings to bytes (ASCII, null-terminated)
    # SCUMM uses '^' as wait/page-break marker — convert to 0xFF for SCUMM64's
    # bmptext paging system (rom_bmptext_segment stops at 0xFF, enters wait state)
    encoded = []
    for msg in messages:
        msg = wait_markers(msg)   # scumm2mi64/util.py: not in a $01 operand
        # Truncate long messages
        if len(msg) >= MSG_BUFFER_SIZE:
            print(f"  WARNING: message truncated from {len(msg)} to {MSG_BUFFER_SIZE - 1} chars")
            msg = msg[:MSG_BUFFER_SIZE - 1]
        encoded.append(msg.encode('latin-1') + b'\x00')

    # Compute string offsets relative to strings_base
    # strings_base = 1 + num_msgs * 2 (after header)
    hdr_len = 3 if wide_count else 1
    strings_base = hdr_len + 2 * num_msgs
    if boundary is not None:
        assert base + strings_base <= boundary, (
            "message offset table crosses the bank boundary")
    offsets = []
    pads = []
    current_off = 0
    for enc in encoded:
        pad = 0
        if boundary is not None:
            start = base + strings_base + current_off
            if start < boundary < start + len(enc):
                pad = boundary - start
        pads.append(pad)
        current_off += pad
        offsets.append(current_off)
        current_off += len(enc)

    # Build the table
    result = bytearray()
    if wide_count:
        result.append(0x00)                  # sentinel: 16-bit count follows
        result.append(num_msgs & 0xFF)
        result.append((num_msgs >> 8) & 0xFF)
    else:
        result.append(num_msgs)              # 1-byte count (unchanged)
    for off in offsets:
        result.append(off & 0xFF)
        result.append((off >> 8) & 0xFF)
    for pad, enc in zip(pads, encoded):
        result.extend(b'\x00' * pad)
        result.extend(enc)

    return bytes(result)


def pack_entries(normal, oversized):
    """Passes 2-3 of pack_into_banks, on already-built script images.

    normal:    [(snum, full_data, msg_off, n_msgs, bc_size, size)], size <= 8 KB
    oversized: [(snum, full_data, msg_off, n_msgs, bc_size)], 8 KB < size <= 16 KB
    full_data is bytecode + inline message table; msg_off is the bytecode
    length (the index stores 0 when there are no messages).  Returns
    (banks, index) like pack_into_banks.  tools/build/prune_gscripts.py repacks a
    cart's kept subset of the canonical blob through this same function.
    """
    index = {}
    # --- Pass 2: first-fit-decreasing pack of the normal scripts --------------
    # FFD minimises the image count: the old sequential first-fit wasted ~2
    # images to tail fragmentation, which pushed the oversized script onto a 9th
    # EF bank — and the cart has no spare banks (the room packer then failed).
    # Placing the largest scripts first and back-filling tails keeps it at the
    # minimum (~13-14 images for ~100KB of scripts), leaving bank 41 free for
    # SC_056.  Image 0 reserves the 1280-byte index table.
    banks = [bytearray(CHIP_SIZE)]
    image_fill = [INDEX_SIZE]

    # --- Pass 1b: scripts over 16 KB go FIRST, from bank FIRST_BANK+1 --------
    # Their message table spills a little way into the next bank's ROML; placed
    # before the FFD pass, that image's tail back-fills with normal scripts
    # (MI2's SC_064 spills ~70 B, and placed last it stranded the other 8 KB,
    # which cost the full Scabb cart its orphan-bundle bank).  Only these
    # scripts move, so a game without one packs byte-identically.
    huge = [o for o in oversized if len(o[1]) > 2 * CHIP_SIZE]
    oversized = [o for o in oversized if len(o[1]) <= 2 * CHIP_SIZE]
    if huge:
        banks.append(bytearray(CHIP_SIZE))       # image 1: index bank's ROMH
        image_fill.append(0)
    for (script_num, full_data, msg_off, n_msgs, bc_size) in huge:
        img_lo = len(banks)                      # even: ROML of a fresh bank
        n_img = -(-len(full_data) // CHIP_SIZE)
        for k in range(n_img):
            chunk = full_data[k * CHIP_SIZE:(k + 1) * CHIP_SIZE]
            img = bytearray(CHIP_SIZE)
            img[:len(chunk)] = chunk
            banks.append(img)
            image_fill.append(len(chunk))
        ef_bank = FIRST_BANK + (img_lo // 2)
        index[script_num] = {
            'bank': ef_bank,
            'offset': 0x0000,
            'size': len(full_data),
            'bytecode_size': bc_size,
            'msg_off': msg_off if n_msgs else 0,
            'messages': n_msgs,
        }
        print(f"  SC_{script_num:03d}: {len(full_data)} bytes → DEDICATED EF banks "
              f"{ef_bank}-{ef_bank + 1}, msgs spill into bank {ef_bank + 1}, "
              f"code {bc_size} B in ROML; the spill image's tail is shared")

    for (script_num, full_data, msg_off, n_msgs, bc_size, size) in sorted(
            normal, key=lambda t: -t[5]):
        img = None
        for i in range(len(banks)):
            if image_fill[i] + size <= CHIP_SIZE:
                img = i
                break
        if img is None:
            banks.append(bytearray(CHIP_SIZE))
            image_fill.append(0)
            img = len(banks) - 1
        off = image_fill[img]
        banks[img][off:off + size] = full_data
        image_fill[img] = off + size
        ef_bank = FIRST_BANK + (img // 2)
        rom_base = 0x0000 if img % 2 == 0 else 0x2000   # ROML / ROMH
        index[script_num] = {
            'bank': ef_bank,
            'offset': rom_base + off,
            'size': size,
            'bytecode_size': bc_size,
            'msg_off': msg_off if n_msgs else 0,
            'messages': n_msgs,
        }

    # --- Pass 3: oversized scripts — one dedicated 16KB EF bank each ----------
    # The script starts at offset 0 of an EVEN (ROML) image so its bytes flow
    # contiguously $8000 → $9FFF (ROML) → $A000 → $BFFF (ROMH) within the one
    # bank.  Code (< 8KB) lives entirely in ROML where the PC executes; only the
    # message tail crosses into ROMH (read in 16K cart mode by the message
    # fetch).  Byte 8192 lands exactly at $A000, so the ROML/ROMH split is
    # seamless.
    for (script_num, full_data, msg_off, n_msgs, bc_size) in oversized:
        # Pad to an even image count so the next two images are a fresh,
        # fully-dedicated EF bank (any dangling ROMH half is left empty).
        if len(banks) % 2 == 1:
            banks.append(bytearray(CHIP_SIZE))
            image_fill.append(0)
        img_lo = len(banks)                      # even → ROML of a fresh bank
        banks.append(bytearray(CHIP_SIZE))       # ROML image (i)
        banks.append(bytearray(CHIP_SIZE))       # ROMH image (i+1)
        image_fill.append(CHIP_SIZE)
        image_fill.append(len(full_data) - CHIP_SIZE)
        banks[img_lo][:] = full_data[:CHIP_SIZE]
        banks[img_lo + 1][:len(full_data) - CHIP_SIZE] = full_data[CHIP_SIZE:]

        ef_bank = FIRST_BANK + (img_lo // 2)
        index[script_num] = {
            'bank': ef_bank,
            'offset': 0x0000,                    # script starts at $8000 of its bank
            'size': len(full_data),
            'bytecode_size': bc_size,
            'msg_off': msg_off if n_msgs else 0,
            'messages': n_msgs,
        }
        print(f"  SC_{script_num:03d}: {len(full_data)} bytes → DEDICATED 16KB "
              f"EF bank {ef_bank} (ROML+ROMH, code {bc_size} B in ROML, "
              f"msgs span into ROMH)")

    return banks, index


def pack_into_banks(converted_scripts):
    """Pack converted scripts into 8KB bank images with index table.

    converted_scripts: dict of script_num -> (bytecode, messages)

    Returns:
      banks: list of bytearray (each 8KB)
      index: dict of script_num -> {bank, offset, size, msg_off, messages}
    """
    # Each 8KB "image" maps to an EasyFlash 16KB bank half: image i → bank
    # FIRST_BANK + i//2, ROML ($8000) if i even, ROMH ($A000) if i odd.

    # --- Pass 1: convert + classify -------------------------------------------
    index = {}
    skipped = []
    normal = []      # (snum, full_data, msg_off, n_msgs, bc_size, size)
    oversized = []   # (snum, full_data, msg_off, n_msgs, bc_size) — >8KB scripts
    for script_num in sorted(converted_scripts.keys()):
        bytecode, messages = converted_scripts[script_num]
        if bytecode is None or len(bytecode) == 0:
            skipped.append(script_num)
            continue
        msg_table = build_inline_messages(messages)
        msg_off = len(bytecode)
        if len(bytecode) + len(msg_table) > 2 * CHIP_SIZE:
            # Over one EF bank: the message table spills into the next bank
            # (pack_entries places it at offset 0 of a fresh bank, so script
            # offset 16384 is the bank boundary).  The code must stay in the
            # first bank — the VM's code refill has no bank arithmetic.
            msg_table = build_inline_messages(messages, base=msg_off,
                                              boundary=2 * CHIP_SIZE)
        full_data = bytecode + msg_table
        size = len(full_data)
        n_msgs = len(messages) if messages else 0
        if size > CHIP_SIZE:
            # Exceeds one 8KB image → dedicated EF bank(s) (see pack_entries).
            if size > MAX_SCRIPT_SIZE or len(bytecode) > 2 * CHIP_SIZE:
                print(f"  WARNING: SC_{script_num:03d} is {size} bytes (code "
                      f"{len(bytecode)}) — over {MAX_SCRIPT_SIZE} B, or code "
                      f"past its first bank — skipping")
                skipped.append(script_num)
                continue
            oversized.append((script_num, full_data, msg_off, n_msgs, len(bytecode)))
        else:
            normal.append((script_num, full_data, msg_off, n_msgs, len(bytecode), size))

    banks, packed = pack_entries(normal, oversized)
    index.update(packed)

    if skipped:
        print(f"  Skipped {len(skipped)} scripts: {skipped[:10]}{'...' if len(skipped) > 10 else ''}")

    return banks, index


def build_index_table(index):
    """Build the 1280-byte binary index table for Bank 34 ROML.
    Each entry: [bank(1), offset_lo(1), offset_hi(1), msg_off_lo(1), msg_off_hi(1)]
    """
    table = bytearray(INDEX_SIZE)
    for script_num, info in index.items():
        if script_num >= INDEX_ENTRIES:
            print(f"  WARNING: script {script_num} >= {INDEX_ENTRIES}, skipping index entry")
            continue
        pos = script_num * INDEX_ENTRY_SIZE
        table[pos] = info['bank']
        table[pos + 1] = info['offset'] & 0xFF
        table[pos + 2] = (info['offset'] >> 8) & 0xFF
        table[pos + 3] = info['msg_off'] & 0xFF
        table[pos + 4] = (info['msg_off'] >> 8) & 0xFF
    return table


def main():
    from scumm2mi64 import game_config
    game_config.require_supported_dialect()
    # Converter/engine global claims must be mutually disjoint (the June 2026
    # Global[176] class-bit/high-local collision shipped because they weren't),
    # and engine-EXCLUSIVE slots must be unused by the game's own scripts (the
    # June 2026 Var[196] visit-counter/dialogue-mailbox collision shipped
    # because that was only ever "verified" by hand).
    from scumm2mi64.global_registry import (
        check_disjoint, check_game_usage, check_remap_vs_game)
    check_disjoint()
    check_game_usage()
    check_remap_vs_game()

    parser = argparse.ArgumentParser(description='Build global script ROM banks for SCUMM64')
    parser.add_argument('data_dirs', nargs='+',
                        help='SCUMM data directories (e.g., data/unpacked/DISK01 DISK02 ...)')
    parser.add_argument('--output', '-o', default=None,  # data/<game>/global_scripts
                        help='Output directory (default: data/global_scripts)')
    parser.add_argument('--x-scale', type=float, default=0.5,
                        help='X coordinate scale factor (default: 0.5 for SCUMM->C64)')
    parser.add_argument('--obj-defs', default=None,
                        help='Path to object_defs.json for SCUMM->SCUMM64 obj-id remapping '
                             '(default: auto-detect at data/object_defs.json)')
    parser.add_argument('--rooms-dir', type=Path, default=None,
                        help='Path to data/rooms/ so load_room(N) emits LDROOM only '
                             'for rooms that actually exist in SCUMM64. Without this '
                             'every global-script loadRoom is silently dropped.')
    parser.add_argument('--class-bit-map-file', type=Path, default=None,
                        help='Generated class-bit map (data/class_bit_map.json '
                             'from python3 -m scumm2mi64.class_alloc). Supplies '
                             'runtime class bits AND the SC_001 boot seeds. '
                             'Default: auto-detect next to --output\'s parent '
                             'data/ dir.')
    parser.add_argument('--skip-intro', action='store_true',
                        help='Activate the "when": "skip_intro" patches in the '
                             '--patches config (NOPs SC_001\'s call to the intro '
                             'cutscene).  Used to bisect post-intro memory '
                             'corruption.')
    parser.add_argument('--cart2-boot', action='store_true',
                        help='Build the cart-2 (part-2 continue-from-save) global '
                             'blob: activates "when": "cart2_boot" patches/appends '
                             '(SC_001 boot handshake: skip intro, load slot 0, start '
                             'SC_119). See docs/archive/plan_save_load_and_cart_handoff.md.')
    parser.add_argument('--blob', default=None,
                        help='Output blob basename (the cart\'s game.json '
                             '"global_blob", default global_scripts).  A '
                             'continue-from-save blob is named '
                             'global_scripts_<cartN>boot and activates the '
                             '"when": "<cartN>_boot" patches/appends (plus '
                             'skip_intro): cart2boot = part-2 boot (slot 0 -> '
                             'SC_119), cart3boot = part-4 boot (slot 1 -> '
                             'SC_128).  --cart2-boot is the legacy spelling of '
                             '--blob global_scripts_cart2boot.')
    parser.add_argument('--cart', default=None,
                        help='cart id — resolve per-cart object ids in the global '
                             'scripts SCUMM->SCUMM64 obj-id remap (3c).  Default: '
                             'the first cart whose game.json "global_blob" names '
                             'the blob being written, so a run without --cart '
                             '(regenerate_scripts.sh) writes the same bytes as '
                             'make does for that cart')
    parser.add_argument('--patches', type=Path, default=None,
                        help='Per-game patch config (replacement bodies + '
                             'post-conversion NOP patches for global scripts). '
                             'Default: the active game\'s data/<game>/patches.json. '
                             'This file, not this tool, is where game-specific '
                             'knowledge belongs.')
    args = parser.parse_args()
    if args.output is None:
        args.output = str(_GamePaths().base / 'global_scripts')

    # Blob basename -> boot flag: global_scripts_cart3boot -> "cart3_boot".
    blob = args.blob or ('global_scripts_cart2boot' if args.cart2_boot
                         else 'global_scripts')
    assert blob.startswith('global_scripts'), f'--blob {blob!r}'
    suffix = blob[len('global_scripts_'):] if blob != 'global_scripts' else ''
    boot_flag = (suffix[:-len('boot')] + '_boot') if suffix.endswith('boot') \
        else None

    # A blob belongs to one cart: game.json carts[].global_blob (default
    # global_scripts) names it, and make builds it with that cart's --cart.
    # Without --cart, take that owner, or a game with per-cart object ids
    # (MI2's hub carts) gets a different blob from the guide's manual
    # regenerate_scripts.sh than from make, under the same file name.
    if args.cart is None:
        _carts = _GamePaths().manifest(raw=True).get('carts') or []
        _owners = [c.get('id') for c in _carts
                   if c.get('global_blob', 'global_scripts') == blob]
        if _owners:
            args.cart = _owners[0]
            print(f"  Cart: {args.cart} (the first cart whose blob is {blob})")

    # Per-game patch config: hand-authored replacement bodies + NOP patches.
    patches_path = args.patches
    if patches_path is None:
        from game_paths import GamePaths
        default_patches = GamePaths().patches
        if default_patches.exists():
            patches_path = default_patches
    replacements, patch_list, append_list, adopt_list = {}, [], [], []
    if patches_path:
        # A <cartN>_boot blob implies skip_intro (a continue-from-save boot
        # must NOT replay the LucasArts logo / cliff intro the player already
        # saw on cart 1).
        active_flags = {'skip_intro': args.skip_intro or boot_flag is not None}
        if boot_flag:
            active_flags[boot_flag] = True
        replacements, patch_list, append_list, adopt_list = _load_patches(
            patches_path, active_flags=active_flags)
        print(f"  Patches: {len(replacements)} replacement bodies, "
              f"{len(patch_list)} active byte-patches, "
              f"{len(append_list)} active appends, "
              f"{len(adopt_list)} adopted room-local scripts "
              f"from {patches_path}")
    else:
        print("  WARNING: no patches config found — game-specific global-script "
              "patches (copy-protection NOP, door-toggle body) will NOT be "
              "applied. Pass --patches.")

    # Auto-default --rooms-dir the same way convert_scripts.py does, so
    # the interception chain (e.g. SC_111 → loadRoom(49)) works out of
    # the box without requiring the flag.
    if args.rooms_dir is None:
        from game_paths import GamePaths
        auto_rooms_dir = GamePaths().rooms
        if auto_rooms_dir.exists():
            args.rooms_dir = auto_rooms_dir
            print(f"  Auto-detected rooms-dir: {auto_rooms_dir}")

    # Build SCUMM->SCUMM64 id_map from obj_defs (same mapping LS/OC converters use).
    # Without this, global scripts that reference objects by SCUMM id emit the
    # wrong byte and hit the wrong obj_state[] slot.
    id_map = {}
    obj_defs_path = args.obj_defs
    if obj_defs_path is None:
        from game_paths import GamePaths
        default_path = GamePaths().object_defs
        if default_path.exists():
            obj_defs_path = default_path
    if obj_defs_path:
        with open(obj_defs_path) as f:
            obj_defs = json.load(f)
        from game_paths import apply_cart_ids  # 3c per-cart id resolution
        obj_defs = apply_cart_ids(obj_defs, args.cart)
        for entry in obj_defs:
            scumm_id = entry.get('scumm_id')
            if scumm_id is not None:
                id_map[scumm_id] = entry['id']
        print(f"  Obj-id remap: {len(id_map)} entries loaded from {obj_defs_path}")

    # Load the generated class-bit map (runtime class storage + boot seeds).
    cbm_path = args.class_bit_map_file
    if cbm_path is None:
        from game_paths import GamePaths
        default_cbm = GamePaths().class_bit_map
        if default_cbm.exists():
            cbm_path = default_cbm
    class_bit_map, boot_seeds = {}, []
    if cbm_path:
        from scumm2mi64.class_alloc import load_map
        class_bit_map, boot_seeds = load_map(cbm_path)
        print(f"  Class-bit map: {len(class_bit_map)} entries, "
              f"{len(boot_seeds)} boot seeds from {cbm_path}")
    else:
        print("  WARNING: no class_bit_map.json — runtime class setClass/"
              "classOfIs will fall back to static reads (mutable classes "
              "break). Run: python3 -m scumm2mi64.class_alloc")

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Step 1: Find all global scripts
    print("Scanning for global scripts...")
    scripts = find_global_scripts(args.data_dirs)
    print(f"  Found {len(scripts)} unique global scripts")
    for _num, _path in adopted_script_paths(adopt_list, args.data_dirs).items():
        if _num in scripts:
            raise SystemExit(
                f"global_script_adopt: global number {_num} is already taken "
                f"by {scripts[_num]} — pick a free one")
        scripts[_num] = _path
        print(f"  Adopted {_path.name} of {_path.parent.parent.parent.name} "
              f"as SC_{_num:03d}")

    if not scripts:
        print("No global scripts found!")
        return 1

    # Step 2: Convert each to MI64 bytecode
    print("\nConverting global scripts...")
    converted = {}
    success_count = 0
    fail_count = 0
    total_bytecode = 0
    total_messages = 0

    available_script_nums = set(scripts.keys())
    # Pre-pass: every global script's prologue arg count, so each converted
    # script's startScript/chainScript sites zero-fill the callee's unpassed
    # arg slots (Global[20..N-1]).  Without it a callee reads a stale Global[2x]
    # from a prior call — SC_098's if(Local[3]) tripped on SC_110's leftover
    # Global[23], spuriously running SC_085 and drifting the ego.
    prologue_counts = {n: compute_prologue_arg_count(n) for n in scripts}
    for script_num in sorted(scripts.keys()):
        sc_path = scripts[script_num]
        bytecode, messages = convert_global_script(
            sc_path, script_num, args.x_scale, available_script_nums,
            id_map=id_map, rooms_dir=args.rooms_dir,
            class_bit_map=class_bit_map, boot_seeds=boot_seeds,
            replacements=replacements, local_prologue_counts=prologue_counts)
        if bytecode is not None:
            bytecode = _apply_patches(script_num, bytecode, patch_list)
            bytecode, messages = _apply_appends(
                script_num, bytecode, messages or [], append_list)
            converted[script_num] = (bytecode, messages)
            success_count += 1
            total_bytecode += len(bytecode)
            if messages:
                total_messages += len(messages)
            msg_info = f", {len(messages)} msgs" if messages else ""
            if len(bytecode) > 100:  # Only log larger scripts
                print(f"  SC_{script_num:03d}: {len(bytecode)} bytes{msg_info}")
        else:
            converted[script_num] = (None, None)
            fail_count += 1
            print(f"  SC_{script_num:03d}: FAILED to convert ({sc_path})")

    print(f"\n  Converted: {success_count}, Failed: {fail_count}")
    print(f"  Total bytecode: {total_bytecode} bytes")
    print(f"  Total messages: {total_messages}")

    # Step 3: Pack into ROM banks
    print("\nPacking into ROM banks...")
    banks, index = pack_into_banks(converted)

    # Write index table into first bank
    index_table = build_index_table(index)
    banks[0][0:INDEX_SIZE] = index_table

    # Step 4: Output bank images
    # Write a single concatenated binary for build_crt.py
    all_bank_data = bytearray()
    for bank_data in banks:
        all_bank_data.extend(bank_data)

    # Cart-aware output basename: a continue-from-save blob is a
    # DISTINCT file so it coexists with the default cart-1 blob instead of
    # thrashing it (a cart-2 build must not clobber cart-1's global_scripts.bin
    # and vice-versa).  build_crt.py reads the blob named by each cart's
    # game.json "global_blob" field (default global_scripts.bin).
    basename = blob
    bin_path = output_dir / f'{basename}.bin'
    with open(bin_path, 'wb') as f:
        f.write(all_bank_data)

    # Write JSON index for reference
    # Same naming rule as build_crt.py _blob_paths.
    json_path = output_dir / (f'index_{suffix}.json' if suffix
                              else 'index.json')
    with open(json_path, 'w') as f:
        json.dump(index, f, indent=2, sort_keys=True)

    # Summary
    num_ef_banks_needed = (len(banks) + 1) // 2  # 2 CHIPs per EasyFlash bank (ROML+ROMH)
    print(f"\n  Output: {bin_path} ({len(all_bank_data)} bytes)")
    print(f"  Banks: {len(banks)} × 8KB images = {num_ef_banks_needed} EasyFlash banks")
    print(f"  Bank range: {FIRST_BANK}-{FIRST_BANK + num_ef_banks_needed - 1}")
    print(f"  Index: {len(index)} entries ({INDEX_ENTRY_SIZE} bytes each) in {json_path}")

    # List scripts with messages
    scripts_with_msgs = {k: v for k, v in index.items() if v.get('messages', 0) > 0}
    if scripts_with_msgs:
        total_msg_bytes = 0
        print(f"\n  Scripts with inline messages ({len(scripts_with_msgs)}):")
        for sn in sorted(scripts_with_msgs.keys()):
            info = scripts_with_msgs[sn]
            msg_bytes = info['size'] - info['bytecode_size']
            total_msg_bytes += msg_bytes
            print(f"    SC_{sn:03d}: {info['messages']} messages ({msg_bytes} bytes inline)")
        print(f"  Total inline message data: {total_msg_bytes} bytes")

    return 0


if __name__ == '__main__':
    sys.exit(main())
