"""Patches on the game's ORIGINAL SCUMM bytes (patches.json "source_patches").

The converters and scanners read every script and object through dmp_bytes()
instead of Path.read_bytes(), so a patch is converted exactly like the game's
own bytes: a startScript(201) changed to startScript(205) becomes an ordinary
OP_START of 205, with prologue sizing, call-graph scans and every other pass
seeing the same thing.  The unpacked tree on disk is never modified.

Each entry names one file pattern, relative to the game's LE directory
(fnmatch, e.g. "LF_069/RO/objects/087[678]_*/OC.dmp"), a "desc", and one of:

  find_hex + replace_hex + count   same-length replacement, asserted to match
                                   exactly `count` times in every file the
                                   pattern selects (offsets and SCUMM's
                                   relative jumps stay valid);
  expect_hex + file_hex            whole-file replacement, applied only when
                                   the original is byte-for-byte expect_hex,
                                   so a different game release fails loudly.

A pattern that selects no file is an error too (check_source_patches()), so
a renamed object cannot silently drop its patch.  Game knowledge lives in the
data; this module knows no ids.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import fnmatch
import json
from pathlib import Path

from game_paths import GamePaths

_cache = {}


def _entries():
    """The game's source patches: the port entries from patches.json (the
    workarounds for gaps in SCUMM64 itself), then each active recipe's
    recipes/<name>/source_patches.json (curation), in file order.  A vanilla
    build (SCUMM64_VANILLA=1) has no recipes, and a stray non-port tag left in
    patches.json is dropped there too (docs/archive/plan_vanilla_and_recipes.md M4).
    An entry without a tag counts as port, so an untagged game behaves as
    before."""
    import os
    gp = GamePaths()
    vanilla = os.environ.get('SCUMM64_VANILLA', os.environ.get('MI64_VANILLA')) == '1'
    key = (str(gp.base), vanilla, os.environ.get('SCUMM64_RECIPES', os.environ.get('MI64_RECIPES')),
           os.environ.get('SCUMM64_WITHOUT', os.environ.get('MI64_WITHOUT')), gp.input_id())
    if key not in _cache:
        p = gp.base / 'patches.json'
        cfg = json.loads(p.read_text()) if p.exists() else {}
        ents = list(cfg.get('source_patches', []))
        for rd in gp.recipe_dirs():
            rp = rd / 'source_patches.json'
            if rp.exists():
                ents += json.loads(rp.read_text()).get('source_patches', [])
        if vanilla:
            ents = [e for e in ents if e.get('tag', 'port') == 'port']
        # An entry written for some releases only (its bytes are another
        # language's) says so with "applies_to": [input ids]; on any other
        # input it is "not applicable" and skipped (plan M8, §3.4).
        iid = gp.input_id()
        ents = [e for e in ents if applies(e, iid)]
        gone = gp.without()                 # make WITHOUT=<item slugs> (M6)
        if gone:
            ents = [e for e in ents if e.get('item') not in gone]
        _cache[key] = ents
    return _cache[key]


def applies(entry, input_id):
    """False when the entry names the inputs it applies to and this is not
    one of them."""
    only = entry.get('applies_to')
    return not only or input_id in only


def _rel(path):
    parts = Path(path).parts
    if 'LE' not in parts:
        return None
    return '/'.join(parts[len(parts) - parts[::-1].index('LE'):])


def _apply(data, p, rel):
    if 'file_hex' in p:
        if data != bytes.fromhex(p['expect_hex']):
            raise SystemExit(f"source_patches: {rel} is not the expected "
                             f"original ({p['desc'][:60]}...) — re-derive")
        return bytes.fromhex(p['file_hex'])
    find = bytes.fromhex(p['find_hex'])
    repl = bytes.fromhex(p['replace_hex'])
    if len(find) != len(repl):
        raise SystemExit(f"source_patches: {rel}: find/replace lengths differ")
    n = data.count(find)
    if n != p['count']:
        raise SystemExit(f"source_patches: {rel}: expected {p['count']} hit(s) "
                         f"of {p['find_hex']}, found {n} — re-derive")
    return data.replace(find, repl)


def dmp_bytes(path):
    """The bytes of a .dmp under unpacked/DISK*/LE/, with this game's source
    patches applied."""
    data = Path(path).read_bytes()
    rel = _rel(path)
    if rel is None:
        return data
    for p in _entries():
        if fnmatch.fnmatchcase(rel, p['file']):
            data = _apply(data, p, rel)
    return data


def check_source_patches(unpacked=None):
    """Every pattern must select at least one file.  Returns the number of
    (patch, file) applications; raises SystemExit on a dead pattern."""
    root = Path(unpacked) if unpacked else GamePaths().unpacked
    files = [f for f in root.glob('DISK*/LE/**/*.dmp')]
    total = 0
    for p in _entries():
        hits = [f for f in files if fnmatch.fnmatchcase(_rel(f), p['file'])]
        if not hits:
            raise SystemExit(f"source_patches: {p['file']} selects no file "
                             f"({p['desc'][:60]}...)")
        for f in hits:
            dmp_bytes(f)            # asserts counts / expected originals
        total += len(hits)
    return total


if __name__ == '__main__':
    n = check_source_patches()
    print(f"source_patches ({GamePaths().base.name}): {n} file(s) patched, "
          "every pattern matched")
