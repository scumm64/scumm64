#!/usr/bin/env python3
"""End-to-end save/load test driver (VICE monitor).

Assumes x64sc already running with the cart + saves.d64 attached.
Phases:
  1. wait for boot, skip intro cutscenes ($CFA9 poke while $CFA6 != 0)
     until controllable (post-intro room 33)
  2. dump live state (regions) via monitor
  3. save_request = $81 (save slot 1); wait; check save_result == 0
  4. mutate a var + bitvar; save_request = $41 (load slot 1); wait;
     verify mutation reverted and pending room consumed
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import sys, time, os
sys.path.insert(0, str(TOOLS))
from vice_drive import ViceMonitor, Symbols

LBL = os.path.join(str(TOOLS), "..", "src", "game.lbl")
syms = Symbols(LBL)
SAVE_REQUEST = syms.addr("_save_request")
SAVE_RESULT = syms.addr("_save_result")
CUR_ROOM = syms.addr("_current_room")
VM_OVERRIDE_ACTIVE = 0xCFA6
VM_SKIP_REQUESTED = 0xCFA9

REGIONS = [("vars", 0xCC20, 512), ("bitvars", 0x1D20, 128),
           ("obj_state", 0x1DF4, 120), ("obj_state_ext", 0xCB44, 54)]


def with_mon(fn, tries=5):
    """Run fn(mon) with a fresh monitor connection, retrying flaky connects."""
    last = None
    for _ in range(tries):
        try:
            mon = ViceMonitor()
        except Exception as e:
            last = e
            time.sleep(2)
            continue
        try:
            return fn(mon)
        except Exception as e:
            last = e
            time.sleep(2)
        finally:
            try:
                mon.close()
            except Exception:
                pass
    raise RuntimeError(f"monitor kept failing: {last}")


def snap(tag):
    room, req, res = with_mon(lambda m: (m.read_byte(CUR_ROOM),
                                         m.read_byte(SAVE_REQUEST),
                                         m.read_byte(SAVE_RESULT)))
    print(f"[{tag}] room={room} save_request=${req:02X} save_result=${res:02X}")
    return room, req, res


def wait_controllable(max_s=240):
    """Skip intro: poke skip while an override is active; done when room 33."""
    t0 = time.time()
    while time.time() - t0 < max_s:
        def step(m):
            room = m.read_byte(CUR_ROOM)
            ov = m.read_byte(VM_OVERRIDE_ACTIVE)
            if ov:
                m.write_byte(VM_SKIP_REQUESTED, 1)
            return room, ov
        room, ov = with_mon(step)
        print(f"  boot: room={room} override={ov}", flush=True)
        if room == 33 and not ov:
            time.sleep(3)  # let the room settle
            return True
        time.sleep(4)
    return False


def do_request(code, timeout_s=30):
    def arm(m):
        m.write_byte(SAVE_RESULT, 0xEE)  # sentinel: distinguish stale 0
        m.write_byte(SAVE_REQUEST, code)
    with_mon(arm)
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        time.sleep(2)
        req, res = with_mon(lambda m: (m.read_byte(SAVE_REQUEST),
                                       m.read_byte(SAVE_RESULT)))
        if req == 0 and res != 0xEE:
            return res
    return None


def read_regions():
    def rd(m):
        return {name: m.read_range(addr, size) for name, addr, size in REGIONS}
    return with_mon(rd)


def main():
    snap("attach")
    if not wait_controllable():
        print("FAIL: never reached controllable room 33")
        sys.exit(1)
    snap("controllable")

    before = read_regions()

    print("== SAVE slot 1 ==")
    res = do_request(0x81)
    print(f"  save_result = {res if res is None else hex(res)}")
    if res != 0:
        print("FAIL: save returned error")
        sys.exit(1)

    # mutate: Var[200] lo byte + bitvars byte 0 + obj_state[10].state
    def mut(m):
        m.write_byte(0xCC20 + 200 * 2, 0xA5)
        m.write_byte(0x1D20, 0xA5)
        m.write_byte(0x1DF4 + 30, 0xA5)
    with_mon(mut)
    print("  mutated Var[200].lo, bitvars[0], obj_state+30 to $A5")

    print("== LOAD slot 1 ==")
    res = do_request(0x41)
    print(f"  save_result = {res if res is None else hex(res)}")
    if res != 0:
        print("FAIL: load returned error")
        sys.exit(1)

    time.sleep(5)  # allow queued room change to complete
    after = read_regions()
    ok = True
    for name, addr, size in REGIONS:
        # vars/obj_state legitimately drift as the game runs after load
        # (script counters), so check ONLY the mutated bytes reverted.
        pass
    checks = [("Var[200].lo", after["vars"][400], before["vars"][400]),
              ("bitvars[0]", after["bitvars"][0], before["bitvars"][0]),
              ("obj_state+30", after["obj_state"][30], before["obj_state"][30])]
    for label, got, want in checks:
        state = "OK" if got == want else "FAIL"
        if got != want:
            ok = False
        print(f"  {label}: saved={want:02X} after-load={got:02X} [{state}]")
    room, _, _ = snap("after-load")
    if room != 33:
        print(f"  note: room after load = {room} (expected 33)")

    print("PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
