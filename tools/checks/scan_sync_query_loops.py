#!/usr/bin/env python3
"""Flag query opcodes sitting inside a yield-free backward loop.

WHY: a query that resolves SYNCHRONOUSLY cannot observe a value that only
changes in the game loop or in another script.  A backward branch whose body
contains such a query and no yield point is therefore a spin — the VM tick
never ends, and the machine hard-hangs.  This is the room-35 getOwn pathology
generalised into a check that can be run against every script before converting a channel.

Use it before converting any query to a synchronous opcode.

    python3 tools/checks/scan_sync_query_loops.py                 # phase 3-4 channels
    python3 tools/checks/scan_sync_query_loops.py --set shipped   # re-check phases 1-2
    python3 tools/checks/scan_sync_query_loops.py --set control   # POSITIVE CONTROL

ALWAYS run --set control first.  It reclassifies getOwn as a query, and must
report the room-41 kitchen LS_213 loop.  If it reports CLEAN, the scanner is
broken and a clean result from the other modes means nothing.  (Two earlier
versions of this script silently decoded 0.6% of the game and reported
CLEAN — see memory/feedback_null_result_needs_positive_control.md.)

A hit is a CANDIDATE, not a bug.  Read the disassembly and classify it:
  * rejection sampling — `do { x = rand() } while (query(x) != k)`.  The
    query's value is constant across iterations and the exit depends on RAND,
    so it terminates.  Safe, and identical to real SCUMM, where these queries
    are synchronous too.
  * poll-with-yield — the back-branch target decodes as a YIELD.  Watch for a
    target that lands INSIDE the previous instruction's operand: SC_075 jumps
    to the $80 high byte of `Bit[32768]`, which the VM executes as YIELD.
  * genuine spin — the loop performs an action the GAME LOOP must apply
    (a queued PUTACTOR, a walk step) and then re-queries.  UNSAFE: do not
    convert that channel.  Room 85 melee LS_202 is the worked example.

  * out-of-block branch — the back-branch target lies OUTSIDE the
    disassembler block the query is in, so yields at the target are invisible
    to this scanner and it reports a loop that does yield.  Room 2
    script_at_689 is the worked example: it branches back to $028D, whose
    WALKTO + WAIT_ACTOR live in a different block.  Check the target offset
    before believing a hit.

Reads tools/convert/disasm_mi64.py output rather than raw bytecode: the opcode
encoding has enough variable-width families that a hand-rolled walker
desyncs immediately.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse, glob, json, os, re, subprocess, sys, tempfile
from collections import defaultdict

ROOT = str(ROOT)
DISASM = os.path.join(ROOT, 'tools', 'convert/disasm_mi64.py')

LINE = re.compile(r'^\s*([0-9A-F]{4}):\s+(?:[0-9A-F]{2} )+\s*([A-Z_0-9]+)')
TGT  = re.compile(r'->\s*L_([0-9A-F]{4})')
HDR  = re.compile(r'^; === (.+?) ===')

BRANCH = {'JMP', 'JZ', 'JNZ'}
YIELDS = {'YIELD', 'STOP', 'STOP_SCRIPT', 'DELAY', 'DELAY_VAR', 'WAIT_MESSAGE',
          'WAIT_ACTOR', 'WAIT_SENTENCE', 'WAIT_CAMERA', 'CUTSCENE', 'ENDCUTSCENE',
          'WALKTO', 'WALKTOACTOR', 'WALKOBJ', 'LDROOM', 'LDROOM_EGO',
          'DLG_WAIT', 'DIALOGUE_WAIT', 'START_DLG'}
GETOWN  = {'GETOWN', 'GETOWN_VAR'}
SETS = {
    'phase34': {'GETACTX', 'GETACTY', 'GETACTX_V', 'GETACTY_V', 'GETACTROOM',
                'GETACTWALKBOX', 'GETACTMOVING', 'GETACTMOVING_V', 'GETDIST',
                'GETVERBENTRY'},
    'shipped': {'GETSTATE', 'GETSTATE_VAR', 'CLASSOFIS', 'FINDOBJ', 'FINDOBJ_V',
                'FINDINV', 'INVCOUNT', 'GETINVCOUNT'},
    'control': GETOWN,
}

def disasm_rooms(game):
    for f in sorted(glob.glob(f'{ROOT}/data/{game}/rooms/*/scripts.json')):
        room = os.path.basename(os.path.dirname(f))
        r = subprocess.run([sys.executable, DISASM, '--gaps', f],
                           capture_output=True, text=True)
        if r.returncode == 0:
            yield re.sub(r'^; === ', f'; === {room}: ', r.stdout, flags=re.M)

def disasm_globals(game):
    gdir = f'{ROOT}/data/{game}/global_scripts'
    gi = json.load(open(f'{gdir}/index.json'))
    blob = open(f'{gdir}/global_scripts.bin', 'rb').read()
    first = min(e['bank'] for e in gi.values())
    with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as tf:
        tmp = tf.name
    for num, e in sorted(gi.items(), key=lambda kv: int(kv[0])):
        st = (e['bank'] - first) * 16384 + e['offset']
        json.dump({"bytecode": list(blob[st:st + e['bytecode_size']]), "messages": [],
                   "local_scripts": [{"script_num": 200, "offset": 0}],
                   "object_scripts": [], "entry_script": None, "exit_script": None},
                  open(tmp, 'w'))
        r = subprocess.run([sys.executable, DISASM, '--script', 'LS_200', tmp],
                           capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            # Each global MUST become its own block: they all carry the same
            # "LS_200" header, and letting them share one block lets a branch
            # in one script pair with a query (or a yield) in another.
            yield re.sub(r'^; === .*? ===$', f'; === SC_{int(num):03d} ===',
                         r.stdout, flags=re.M)
    os.unlink(tmp)

def scan(texts, queries, yields_):
    blocks = defaultdict(list)
    name = '?'
    for text in texts:
        for ln in text.splitlines():
            h = HDR.match(ln)
            if h:
                name = h.group(1)
                continue
            m = LINE.match(ln)
            if not m:
                continue
            t = TGT.search(ln)
            blocks[name].append((int(m.group(1), 16), m.group(2),
                                 int(t.group(1), 16) if t else None))
    hits, nq, nback = [], 0, 0
    for name, ops in blocks.items():
        qat = {o: mn for o, mn, _ in ops if mn in queries}
        yat = {o for o, mn, _ in ops if mn in yields_}
        nq += len(qat)
        for o, mn, t in ops:
            if mn not in BRANCH or t is None or t >= o:
                continue
            nback += 1
            body = sorted((x, qat[x]) for x in qat if t <= x < o)
            if body and not any(t <= y < o for y in yat):
                hits.append((name, t, o, body))
    return hits, len(blocks), nq, nback

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--set', default='phase34', choices=sorted(SETS))
    ap.add_argument('--game', default=os.environ.get('SCUMM64_GAME', os.environ.get('MI64_GAME', 'mi1-ega')))
    a = ap.parse_args()

    queries = SETS[a.set]
    yields_ = (YIELDS | GETOWN) - queries       # getOwn still parks: it yields
    texts = list(disasm_rooms(a.game)) + list(disasm_globals(a.game))
    hits, nblocks, nq, nback = scan(texts, queries, yields_)

    print(f"[{a.set}] {nblocks} scripts, {nq} query sites, {nback} backward branches")
    if not hits:
        print(f"  CLEAN: no {a.set} query inside a yield-free backward loop.")
        if a.set == 'control':
            print("  !! CONTROL MUST NOT BE CLEAN — the scanner is broken; "
                  "do not trust any other mode.")
            return 2
        return 0
    print(f"  *** {len(hits)} candidate loop(s) — read each one, see module docstring ***")
    for n, t, s, qs in hits:
        print(f"   {n}: loop [${t:04X}..${s:04X}] -> " +
              ", ".join(f"{m}@${o:04X}" for o, m in qs))
    return 1

if __name__ == '__main__':
    sys.exit(main())
