#!/usr/bin/env python3
"""
replay_transcribe.py — turn an input-model recording into a gated-boot one.

A recording made after a free-running boot (or from a VICE snapshot) can't
be replayed exactly on another build.  This
replays its inputs onto the DETERMINISTIC boot instead, adjusting an input's
timing where the run stops matching the recording, and writes the run out as
a new recording whose anchor says `boot.gated` -- so replay_play.py replays
it exactly, on any build.

Everything runs under replay_boot.HardPark (the machine only moves when a
breakpoint run takes it to a given pass), so the run is deterministic and a
VICE snapshot taken after each input is a valid checkpoint to retry from.

    --prefix "input:2,0,0,174,120;dialogue:2;dialogue:0"
        inputs to play BEFORE the recording's events, for what the player did
        between the boot and the recorder attaching (take 3: Largo's toll
        scene).  Each fires when the game is ready for it (a dialogue when its
        menu is complete; an input on the next quiet pass).
    --no-boot-skip
        boot without skipping the intro (take 3's player watched it).

On a mismatch before event i (room or inventory, as replay_state
compare_state scores them) it goes back to the checkpoint after the previous
input and fires that input DELTAS passes later/earlier, then the one before;
it gives up at the first event no adjustment explains and says so.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import shutil
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, str(TOOLS))
import replay_record as rr          # noqa: E402
import replay_state as rs           # noqa: E402
import replay_boot as rb            # noqa: E402

KBD_BUF_0, KBD_KEYNUM = 0x0277, 0x00C6
KEY_INPUT, KEY_DLG = 0x5E, 0x25     # '^' ui_debug_input, '%' dialogue choice
DLG_MODE, DLG_COUNT = 0x02DA, 0x02DB
DLG_MSG_IDS = 0x02E2                # dialogue.h dlg_msg_ids[6] (DLG_STATE_BASE + 8)
DELTAS = (8, -8, 16, -16, 32, -32, 64, -64, 128)


class Run:
    def __init__(self, client, lbl, args):
        self.c, self.lbl, self.args = client, lbl, args
        self.room_addr = rr.lookup_addr(lbl, "_current_room")
        self.ax = rr.lookup_addr(lbl, "_actor_x")
        self.ay = rr.lookup_addr(lbl, "_actor_y")
        self.walking = rr.lookup_addr(lbl, "_walking")
        self.cur_x, self.cur_y = rr.resolve_cursor_addrs(lbl, args.romcall_h)
        self.park = None
        self.loop = 0

    # -- machine (always STOPPED between calls) --------------------------------
    def rd(self, a, n=1):
        return rr.read_block(self.c, a, a + n - 1)

    def run_to(self, p):
        self.loop = self.park.run_to(p)
        return self.loop

    def step(self, n=1):
        return self.run_to((self.loop + n) & 0xFFFF)

    def live(self):
        obj = rs.read_obj_halted(self.c)
        x = self.rd(self.ax, 2)
        return {"room": self.rd(self.room_addr)[0], "obj": obj, "inv": rs.inv_of(obj),
                "ego": [x[0] | (x[1] << 8), self.rd(self.ay)[0]],
                "cut": self.rd(0xCFA5)[0], "rng": None,
                "dlg": self.rd(DLG_COUNT)[0], "dlg_mode": self.rd(DLG_MODE)[0]}

    def poke_cursor(self, x, y):
        rr.write_bytes(self.c, self.cur_x, x & 0xFF, (x >> 8) & 0xFF)
        rr.write_bytes(self.c, self.cur_y, y & 0xFF, 0)

    def fire_input(self, area, code, mode, cur, vm=None):
        """`vm` = the recorded room position (vmx, vmy): for a scene click
        (replay.json world_click_areas) aim at it through the LIVE camera, as
        replay_play.dispatch_input does -- the camera here need not be the
        recording's -- unless the mouse globals are stale (y offset off)."""
        if (cur and cur[0] is not None and vm and vm[0] is not None
                and area in (rs.replay_facts().get("world_click_areas") or [])):
            vmx_a = rr.VAR_VMX
            lc = self.rd(self.cur_x, 4)
            lm = self.rd(vmx_a, 2) + self.rd(rr.VAR_VMY, 2)
            ox = (lm[0] | (lm[1] << 8)) - (lc[0] | (lc[1] << 8))
            oy = (lm[2] | (lm[3] << 8)) - (lc[2] | (lc[3] << 8))
            if oy == vm[1] - cur[1]:
                cur = [vm[0] - ox, vm[1] - oy]
        if cur and cur[0] is not None:
            self.poke_cursor(cur[0], cur[1])
        rr.write_bytes(self.c, KBD_BUF_0, KEY_INPUT, area & 0xFF, code & 0xFF,
                       (code >> 8) & 0xFF, mode & 0xFF)
        rr.write_bytes(self.c, KBD_KEYNUM, 1)

    def fire_dialogue(self, idx, msg_id=None):
        """'%' + option index; the recorded LINE wins over its position when the
        live menu lists it elsewhere (dispatch_dialogue's rule)."""
        if msg_id is not None:
            ids = list(self.rd(DLG_MSG_IDS, 6))
            if msg_id in ids[:self.rd(DLG_COUNT)[0]] and msg_id not in (254, 255):
                idx = ids.index(msg_id)
        rr.write_bytes(self.c, KBD_BUF_0, KEY_DLG, idx & 0xFF)
        rr.write_bytes(self.c, KBD_KEYNUM, 1)

    def dump(self, path):
        self.c.cmd_collect(f'dump "{path}"', prompts=1, timeout=60.0)

    def undump(self, path):
        self.c.cmd_collect(f'undump "{path}"', prompts=1, timeout=60.0)
        self.c.cmd_collect("bank ram", prompts=1, timeout=2.0)
        b = self.rd(self.park.loop_addr, 2)
        self.loop = b[0] | (b[1] << 8)


