#!/usr/bin/env python3
"""port_source_patches.py — carry a game's source patches over to another
input (a translated release) whose scripts differ only in their text.

A source patch (patches.json / recipes/<r>/source_patches.json, see
tools/lib/source_patches.py) is authored against one release's bytes.  On a
translation the same script has the same code but other text, so a patch
whose find pattern reaches into a message, or a whole-file rewrite, no
longer matches.  For each entry that fails on the target input this tool
derives an equivalent entry from the target's own bytes:

  find/replace  the edited bytes keep their code context: the widest window
                around the edit that occurs as often in the source file as in
                the target file locates the same spot (k-th occurrence), and
                the target's own bytes around it are taken until the pattern
                is unique there.
  whole file    (expect_hex/file_hex) every edit must lie before the first
                byte where source and target differ (Loom: the code before a
                script's first message).  The target gets the same edits in
                that prefix, its own tail, and the block size recomputed.

Nothing is guessed: an entry that does not port this way is reported and
left alone.  The derived entries carry "applies_to": [target input]; with
--write the originals that fail on the target get "applies_to": [source
input] (if they name none yet), the port entries go to patches.json and the
recipe ones to the --recipe's source_patches.json.

  SCUMM64_GAME=loom-ega SCUMM64_RECIPES="reference de" \\
    python3 tools/convert/port_source_patches.py --source-unpacked DIR \\
        --source-input loom-ega-en [--recipe de] [--write]

The target is the active unpacked/ tree (its unpack_report.json input_id).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import fnmatch
import json
import sys
from pathlib import Path

TOOLS = TOOLS
sys.path.insert(0, str(TOOLS))

from game_paths import GamePaths  # noqa: E402
import source_patches as sp       # noqa: E402


def _apply_ok(data, p):
    try:
        sp._apply(data, p, p['file'])
        return True
    except SystemExit:
        return False


def _diff_span(find, repl):
    d = [i for i in range(len(find)) if find[i] != repl[i]]
    return d[0], d[-1] + 1


def _occurrences(data, pat):
    out, i = [], data.find(pat)
    while i >= 0:
        out.append(i)
        i = data.find(pat, i + 1)
    return out


def port_find_replace(p, src, dst):
    """A target entry for find/replace patch p, or (None, why)."""
    find, repl = bytes.fromhex(p['find_hex']), bytes.fromhex(p['replace_hex'])
    if p['count'] != 1:
        return None, f"count {p['count']} (only single-hit patches port)"
    pos_src = src.find(find)
    if pos_src < 0 or src.count(find) != 1:
        return None, "the source file does not hold the pattern once"
    d0, d1 = _diff_span(find, repl)
    n = len(find)
    win = None
    for s in range(n - (d1 - d0) + 1):           # trim least first
        for lt in range(s + 1):
            lo, hi = lt, n - (s - lt)
            if lo > d0 or hi < d1:
                continue
            w = find[lo:hi]
            os_, od = _occurrences(src, w), _occurrences(dst, w)
            if od and len(os_) == len(od):
                win = (lo, hi, os_, od)
                break
        if win:
            break
    if not win:
        return None, "no code window around the edit occurs alike in both files"
    lo, hi, os_, od = win
    k = os_.index(pos_src + lo)
    at = od[k]                                    # window start in dst
    a, b = at, at + (hi - lo)
    while dst.count(dst[a:b]) != 1:               # grow until unique
        if b < len(dst):
            b += 1
        if dst.count(dst[a:b]) != 1 and a > 0:
            a -= 1
        if a == 0 and b == len(dst):
            break
    f2 = dst[a:b]
    r2 = bytearray(f2)
    off = at - a - lo                             # find[i] <-> dst[at - lo + i]
    for i in range(d0, d1):
        r2[off + i] = repl[i]
    q = {k_: v for k_, v in p.items() if k_ not in ('find_hex', 'replace_hex', 'applies_to')}
    q['find_hex'], q['replace_hex'], q['count'] = f2.hex(), bytes(r2).hex(), 1
    return q, None


def port_whole_file(p, src, dst):
    exp, new = bytes.fromhex(p['expect_hex']), bytes.fromhex(p['file_hex'])
    if src != exp:
        return None, "the source file is not the patch's expected original"
    import difflib
    first = next((i for i in range(min(len(src), len(dst))) if src[i] != dst[i]
                  and i >= 4), min(len(src), len(dst)))
    ops = [o for o in difflib.SequenceMatcher(None, exp, new, autojunk=False).get_opcodes()
           if o[0] != 'equal']
    # edits past the 4-byte block size must end before the first text difference
    body = [o for o in ops if o[2] > 4 or o[1] >= 4]
    if any(o[2] > first or (o[0] == 'insert' and o[1] >= first) for o in body):
        return port_aligned(p, src, dst, body)
    end_src = max([o[2] for o in body] + [4])
    end_new = end_src + (len(new) - len(exp)) if body else 4
    if body:
        last = body[-1]
        end_new = last[4] + (end_src - last[2])
    out = bytearray(new[:end_new] + dst[end_src:])
    if dst[:4] != len(dst).to_bytes(4, 'little'):
        return None, "the target's block header is not a 4-byte LE size"
    out[0:4] = len(out).to_bytes(4, 'little')
    if _shape(bytes(out), GamePaths().game) != _shape(new, GamePaths().game):
        return None, "the port does not disassemble like the patched source"
    q = {k_: v for k_, v in p.items() if k_ not in ('expect_hex', 'file_hex', 'applies_to')}
    q['expect_hex'], q['file_hex'] = dst.hex(), bytes(out).hex()
    return q, None


def _shape(data, game):
    """A script's code, text aside: (opcode, type, jump target as an
    instruction index) per instruction, for data after its 6-byte header."""
    import scumm_reader as sr
    ins = list(sr.disasm(data[6:], game))
    at = {i['offset']: n for n, i in enumerate(ins)}
    return [(i['opcode'], i['type'], at.get(i['target'], 'OUT') if 'target' in i else None)
            for i in ins]


def port_aligned(p, src, dst, body):
    """Whole-file patch whose edits sit among the messages (SC_047): align
    source and target code (they differ only inside text), insert the same
    bytes at the aligned spots, and carry each small replacement over as a
    16-bit delta (the jump offsets the inserts moved).  Accepted only when
    the result disassembles to the patched source's instruction stream,
    every jump landing on the same instruction."""
    import difflib
    m = difflib.SequenceMatcher(None, src, dst, autojunk=False).get_matching_blocks()

    def amap(pos, end=False):
        for a, b, n in m:
            if a <= pos < a + n or (end and pos == a + n and n):
                return b + (pos - a)
        return None
    new = bytes.fromhex(p['file_hex'])
    edits = []
    for tag, i1, i2, j1, j2 in body:
        if tag == 'insert':
            # anchored on the byte before: inserts go after code bytes
            t = amap(i1 - 1)
            if t is None:
                return None, f"insert at ${i1:X} has no aligned code byte before it"
            edits.append((t + 1, t + 1, new[j1:j2]))
        elif tag == 'replace' and i2 - i1 == j2 - j1 and i2 - i1 <= 2:
            # a jump operand differs between the languages itself: anchor it
            # on the aligned code bytes either side of its 16 bits
            before, after = amap(i1 - 1), amap(i1 + 2)
            if before is None or after != before + 3:
                return None, f"replacement at ${i1:X} is not between aligned code"
            t = before + 1
            old = int.from_bytes(src[i1:i1 + 2], 'little')
            nv = int.from_bytes(new[j1:j1 + 2], 'little')
            v = (int.from_bytes(dst[t:t + 2], 'little') + nv - old) & 0xFFFF
            edits.append((t, t + 2, v.to_bytes(2, 'little')))
        else:
            return None, f"edit {tag} at ${i1:X} is neither an insert nor a short replacement"
    out = bytearray(dst)
    for a, b, rep in sorted(edits, reverse=True):
        out[a:b] = rep
    out[0:4] = len(out).to_bytes(4, 'little')
    game = GamePaths().game
    if _shape(bytes(out), game) != _shape(new, game):
        return None, "the aligned port does not disassemble like the patched source"
    q = {k_: v for k_, v in p.items() if k_ not in ('expect_hex', 'file_hex', 'applies_to')}
    q['expect_hex'], q['file_hex'] = dst.hex(), bytes(out).hex()
    return q, None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--source-unpacked', required=True,
                    help="the unpacked/ tree the patches were authored on")
    ap.add_argument('--source-input', required=True)
    ap.add_argument('--recipe', default=None,
                    help="recipe that receives the ported recipe entries")
    ap.add_argument('--write', action='store_true')
    a = ap.parse_args()
    gp = GamePaths()
    tid = gp.input_id()
    if not tid or tid == a.source_input:
        sys.exit(f"target input is {tid!r}: unpack the translation first")
    srcroot = Path(a.source_unpacked)

    def one(root, rel):
        hits = sorted(root.glob(f"DISK*/LE/{rel}"))
        return hits

    sources = [('port', gp.base / 'patches.json')]
    for rd in gp.recipe_dirs():
        sources.append((rd.name, rd / 'source_patches.json'))
    ported, failed, tagged = {}, [], []
    for owner, path in sources:
        if not path.exists():
            continue
        doc = json.loads(path.read_text())
        for i, p in enumerate(doc.get('source_patches', [])):
            if p.get('applies_to') and tid not in p['applies_to']:
                continue
            tfiles = [f for f in gp.unpacked.glob('DISK*/LE/**/*.dmp')
                      if fnmatch.fnmatchcase(sp._rel(f), p['file'])]
            if all(_apply_ok(f.read_bytes(), p) for f in tfiles) and tfiles:
                continue
            for f in tfiles:
                rel = sp._rel(f)
                s = one(srcroot, rel)
                if not s:
                    failed.append((path, i, rel, "no such file in the source tree"))
                    continue
                src, dst = s[0].read_bytes(), f.read_bytes()
                fn = port_find_replace if 'find_hex' in p else port_whole_file
                q, why = fn(p, src, dst)
                if q is None:
                    failed.append((path, i, rel, why))
                    continue
                q['file'] = rel if '*' in p['file'] or '?' in p['file'] or '[' in p['file'] else p['file']
                q['applies_to'] = [tid]
                q['_ported_from'] = f"{path.relative_to(gp.base)}#{i} ({a.source_input})"
                if not _apply_ok(dst, q):
                    failed.append((path, i, rel, "the derived entry does not apply"))
                    continue
                dest = 'port' if owner == 'port' else (a.recipe or owner)
                ported.setdefault(dest, []).append(q)
            tagged.append((path, i))
    for dest, qs in ported.items():
        print(f"{dest}: {len(qs)} entr{'y' if len(qs) == 1 else 'ies'} ported")
        for q in qs:
            print(f"  {q['file']}: {q['desc'][:70]}")
    for path, i, rel, why in failed:
        print(f"NOT PORTED {path.relative_to(gp.base)}#{i} {rel}: {why}")
    if not a.write:
        print("(dry run: --write to save)")
        return 1 if failed else 0
    if failed:
        sys.exit("not writing: some entries did not port")
    # Text edits, so a hand-formatted file keeps its layout: an applies_to
    # line before each tagged original's "file" line, the ported entries
    # appended before the array's closing bracket.
    edits = {}
    for path, i in tagged:
        edits.setdefault(path, {'tag': [], 'add': []})['tag'].append(i)
    for dest, qs in ported.items():
        path = gp.base / 'patches.json' if dest == 'port' else \
            gp.base / 'recipes' / dest / 'source_patches.json'
        edits.setdefault(path, {'tag': [], 'add': []})['add'].extend(qs)
    for path, e in edits.items():
        _edit_file(path, e['tag'], e['add'], a.source_input)
        print(f"wrote {path}")
    return 0


def _edit_file(path, tag_idx, add, source_input):
    if not path.exists():
        path.write_text(json.dumps({"source_patches": add}, indent=1,
                                   ensure_ascii=False) + "\n")
        return
    text = path.read_text()
    doc = json.loads(text)
    arr_at = text.index('"source_patches"')
    arr_at = text.index('[', arr_at)
    _, end = json.JSONDecoder().raw_decode(text[arr_at:])
    close = arr_at + end - 1                     # the array's ']'
    # entry starts: scan the array's top-level objects
    starts, depth, i, instr = [], 0, arr_at + 1, False
    while i < close:
        c = text[i]
        if instr:
            if c == '\\':
                i += 1
            elif c == '"':
                instr = False
        elif c == '"':
            instr = True
        elif c in '{[':
            if depth == 0:
                starts.append(i)
            depth += 1
        elif c in '}]':
            depth -= 1
        i += 1
    ents = doc['source_patches']
    assert len(starts) == len(ents), path
    ins = []                                      # (offset, text)
    for k in tag_idx:
        if ents[k].get('applies_to'):
            continue
        fl = text.index('"file"', starts[k])
        bol = text.rindex('\n', 0, fl) + 1       # before the "file" key: a
        indent = text[bol:fl]                     # trailing comma is always valid
        if indent.strip():                        # one-line entry: after its '{'
            ins.append((starts[k] + 1, f'"applies_to": ["{source_input}"], '))
        else:
            ins.append((bol, f'{indent}"applies_to": ["{source_input}"],\n'))
    if add:
        # the last entry's indentation, entries dumped at indent 1 inside it
        ind = text[text.rindex('\n', 0, starts[-1]) + 1:starts[-1]] if starts else '  '
        last_end = text.rindex('}', 0, close) + 1
        body = ''.join(',\n' + '\n'.join(ind + ln for ln in json.dumps(
            q, indent=1, ensure_ascii=False).split('\n')) for q in add)
        ins.append((last_end, body))
    for off, t in sorted(ins, reverse=True):
        text = text[:off] + t + text[off:]
    json.loads(text)                              # still valid
    path.write_text(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
