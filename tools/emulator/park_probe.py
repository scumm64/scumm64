#!/usr/bin/env python3
"""High-powered determinism probe for the DEBUG_STEP settle park.

From ONE snapshot, repeatedly: restore, arm the settle-based gate inside the
same halted window, let it run, and record the pass count and RNG state at the
park.  If the park is deterministic every trial reports the same pair.  This
beats comparing full replays: ~12 trials in a couple of minutes, and it tests
exactly the thing suspected of leaking rather than a whole scenario.

A .vsf pins the BUILD: it restores MAIN's code out of RAM, so an anchor made
before a rebuild silently runs the old engine.  Regenerate it after every
`make`.

Measured with it (2026-10-06): 12/12 identical on both the shipping-pacing
build (park at loop 391, rng $de) and the nominal-_frame_elapsed build (393,
$f5).  That is what disproved "the settle park is wall-clock" -- and it
doubles as the rig's positive control, because park 1's rng is exactly what
replay_play.py reports for event 1.

    TRIALS=n  SNAP=path  python3 tools/emulator/park_probe.py
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import atexit, os, subprocess, sys, time
import shutil
sys.path.insert(0, 'tools')
from replay_record import ProxyClient, lookup_addr
from replay_play import (write_bytes, set_bank_ram, read_block, halt, resume,
                         u16le, read_rng_state, set_warp)

VICE_PORT, PROXY_PORT = 7101, 7102
SNAP = os.environ.get("SNAP", "/tmp/sf2_anchor.vsf")
TRIALS = int(os.environ.get("TRIALS", "12"))
LBL = "src/game.lbl"
GATE  = lookup_addr(LBL, "_dbg_step_gate")
GRACE = lookup_addr(LBL, "_dbg_step_grace")
MODE  = lookup_addr(LBL, "_dbg_step_mode")
LOOP  = lookup_addr(LBL, "_perf_loop_count")
ROOM  = lookup_addr(LBL, "_current_room")
print(f"[probe] gate=${GATE:04x} grace=${GRACE:04x} mode=${MODE:04x} "
      f"loop=${LOOP:04x}  snap={SNAP}  trials={TRIALS}", flush=True)

procs = []
atexit.register(lambda: [p.kill() for p in procs if p.poll() is None])
from vice_env import display_env
env = display_env("park_probe")
procs.append(subprocess.Popen(
    [(os.environ.get("VICE") or shutil.which("x64sc") or "x64sc"), "+easyflashcrtwrite", "-drive8type", "0",
     "+drive8truedrive", "-remotemonitor", "-remotemonitoraddress",
     f"127.0.0.1:{VICE_PORT}", "build/mi1-ega/cart1.crt"],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env))
procs.append(subprocess.Popen(
    [sys.executable, "tools/emulator/vice_proxy.py", "--listen", str(PROXY_PORT),
     "--upstream", f"127.0.0.1:{VICE_PORT}"],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
time.sleep(20)
cli = ProxyClient("127.0.0.1", PROXY_PORT)
set_bank_ram(cli)
set_warp(cli, True)

def tx(fn):
    for _ in range(8):
        cli.begin_tx()
        try:
            cli.drain(0.08); cli.rxbuf.clear(); halt(cli); r = fn(); resume(cli); return r
        except OSError: pass
        finally: cli.end_tx()
        time.sleep(0.3)
    raise RuntimeError("tx failed")

results = []
for t in range(TRIALS):
    # restore + arm in ONE halted window, exactly as replay_play --from-snapshot
    def restore():
        cli.cmd_collect(f'undump "{SNAP}"', prompts=1, timeout=30.0)
        cli.cmd_collect("bank ram", prompts=1, timeout=2.0)
        write_bytes(cli, MODE, 0)        # settle-based park
        write_bytes(cli, GRACE, 30)
        write_bytes(cli, GATE, 3)        # arm fresh
    tx(restore)
    deadline = time.time() + 30
    parked = False
    while time.time() < deadline:
        if tx(lambda: read_block(cli, GATE, GATE))[0] == 2:
            parked = True; break
        time.sleep(0.05)
    if not parked:
        print(f"[probe] trial {t}: never parked", flush=True); continue
    loop, rng, room = tx(lambda: (u16le(read_block(cli, LOOP, LOOP + 1), 0),
                                  read_rng_state(cli),
                                  read_block(cli, ROOM, ROOM)[0]))
    results.append((loop, rng))
    print(f"[probe] trial {t:2}: park at loop={loop:5}  rng={rng:02x}  room={room}",
          flush=True)

import collections
c = collections.Counter(results)
print(f"\n[probe] {len(results)} trials, {len(c)} distinct outcomes")
for (loop, rng), n in c.most_common():
    print(f"[probe]   loop={loop:5} rng={rng:02x}  x{n}")
loops = sorted({l for l, _ in results})
print(f"[probe] VERDICT: park pass {'CONSTANT' if len(loops)==1 else 'VARIES'} "
      f"({loops[0]}..{loops[-1]}, spread {loops[-1]-loops[0]});  "
      f"rng {'CONSTANT' if len({r for _, r in results})==1 else 'VARIES'}")
