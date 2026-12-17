#!/usr/bin/env python3
"""Measure what attaching tools/emulator/replay_record.py costs the running game.

Why this exists: recording used to be cheap in some rooms and catastrophic in
others, and the room with a PLANTED ANIMATION was the worst case.  Measured
2026-10-06, warp held ON throughout:

    room 28 (planted pirate), before : 78.0 loops/s ->  0.8 with recorder (2%)
    room 28 (planted pirate), after  : 60.5 loops/s -> 55.1 with recorder (91%)

The absolute baseline drifts run to run (78 / 59 / 60.5) because --drive leaves
the ego somewhere slightly different; quote the RATIO, not the loops/s.

What closed it: a parse bug (the hit message was sliced before it had finished
arriving) plus pushing the cart-shadow test into VICE's own breakpoint
condition, so a shadowed hit never stops the CPU.  An apparent "ui_set_verb
storm" in the hit counts was that same parse bug, not engine behaviour.

Room 28 is still about half the speed of room 33 with no recorder attached at
all.  That is a plain engine question (planted-animation blit cost) and this
script's "no recorder" column is the way to watch it.

The clock is _perf_loop_count ($E24A, u16) -- the main-loop iteration counter.
It is the ONLY working one: Var[14], the music timer the recorder stores as
`t`, is frozen on this build.

TWO CONFOUNDS this script exists to avoid, both of which invalidated an
earlier attempt:
  * replay_play.py turns warp OFF when it exits, so anything measured after
    using it to position the ego runs at normal speed unless warp is re-armed.
  * pointing --main-prg at an empty file used to crash the recorder on
    startup, so the "no filter" arm measured a game with no recorder at all.
    Guarded now, but check the recorder's log for a traceback regardless.

Usage:
    python3 tools/perf/measure_record_cost.py                 # current room only
    python3 tools/perf/measure_record_cost.py --drive SCENARIO # position first
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import shutil
import os
import signal
import subprocess
import sys
import time

sys.path.insert(0, str(TOOLS))
from replay_record import ProxyClient
from replay_play import (write_bytes, set_bank_ram, read_block, halt, resume,
                         u16le, set_warp)

LOOP_ADDR = 0xE24A          # _perf_loop_count (u16), resolve from game.lbl if it moves
ROOM_ADDR = 0xE241          # _current_room
GATE, MODE = 0xF87C, 0xF881  # _dbg_step_gate / _dbg_step_mode (DEBUG_STEP builds)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cart", default="build/mi1-ega/cart1.crt")
    ap.add_argument("--vice", default=(os.environ.get("VICE") or shutil.which("x64sc") or "x64sc"))
    ap.add_argument("--vice-port", type=int, default=6901)
    ap.add_argument("--proxy-port", type=int, default=6902)
    ap.add_argument("--sample", type=float, default=10.0, help="seconds per sample")
    ap.add_argument("--drive", help="scenario to replay first, to position the ego")
    args = ap.parse_args()

    procs = []
    def cleanup():
        for p in procs:
            try:
                p.kill(); p.wait(timeout=5)
            except Exception:
                pass
    # Always clean up: a rig that dies before this leaks a VICE on a fixed
    # port, and the next run silently attaches to the stale one.
    import atexit; atexit.register(cleanup)

    from vice_env import display_env
    env = display_env("measure_record_cost")
    procs.append(subprocess.Popen(
        [args.vice, "+easyflashcrtwrite", "-drive8type", "0", "+drive8truedrive",
         "-remotemonitor", "-remotemonitoraddress", f"127.0.0.1:{args.vice_port}",
         args.cart],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env))
    procs.append(subprocess.Popen(
        [sys.executable, "tools/emulator/vice_proxy.py", "--listen", str(args.proxy_port),
         "--upstream", f"127.0.0.1:{args.vice_port}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    time.sleep(22)

    cli = ProxyClient("127.0.0.1", args.proxy_port)
    set_bank_ram(cli)

    def tx(fn):
        for _ in range(8):
            cli.begin_tx()
            try:
                cli.drain(0.08); cli.rxbuf.clear()
                halt(cli); r = fn(); resume(cli); return r
            except OSError:
                pass
            finally:
                cli.end_tx()
            time.sleep(0.3)
        raise RuntimeError("monitor transaction failed")

    def rate():
        a = u16le(tx(lambda: read_block(cli, LOOP_ADDR, LOOP_ADDR + 1)), 0)
        t = time.time(); time.sleep(args.sample)
        b = u16le(tx(lambda: read_block(cli, LOOP_ADDR, LOOP_ADDR + 1)), 0)
        return ((b - a) & 0xFFFF) / (time.time() - t)

    for _ in range(5):          # clear the intro
        tx(lambda: (write_bytes(cli, 0x0277, 0x26), write_bytes(cli, 0x00C6, 1)))
        time.sleep(0.6)

    if args.drive:
        print(f"[cost] positioning with {args.drive} ...", flush=True)
        subprocess.run(
            [sys.executable, "tools/emulator/replay_play.py", args.drive, "--step-gate",
             "--warp", "--no-frame-index", "--no-boot-wait", "--dedupe",
             "--step-grace", "30", "--port", str(args.proxy_port)],
            capture_output=True, text=True, timeout=240)
        tx(lambda: (write_bytes(cli, MODE, 0), write_bytes(cli, GATE, 0)))

    set_warp(cli, True)         # AFTER the drive: replay_play turns it off
    room = tx(lambda: read_block(cli, ROOM_ADDR, ROOM_ADDR))[0]
    base = rate()
    print(f"[cost] room {room}, warp ON")
    print(f"[cost]   no recorder   : {base:7.1f} loops/s")

    out = "/tmp/measure_record_cost.jsonl"
    log = "/tmp/measure_record_cost.log"
    if os.path.exists(out):
        os.remove(out)
    rec = subprocess.Popen(
        [sys.executable, "-u", "tools/emulator/replay_record.py", out,
         "--port", str(args.proxy_port)],
        stdout=open(log, "w"), stderr=subprocess.STDOUT)
    procs.append(rec)
    time.sleep(6)
    withrec = rate()
    rec.send_signal(signal.SIGINT)
    try:
        rec.wait(timeout=25)
    except subprocess.TimeoutExpired:
        rec.kill()

    text = open(log).read()
    summary = [l for l in text.splitlines() if "events written" in l]
    print(f"[cost]   with recorder : {withrec:7.1f} loops/s "
          f"({100 * withrec / base:.0f}% of baseline)")
    if summary:
        print(f"[cost]   {summary[-1].split('] ', 1)[-1]}")
    if "Traceback" in text:
        print(f"[cost]   WARNING: the recorder crashed — see {log}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
