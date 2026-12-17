#!/usr/bin/env python3
"""Pair Zak FM-Towns sound ids with Zak C64 sound ids (a draft for review).

Inputs: the C64 extraction (tools/audio/zak_c64_extract.py -> unpacked/c64/) and
the FM-Towns unpacked tree (tools/unpack/unpack_v3towns.py).  The Towns scripts are
disassembled here with `descumm -3` into unpacked/c64/towns_dis/.

Finding (2026-12-16): for most of the range the FM-Towns release kept the
C64 numbering shifted by two, Towns id = C64 id - 2 -- down to arithmetic
on ids (the Kinshasa dance computes its notes as +80 on the C64, +78 on
Towns).  So every C64 id is first tested against c-2; the call-site
context then confirms, contradicts or leaves it open.

Context per startSound/startMusic call site:
  room   storage room of the containing script (both versions number rooms
         and objects alike; global script numbers differ)
  obj    the containing object (object verb scripts)
  texts  normalised strings within +-WIN lines of the call
Score(a, b) = 3 per shared string (or a word-overlap fraction), +1 same
room, +2 same object.  For each C64 id the mean best score against every
Towns id ranks the candidates.

Output (unpacked/c64/):
  sound_match_report.txt   per C64 id: c-2 evidence, top candidates, sites
  sound_match_draft.json   {"towns_id": {"c64": id, "basis": ...}} --
                           basis "offset+context", "offset+room" (same
                           storage room), "offset", "context" or
                           absent (unresolved), or "ear": the by-ear
                           decisions in the active recipe's c64_sounds.json
                           (pairs, plus the "added" ids its source patches
                           start; towns_only ids are left out).

  python3 tools/audio/zak_c64_sound_match.py [--no-disasm]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import collections
import glob
import json
import os
import re
import shutil
import subprocess
import sys

HERE = str(TOOLS)
sys.path.insert(0, HERE)
from game_paths import GamePaths  # noqa: E402

WIN = 12
OFFSET = 2
CALL = re.compile(r'\b(startSound|startMusic)\((\d+)\)')
STR = re.compile(r'"((?:[^"\\]|\\.)*)"')


def norm(s):
    s = re.sub(r'\\x[0-9A-Fa-f]{2}|\\[0-9]{3}', ' ', s)
    s = ' '.join(re.sub(r'[^a-z ]', '', s.lower()).split())
    return s if len(s) >= 8 else None


def words(texts):
    return {w for t in texts for w in t.split() if len(w) > 3}


def towns_disasm(le, out):
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    fails = []
    for p in sorted(glob.glob(os.path.join(le, 'LF_*', '**', '*.dmp'), recursive=True)):
        rel = os.path.relpath(p, le)
        m = re.match(r'LF_(\d+)/(?:SC_(\d+)\.dmp|RO/scripts/(EN|EX|LS_\d+)\.dmp|'
                     r'RO/objects/(\d+)_[^/]*/OC\.dmp)$', rel)
        if not m:
            continue
        lf, sc, rs, ob = m.groups()
        key = 'LF_%s_%s' % (lf, 'SC_' + sc if sc else rs if rs else 'o' + ob)
        r = subprocess.run(['descumm', '-3', p], capture_output=True, text=True, errors='replace')
        open(os.path.join(out, key + '.txt'), 'w').write(r.stdout + r.stderr)
        if r.returncode:
            fails.append(key)
    return fails


def sites(files):
    out = []
    for key, path, room, obj in files:
        lines = open(path, errors='replace').read().splitlines()
        strs = [[norm(m) for m in STR.findall(ln)] for ln in lines]
        for i, ln in enumerate(lines):
            for m in CALL.finditer(ln):
                lo, hi = max(0, i - WIN), min(len(lines), i + WIN + 1)
                out.append(dict(key=key, line=i, id=int(m.group(2)), room=room, obj=obj,
                                texts={t for j in range(lo, hi) for t in strs[j] if t},
                                src=ln.strip()))
    return out


def c64_files(c64):
    idx = json.load(open(os.path.join(c64, 'index.json')))
    res = []
    for p in sorted(glob.glob(os.path.join(c64, 'dis', '*.txt'))):
        k = os.path.basename(p)[:-4]
        m = re.match(r'g(\d+)$', k)
        if m:
            res.append((k, p, idx['scripts'][str(int(m.group(1)))]['room'], None))
            continue
        m = re.match(r'r(\d+)_(?:o(\d+)_v..|entry|exit)$', k)
        res.append((k, p, int(m.group(1)), int(m.group(2)) if m.group(2) else None))
    return res, {int(k): v['room'] for k, v in idx['sounds'].items()}


def towns_files(dis, le):
    res = []
    for p in sorted(glob.glob(os.path.join(dis, '*.txt'))):
        k = os.path.basename(p)[:-4]
        m = re.match(r'LF_(\d+)_(?:o(\d+)$)?', k)
        res.append((k, p, int(m.group(1)), int(m.group(2)) if m.group(2) else None))
    sroom = {int(d.rsplit('_', 1)[1]): int(d.split('LF_')[1][:3])
             for d in glob.glob(os.path.join(le, 'LF_*', 'SO_*'))}
    return res, sroom


def score(a, b):
    shared = a['texts'] & b['texts']
    s = 3.0 * len(shared)
    if not shared and a['texts'] and b['texts']:
        wa, wb = words(a['texts']), words(b['texts'])
        if wa and wb:
            s += 2.0 * len(wa & wb) / min(len(wa), len(wb))
    if a['room'] == b['room']:
        s += 1.0
    if a['obj'] is not None and a['obj'] == b['obj']:
        s += 2.0
    return s


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--no-disasm', action='store_true',
                    help='reuse unpacked/c64/towns_dis/')
    args = ap.parse_args()
    gp = GamePaths('zak-towns')
    c64 = str(gp.unpacked / 'c64')
    le = str(gp.unpacked / 'DISK01' / 'LE')
    tdis = os.path.join(c64, 'towns_dis')
    if not os.path.exists(os.path.join(c64, 'index.json')):
        sys.exit('run tools/audio/zak_c64_extract.py first')
    if not args.no_disasm:
        fails = towns_disasm(le, tdis)
        if fails:
            print('descumm -3 failed on:', ' '.join(fails))

    cf, csr = c64_files(c64)
    tf, tsr = towns_files(tdis, le)
    cs, ts = sites(cf), sites(tf)
    by_t = collections.defaultdict(list)
    for b in ts:
        by_t[b['id']].append(b)
    c_ids = sorted({a['id'] for a in cs})

    rows, draft = [], {}
    for c in c_ids:
        A = [a for a in cs if a['id'] == c]
        mean = {t: sum(max(score(a, b) for b in B) for a in A) / len(A) for t, B in by_t.items()}
        cand = sorted(mean.items(), key=lambda x: -x[1])[:3]
        t_off = c - OFFSET
        off_ok = t_off in by_t
        off_s = mean.get(t_off, 0.0)
        room_ok = csr.get(c) is not None and csr.get(c) == tsr.get(t_off)
        best_t, best_s = cand[0]
        if off_ok and (best_t == t_off or off_s >= best_s - 0.5 or room_ok or best_s < 2.0):
            # the offset wins unless the context clearly points elsewhere
            basis = ('offset+context' if off_s >= 2.0 else
                     'offset+room' if room_ok else 'offset')
            pick = t_off
        elif best_s >= 4.0:
            basis, pick = 'context', best_t
        else:
            basis, pick = None, None
        rows.append((c, A, cand, t_off, off_ok, off_s, room_ok, basis, pick))
        if pick is not None and (str(pick) not in draft or basis == 'offset+context'):
            draft[str(pick)] = {'c64': c, 'basis': basis}

    # By-ear decisions (the recipe's c64_sounds.json) override the guesses.
    review_path = gp.recipe_file('c64_sounds.json')
    review = json.load(open(review_path)) if review_path.exists() else {}
    ear = dict(review.get('pairs', {}), **review.get('added', {}))
    for t, v in ear.items():
        draft[t] = {'c64': v['c64'], 'basis': 'ear'}
    for t in review.get('towns_only', {}):
        draft.pop(t, None)
    heard = {}
    for t, v in ear.items():
        heard.setdefault(v['c64'], int(t))
    rows = [r if r[0] not in heard else r[:7] + ('ear', heard[r[0]]) for r in rows]

    mapped_t = {int(k) for k in draft}
    with open(os.path.join(c64, 'sound_match_report.txt'), 'w') as f:
        f.write('C64 ids started by script: %d; Towns ids: %d; drafted: %d\n'
                'basis counts: %s\n\n' % (
                    len(c_ids), len(by_t), len(draft),
                    dict(collections.Counter(r[7] or 'UNRESOLVED' for r in rows))))
        for c, A, cand, t_off, off_ok, off_s, room_ok, basis, pick in rows:
            f.write('C64 %3d (stored room %s, %d sites): c-2=%d %s ctx %.1f%s | best %s -> %s\n' % (
                c, csr.get(c), len(A), t_off, 'started' if off_ok else 'NOT started',
                off_s, ' same-room' if room_ok else '',
                ', '.join('%d:%.1f' % x for x in cand),
                '%s (%s)' % (pick, basis) if basis else 'UNRESOLVED'))
            for a in A[:3]:
                f.write('      %s:%d  %s  %s\n' % (a['key'], a['line'], a['src'][:44],
                                                  sorted(a['texts'])[:1]))
        f.write('\nTowns ids started but not drafted: %s\n'
                % sorted(t for t in by_t if t not in mapped_t))
    json.dump(dict(sorted(draft.items(), key=lambda x: int(x[0]))),
              open(os.path.join(c64, 'sound_match_draft.json'), 'w'), indent=1)
    print('zak_c64_sound_match: %d C64 ids, %d drafted; report in %s'
          % (len(c_ids), len(draft), os.path.join(c64, 'sound_match_report.txt')))


if __name__ == '__main__':
    main()