def parse_prefix(s):
    out = []
    for part in (s or "").split(";"):
        part = part.strip()
        if not part:
            continue
        kind, _, rest = part.partition(":")
        vals = [int(v) for v in rest.split(",")]
        if kind == "input":
            out.append({"kind": "input", "area": vals[0], "code": vals[1], "mode": vals[2],
                        "cur": [vals[3], vals[4]]})
        elif kind == "dialogue":
            out.append({"kind": "dialogue", "dlg_index": vals[0]})
        else:
            raise SystemExit(f"--prefix: unknown kind {kind!r}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("input")
    ap.add_argument("output", nargs="?", default=None,
                    help="write the run as a gated recording here (optional)")
    ap.add_argument("--crt", required=True)
    ap.add_argument("--lbl", default=rr.LBL_DEFAULT)
    ap.add_argument("--main-prg", default=rr.MAIN_PRG_DEFAULT)
    ap.add_argument("--romcall-h", default=rr.ROMCALL_H_DEFAULT)
    ap.add_argument("--vice", default=(os.environ.get("VICE") or shutil.which("x64sc") or "x64sc"))
    ap.add_argument("--port", type=int, default=0,
                    help="VICE monitor port (proxy = port+1); default: a free pair")
    ap.add_argument("--disk", default=None, metavar="D64",
                    help="attach a COPY of this disk image on drive 8 (KERNAL "
                         "traps, no true drive): a hub cart boots from the travel "
                         "save on it and deletes the save, so every run gets its "
                         "own copy and the original is never touched")
    ap.add_argument("--saves", nargs="+", default=[], metavar="FILE",
                    help="copy these save files (mi64.savN) into the run's own "
                         "directory and give VICE drive 8 on it (KERNAL traps, "
                         "the host directory as the disk)")
    ap.add_argument("--launch-args", default="",
                    help="extra raw VICE args (quoted string)")
    ap.add_argument("--prefix", default="")
    ap.add_argument("--no-boot-skip", action="store_true")
    ap.add_argument("--lead", type=int, default=30,
                    help="passes between the prefix settling and the first event")
    ap.add_argument("--room-budget", type=int, default=3000,
                    help="passes a recorded room change may take to happen")
    ap.add_argument("--verify", action="store_true",
                    help="replay a GATED recording exactly (its own boot record, its "
                         "passes, no prefix/shift/wait) and score every event, the RNG "
                         "included: PASS or the first event that differs.  OUTPUT unused")
    ap.add_argument("--keep", action="store_true",
                    help="at the end leave VICE (windowed, warp off) and the proxy "
                         "running from the replay's end state")
    ap.add_argument("--max-events", type=int, default=0)
    ap.add_argument("--wait-state", type=int, default=1500, metavar="PASSES",
                    help="before an input, wait up to this many passes for the "
                         "objects the next event changes to be in their recorded state")
    args = ap.parse_args(argv)
    # A gated recording (this tool's own output, or replay_record --gated-boot)
    # carries its boot: replay it from the same boot, no prefix, no lead.
    st = os.path.splitext(args.input)[0] + ".state.json"
    try:
        b = (json.load(open(st)).get("boot") or {}) if os.path.exists(st) else {}
    except (OSError, ValueError):
        b = {}
    args.source_gated = bool(b.get("gated"))
    if b.get("disk") and not args.disk and not args.saves:
        # a fragmented-session segment: its input disk sits next to it
        args.disk = os.path.join(os.path.dirname(os.path.abspath(args.input)), b["disk"])
        if not os.path.exists(args.disk):
            ap.error(f"the recording boots from {b['disk']}, which is not next to it")
    if args.source_gated and not args.verify:
        if args.prefix:
            ap.error("--prefix is for recordings made after a free-running boot; "
                     "this one is gated (its prefix is in it)")
        args.no_boot_skip = not b.get("skip", True)
        args.lead = 0

    if not args.port:
        import socket
        for _ in range(50):
            with socket.socket() as a:
                a.bind(("127.0.0.1", 0))
                p = a.getsockname()[1]
            if p < 65000:
                try:
                    with socket.socket() as b2:
                        b2.bind(("127.0.0.1", p + 1))
                    args.port = p
                    break
                except OSError:
                    pass
    tmp = os.environ.get("TMPDIR", "/tmp")
    ck_dir = os.path.join(tmp, f"transcribe_{os.getpid()}")
    os.makedirs(ck_dir, exist_ok=True)
    # Drive 8: none, or a per-run copy of the saves (a hub cart deletes the
    # travel save it boots from, so the inputs must survive the run).
    import shlex
    import shutil
    drive = ["-drive8type", "0", "+drive8truedrive"]
    run_dir = None
    if args.disk or args.saves:
        run_dir = os.path.join(ck_dir, "drive8")
        os.makedirs(run_dir, exist_ok=True)
        drive = ["-trapdevice8", "-drive8type", "1541", "+drive8truedrive"]
        for f in args.saves:
            shutil.copy(f, run_dir)
        if args.disk:
            d = os.path.join(run_dir, os.path.basename(args.disk))
            shutil.copy(args.disk, d)
            drive += ["-8", d]
        print(f"[transcribe] drive 8: {'disk ' + os.path.basename(args.disk) if args.disk else 'host dir'}"
              f"{' + ' + ', '.join(map(os.path.basename, args.saves)) if args.saves else ''}"
              f" (copies in {run_dir})", flush=True)
    vice = subprocess.Popen([os.path.abspath(args.vice), *([] if args.keep else ["-console"]),
                             *rb.launch_args(), "-warp",
                             "+easyflashcrtwrite", *drive, *shlex.split(args.launch_args),
                             "-remotemonitor", "-remotemonitoraddress", f"127.0.0.1:{args.port}",
                             os.path.abspath(args.crt)], stdout=open(os.path.join(ck_dir, "vice.log"), "w"),
                            stderr=subprocess.STDOUT, cwd=run_dir or None,
                            env=__import__("vice_env").display_env("transcribe"))
    time.sleep(3)
    prox = subprocess.Popen([sys.executable, os.path.join(str(TOOLS), "emulator/vice_proxy.py"),
                             "--listen", str(args.port + 1), "--upstream", f"127.0.0.1:{args.port}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)
    keep = False
    try:
        rc = transcribe(args, ck_dir)
        keep = args.keep
        return rc
    finally:
        for f in os.listdir(ck_dir):             # checkpoints: ~1 MB per input
            if f.endswith(".vsf"):
                try:
                    os.remove(os.path.join(ck_dir, f))
                except OSError:
                    pass
        if keep:
            # Hand the machine to the player where the replay ended: no
            # breakpoints, warp off, running.  VICE and the proxy stay up
            # (replay_record.py --port <proxy> can record the next chunk).
            try:
                c = rr.ProxyClient("127.0.0.1", args.port + 1)
                rr.halt(c)
                c.cmd_collect("del", prompts=1, timeout=5.0)
                c.cmd_collect("warp off", prompts=1, timeout=5.0)
                c.send("x")
                c.drain(0.2)
                c.close()
            except Exception as e:                       # noqa: BLE001
                print(f"[transcribe] --keep handoff: {e}", flush=True)
            print(f"[transcribe] left running for you: VICE pid {vice.pid}, monitor "
                  f":{args.port}, proxy :{args.port + 1} (pid {prox.pid})", flush=True)
        else:
            prox.kill()
            vice.kill()


def verify(args, c, run):
    """Hard-park replay of a gated recording: every input at its recorded pass
    (+ the live-vs-recorded boot offset), the state scored at each one --
    room, inventory, ego position and the DEBUG_RNG byte must all agree."""
    st = json.load(open(os.path.splitext(args.input)[0] + ".state.json"))
    b = st.get("boot") or {}
    if not b.get("gated"):
        print("[verify] not a gated recording", flush=True)
        return 2
    boot = rb.gated_boot(c, args.lbl, prg=args.main_prg, skip=b.get("skip", True),
                         timeout=3600.0)
    run.park, run.loop = boot["park"], boot["loop"]
    off = (boot["loop"] - b["loop"]) & 0xFFFF
    events = [json.loads(l) for l in open(args.input)]
    expected = rs.expected_obj_tables(events)
    bad = 0
    for i, ev in enumerate(events):
        for cx, x, y in ev.get("path") or []:
            pt = (cx + off) & 0xFFFF
            if 0 < ((pt - run.loop) & 0xFFFF) < 0x8000:
                run.run_to(pt)
            run.poke_cursor(x, y)
        tgt = (ev["loop"] - (0 if ev["kind"] in ("room", "end") else 1) + off) & 0xFFFF
        if 0 < ((tgt - run.loop) & 0xFFFF) < 0x8000:
            run.run_to(tgt)
        lv = run.live()
        c.cmd_collect("bank io", prompts=1, timeout=2.0)
        rng = run.rd(rb.DEBUG_RNG_STATE)[0]
        c.cmd_collect("bank ram", prompts=1, timeout=2.0)
        problems = []
        if lv["room"] != ev["room"]:
            problems.append(f"room {lv['room']} vs {ev['room']}")
        if sorted(lv["inv"]) != sorted(ev.get("inv") or []):
            problems.append(f"inv {lv['inv']} vs {ev.get('inv')}")
        if ev.get("ego") and lv["ego"] != ev["ego"]:
            problems.append(f"ego {lv['ego']} vs {ev['ego']}")
        if ev.get("rng") is not None and rng != ev["rng"] and not os.environ.get("VERIFY_NO_RNG"):
            problems.append(f"rng ${rng:02x} vs ${ev['rng']:02x}")
        if expected[i] is not None and lv["obj"] != expected[i]:
            n = sum(1 for k in range(0, len(lv["obj"]), 2) if lv["obj"][k:k + 2] != expected[i][k:k + 2])
            problems.append(f"{n} object(s) differ")
        if problems:
            bad += 1
            print(f"[verify] event {i + 1}/{len(events)} ({ev['kind']}, pass {run.loop}): "
                  + "; ".join(problems), flush=True)
            if bad >= 5:
                break
        if ev["kind"] == "dialogue":
            run.fire_dialogue(ev["dlg_index"], ev.get("msg_id"))
        elif ev["kind"] == "input":
            run.fire_input(ev["area"], ev["code"], ev.get("mode") or 0, ev.get("cur"))
        if ev["kind"] in ("input", "dialogue"):
            run.step(1)
    print(f"[verify] {'PASS' if not bad else 'DIVERGED'}: {len(events)} events, boot pass "
          f"{boot['loop']} (recorded {b['loop']})", flush=True)
    return 0 if not bad else 1


def transcribe(args, ck_dir):
    c = rr.ProxyClient("127.0.0.1", args.port + 1)
    if args.verify:
        rr.HOLD = True
        return verify(args, c, Run(c, args.lbl, args))
    rr.HOLD = True                                   # nothing but HardPark moves it
    run = Run(c, args.lbl, args)
    boot = rb.gated_boot(c, args.lbl, prg=args.main_prg, skip=not args.no_boot_skip,
                         timeout=3600.0)
    run.park, run.loop = boot["park"], boot["loop"]
    anchor = rs.capture_anchor(c, rr.halt, rr.resume, run.room_addr, run.ax, run.ay,
                               note=f"gated-boot transcription of {os.path.basename(args.input)}")
    anchor["boot"] = {"gated": True, "loop": boot["loop"], "room": boot["room"],
                      "skips": boot["skips"], "skip": not args.no_boot_skip}
    out = []                                         # the new recording's events
    prev_obj = None

    def emit(ev_src, kind, fired_loop, extra=None):
        nonlocal prev_obj
        lv = run.live()
        rec = {k: v for k, v in (ev_src or {}).items()
               if k not in ("obj_base", "obj_changes", "path", "inv", "loop", "_src")}
        rec["kind"] = kind
        rec["loop"] = fired_loop & 0xFFFF
        rec["room"] = lv["room"]
        rec["inv"] = lv["inv"]
        rec["ego"] = lv["ego"]
        run.c.cmd_collect("bank io", prompts=1, timeout=2.0)
        rec["rng"] = run.rd(rb.DEBUG_RNG_STATE)[0]           # the LIVE one, not the source's
        run.c.cmd_collect("bank ram", prompts=1, timeout=2.0)
        if prev_obj is None:
            rec["obj_base"] = lv["obj"].hex()
            rec["obj_changes"] = {}
        else:
            rec["obj_changes"] = rs.obj_delta(prev_obj, lv["obj"])
        prev_obj = lv["obj"]
        if extra:
            rec.update(extra)
        out.append(rec)

    def quiet():
        lv = run.live()
        return not lv["cut"] and not lv["dlg_mode"] and not run.rd(0xCC26)[0] \
            and not run.rd(run.walking)[0]

    # ---- the prefix: fired when the game is ready for each ------------------
    for pe in parse_prefix(args.prefix):
        if pe["kind"] == "dialogue":
            for _ in range(4000):                    # menu complete and steady
                if run.rd(DLG_COUNT)[0] >= 1:
                    n0 = run.rd(DLG_COUNT)[0]
                    run.step(8)
                    if run.rd(DLG_COUNT)[0] == n0:
                        break
                else:
                    run.step(4)
            run.fire_dialogue(pe["dlg_index"])
            emit(None, "dialogue", run.loop + 1, {"dlg_index": pe["dlg_index"]})
            print(f"[transcribe] prefix dialogue {pe['dlg_index']} at pass {run.loop}", flush=True)
        else:
            run.fire_input(pe["area"], pe["code"], pe["mode"], pe["cur"])
            emit(None, "input", run.loop + 1, {k: pe[k] for k in ("area", "code", "mode", "cur")})
            print(f"[transcribe] prefix input {pe['area']},{pe['code']} at pass {run.loop}", flush=True)
        run.step(2)
    for _ in range(6000):                            # the prefix's scene over
        if quiet():
            break
        run.step(4)
    if args.lead:
        run.step(args.lead)

    # ---- the recording's events ----------------------------------------------
    events = [json.loads(l) for l in open(args.input)]
    if args.max_events:
        events = events[:args.max_events]
    expected = rs.expected_obj_tables(events)
    d = (run.loop - (events[0]["loop"] - 1)) & 0xFFFF   # first event fires now
    ck = {}                                          # input index -> (vsf, d, out len, prev_obj)
    shift = {}                                       # input index -> extra passes
    tried = {}
    i = 0
    last_input = None
    while i < len(events):
        ev = events[i]
        kind = ev["kind"]
        if kind == "room":
            target = ev["room"]
            for _ in range(args.room_budget // 4):
                if run.rd(run.room_addr)[0] == target:
                    break
                run.step(4)
            if run.rd(run.room_addr)[0] == target:
                emit(ev, "room", run.loop, {"from": ev.get("from")})
                i += 1
                continue
            fail = f"room {target} never loaded"
        elif kind == "end":
            for _ in range(1500):
                if quiet():
                    break
                run.step(4)
            emit(ev, "end", run.loop)
            i += 1
            continue
        else:
            # checkpoint first: retrying THIS input (a shifted fire) starts here
            vsf = os.path.join(ck_dir, f"ck_{i}.vsf")
            tgt = (ev["loop"] - 1 + d + shift.get(i, 0)) & 0xFFFF
            run.dump(vsf)
            ck[i] = (vsf, d, len(out), prev_obj, run.loop)
            path = []
            for cx, x, y in ev.get("path") or []:              # mouse path first
                pt = (cx + d + shift.get(i, 0)) & 0xFFFF
                if 0 < ((pt - run.loop) & 0xFFFF) < 0x8000:
                    run.run_to(pt)
                run.poke_cursor(x, y)
                path.append([run.loop, x, y])
            if 0 < ((tgt - run.loop) & 0xFFFF) < 0x8000:
                run.run_to(tgt)
            # Timer-driven objects (the cartographer's monocle, room 8 LS_203):
            # the objects the NEXT event changes must be in the state the
            # recording had when this input fired; wait for it, pass by pass
            # (replay_play --wait-state's rule).  So must the ones THIS event
            # lists: they changed before the player gave it (the laundry rat,
            # room 14: it walked under the box before take 3's event 150
            # sprang the trap; fired on pass spacing alone, a build whose
            # timing moves the rat's walk sprang an empty trap).
            nxt = events[i + 1] if i + 1 < len(events) else {}
            rel = sorted({int(k) for k in (nxt.get("obj_changes") or {})}
                         | {int(k) for k in (ev.get("obj_changes") or {})})
            waited_out = None
            if rel and expected[i] is not None:
                for _ in range(args.wait_state):
                    o = rs.read_obj_halted(run.c)
                    if all(o[2 * k:2 * k + 2] == expected[i][2 * k:2 * k + 2] for k in rel):
                        break
                    run.step(1)
                else:
                    waited_out = (f"object(s) {rel} never reached their recorded state "
                                  f"in {args.wait_state} passes")
            # A dialogue answer needs its menu complete (options are added one
            # per pass): the recorded pass had it; a shifted build may not yet.
            # (No step at all when it is there: a replay must not drift.)
            if kind == "dialogue":
                want = (ev.get("dlg_index") or 0) + 1
                for _ in range(args.wait_state):
                    if run.rd(DLG_COUNT)[0] >= want:
                        break
                    run.step(1)
            # An input the player gave outside a cutscene waits for a live one
            # to end: one a build plays longer (its lines run on frame timers,
            # the replay counts passes) would swallow it.  Take 3's event 122
            # (Pick up, room 13) landed in the last passes of the cutscene
            # after the first toupee try; its end reset the verb to Walk to,
            # and event 123 walked instead of picking the toupee up.  (No step
            # at all when there is none: a replay must not drift.)
            if kind == "input" and ev.get("cut") == 0:
                n_cut = 0
                for n_cut in range(args.wait_state):
                    if not run.rd(0xCFA5)[0]:        # VM_CUTSCENE_ACTIVE
                        break
                    run.step(1)
                if n_cut:
                    print(f"[transcribe] event {i + 1}: waited {n_cut} pass(es) for a "
                          f"cutscene to end", flush=True)
            # the state the recording had when this input fired, AT its pass
            lv = run.live()
            diff = rs.compare_state(ev, expected[i], lv, set())
            if diff.ok and not waited_out:
                extra = {"path": path} if path else None
                if kind == "dialogue":
                    run.fire_dialogue(ev["dlg_index"], ev.get("msg_id"))
                    emit(ev, "dialogue", run.loop + 1, extra)
                else:
                    run.fire_input(ev["area"], ev["code"], ev.get("mode") or 0, ev.get("cur"),
                                   (ev.get("vmx"), ev.get("vmy")))
                    emit(ev, "input", run.loop + 1, extra)
                if os.environ.get("TRANSCRIBE_DEBUG"):
                    def dbg(tag):
                        w = lambda a: (lambda b: b[0] | (b[1] << 8))(run.rd(a, 2))
                        print(f"[dbg] {tag} ev{i + 1} pass {run.loop}: cur=({w(run.cur_x)},{w(run.cur_y)}) "
                              f"vm=({w(rr.VAR_VMX)},{w(rr.VAR_VMY)}) rec cur={ev.get('cur')} "
                              f"vm=({ev.get('vmx')},{ev.get('vmy')}) v108={w(0xCC20 + 216)} "
                              f"v109={w(0xCC20 + 218)} ego={run.live()['ego']} inv={run.live()['inv']}",
                              flush=True)
                    dbg("fired")
                    run.step(1); dbg("+1")
                    run.step(60); dbg("+61")
                # later events keep their recorded spacing to THIS one as fired
                d = (run.loop + 1 - ev["loop"]) & 0xFFFF
                last_input = i
                run.step(1)
                if i % 10 == 0:
                    print(f"[transcribe] {i + 1}/{len(events)} at pass {run.loop}", flush=True)
                i += 1
                continue
            fail = "; ".join(diff.hard) or waited_out
        # ---- mismatch: retry the input before it -----------------------------
        j = max([k for k in ck if k < i], default=None)
        if j is None:
            print(f"[transcribe] STUCK before event {i + 1}: {fail} (no earlier input)", flush=True)
            return 1
        n = tried.get(j, 0)
        if n >= len(DELTAS):
            print(f"[transcribe] STUCK before event {i + 1}: {fail}; event {j + 1} tried "
                  f"at every shift {DELTAS}", flush=True)
            return 1
        tried[j] = n + 1
        shift[j] = DELTAS[n]
        vsf, d, olen, prev_obj, at = ck[j]
        del out[olen:]
        run.undump(vsf)
        print(f"[transcribe] before event {i + 1}: {fail} -> event {j + 1} "
              f"{DELTAS[n]:+d} passes", flush=True)
        for k in [k for k in ck if k > j]:
            del ck[k]
        i = j
    # ---- write it -------------------------------------------------------------
    adj = {k + 1: v for k, v in shift.items() if v}
    if not args.output:
        print(f"[transcribe] PASS: {len(events)} events replayed from the gated boot "
              f"(pass {boot['loop']}); timing adjusted at event(s) {adj or 'none'}", flush=True)
        return 0
    base = os.path.splitext(args.output)[0]
    with open(base + ".state.json", "w") as f:
        json.dump(anchor, f, indent=1)
        f.write("\n")
    with open(args.output, "w") as f:
        for rec in out:
            f.write(json.dumps(rec) + "\n")
    print(f"[transcribe] wrote {len(out)} events to {args.output} (boot pass "
          f"{boot['loop']}); timing adjusted at event(s) {adj or 'none'}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
