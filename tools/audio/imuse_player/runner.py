#!/usr/bin/env python3
"""Run a script's sound logic the way the VM would, for chosen parameters.

The census lists sound commands in straight-line order, so a branching
script (MI2's SC_096 picks the music for every Woodtick room from its two
arguments) shows every branch at once.  This walks the script's control
flow instead:

  - Locals start as the call arguments, the rest 0 (ScummVM runScript
    zero-fills the local array).  Globals and bits the script branches on
    are game state and default to 0 (a fresh game); pass a value, or None
    to leave one unknown.  A test on an unknown value -- that, or one only
    known at run time (getRandomNr, getObjectOwner, a sound status before
    it is answered) -- is a *decision*: it takes the caller's choice for
    that offset, default "condition false", and is reported so a UI can
    flip it.
  - Conditionals follow script_v5.cpp: the opcode's test is computed on
    (b = operand, a = variable) and the jump is taken when it is FALSE
    (ScummEngine_v5::jumpRelative).
  - soundKludge commands accumulate into a batch; soundKludge(-1), a frame
    boundary (breakHere, delay, wait...) or the end closes it, as
    Sound::processSoundQueues runs on a flush and once per frame.
    startSound joins the batch as doCommand 8 *ahead* of the queued
    commands (processSoundQueues starts queued sounds first); stopSound
    acts at once (doCommand 9 in its own batch).
  - With `execute` (live mode) each batch is sent as it closes and
    VAR_SOUNDRESULT / isSoundRunning come from the engine, so status
    checks and getParam reads take the branch the game would.
  - Loops: a step budget; a script that waits for the music in a loop
    stops with ended="loop".
  - Random values: getRandomNr(n) is 0..n inclusive (ScummVM
    getRandomNumber); an expression over it keeps the range, so a command
    argument built from one is reported as a range ("ranges" per batch:
    {command index: {arg index: [lo, hi]}}).  Live runs roll it, as the
    game would.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import random
import sys
from pathlib import Path

sys.path.insert(0, str(TOOLS / "convert/re"))
from scumm_disasm import ScummV5Reader  # noqa: E402

VAR_RESULT = 0            # v5 VAR_RESULT is global 0 (vars.cpp)
VAR_SOUNDRESULT = 56

# fall through when TRUE; a = variable, b = operand (script_v5.cpp o5_is*)
COND = {
    "cond_eq": lambda a, b: b == a,
    "cond_ne": lambda a, b: b != a,
    "cond_lt": lambda a, b: b < a,       # 0x44 isLess        "var > value"
    "cond_gt": lambda a, b: b > a,       # 0x78 isGreater     "var < value"
    "cond_le": lambda a, b: b <= a,      # 0x38 isLessEqual   "var >= value"
    "cond_ge": lambda a, b: b >= a,      # 0x04 isGreaterEqual "var <= value"
    "cond_zero": lambda a, b: a == 0,
    "cond_not_zero": lambda a, b: a != 0,
}
COND_TEXT = {"cond_eq": "==", "cond_ne": "!=", "cond_lt": ">", "cond_gt": "<",
             "cond_le": ">=", "cond_ge": "<="}
FRAME_OPS = {"break_here", "delay", "delay_variable", "wait_for_actor", "wait_for_message",
             "wait_for_camera", "wait_for_sentence", "wait", "wait_actor", "wait_message",
             "wait_camera", "wait_sentence"}
END_OPS = {"stop_object_code", "stop_object_code_2", "end", "stop_script_self"}


def s16(v):
    v &= 0xFFFF
    return v - 65536 if v & 0x8000 else v


def var_key(v):
    if isinstance(v, dict) and v.get("type") in ("global", "local", "bit"):
        return "%s:%d" % (v["type"], v["id"])
    return None


def var_name(key):
    t, i = key.split(":")
    return {"global": "Var[%s]", "local": "Local[%s]", "bit": "Bit[%s]"}[t] % i


class Program:
    """A decoded script plus what its parameters look like."""

    def __init__(self, code, name=""):
        self.name = name
        self.ins = ScummV5Reader(code, version=5).disasm_all()
        self.at = {i["offset"]: k for k, i in enumerate(self.ins)}
        self.tested = {}                 # var key -> sorted literal constants
        for i in self.ins:
            t = i.get("type")
            if t in COND:
                k = var_key(i.get("var"))
                if not k:
                    continue
                vals = self.tested.setdefault(k, set())
                v = i.get("value")
                if isinstance(v, dict) and v.get("type") == "literal":
                    vals.add(s16(v["value"]))
                elif t in ("cond_zero", "cond_not_zero"):
                    vals.update((0, 1))
        self.tested = {k: sorted(v) for k, v in self.tested.items()}

    def params(self):
        """Locals the script branches on (its arguments), in local order."""
        return sorted((k for k in self.tested if k.startswith("local:")),
                      key=lambda k: int(k.split(":")[1]))

    def state_vars(self):
        """Globals / bits it branches on (game state), excluding VAR_RESULT
        and VAR_SOUNDRESULT, which the script itself sets up."""
        skip = {"global:%d" % VAR_RESULT, "global:%d" % VAR_SOUNDRESULT}
        return sorted(k for k in self.tested if not k.startswith("local:") and k not in skip)


def run(prog, args=(), state=None, choices=None, execute=None, is_running=None,
        max_steps=20000):
    """Returns dict(batches, trace, decisions, ended).

    args      call arguments -> Local[0..]
    state     {"bit:259": 1, "global:100": 3, ...}; unlisted globals/bits are
              unknown (their tests become decisions)
    choices   {offset: bool} for decisions (default False = condition false)
    execute   callable(batch) -> list of results (live mode)
    is_running callable(sound) -> int (live mode)
    """
    env = {"local:%d" % i: s16(v) for i, v in enumerate(args) if v is not None}
    for i in range(len(args), 25):
        env.setdefault("local:%d" % i, 0)
    for i, v in enumerate(args):
        if v is None:
            env.pop("local:%d" % i, None)
    for k in prog.state_vars():
        env.setdefault(k, 0)
    for k, v in (state or {}).items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = s16(v)
    choices = choices or {}
    ranges = {}                          # var key -> (lo, hi) random value
    batches, trace, decisions = [], [], []
    batch_ranges = []
    batch = []
    starts = []

    def value(v):
        if not isinstance(v, dict):
            return None
        if v.get("type") == "literal":
            return s16(v["value"])
        return env.get(var_key(v))

    def rng_of(v):
        k = var_key(v)
        return ranges.get(k) if k else None

    def expr(ops):
        """Evaluate an Exprmode op list -> int, ("rand", lo, hi) or None."""
        st = []
        for o in ops:
            op = o.get("op")
            if op == "load":
                v = o.get("val")
                r = rng_of(v)
                st.append(("rand",) + tuple(r) if r else value(v))
            elif op == "embedded":
                inst = o.get("inst", {})
                if inst.get("type") == "get_random":
                    m = value(inst.get("max"))
                    st.append(("rand", 0, m) if m is not None else None)
                else:
                    st.append(None)
            elif op in ("add", "sub", "mul", "div"):
                if len(st) < 2:
                    return None
                b2, a2 = st.pop(), st.pop()
                if a2 is None or b2 is None:
                    st.append(None)
                    continue
                f = {"add": lambda x, y: x + y, "sub": lambda x, y: x - y,
                     "mul": lambda x, y: x * y, "div": lambda x, y: int(x / y) if y else 0}[op]
                if isinstance(a2, int) and isinstance(b2, int):
                    st.append(f(a2, b2))
                elif op in ("add", "sub", "mul") and (isinstance(a2, int) or isinstance(b2, int)):
                    rg, c, flip = (a2, b2, False) if isinstance(b2, int) else (b2, a2, True)
                    lo, hi = (f(c, rg[1]), f(c, rg[2])) if flip else (f(rg[1], c), f(rg[2], c))
                    st.append(("rand", min(lo, hi), max(lo, hi)))
                else:
                    st.append(None)
            else:
                return None
        return st[-1] if len(st) == 1 else None

    def close():
        nonlocal batch, starts, batch_ranges
        b = [[8, s] for s in starts] + batch
        rg = {i + len(starts): r for i, r in enumerate(batch_ranges) if r}
        batch, starts, batch_ranges = [], [], []
        if not b:
            return
        if execute:                       # live: roll random arguments now
            for ci, r in rg.items():
                for ai, (lo, hi) in r.items():
                    b[ci][ai] = random.randint(lo, hi)
        res = execute(b) if execute else None
        batches.append(dict(commands=b, results=res,
                            ranges={str(ci): {str(ai): list(v) for ai, v in r.items()}
                                    for ci, r in rg.items()}))
        if res:
            env["global:%d" % VAR_SOUNDRESULT] = s16(res[-1])
        elif execute is None and any((c[0] & 0xFF) in (0, 13, 19, 23) for c in b if c[0] is not None):
            env.pop("global:%d" % VAR_SOUNDRESULT, None)    # a query: unknown now

    k, steps, ended = 0, 0, "end"
    visits = {}
    while k < len(prog.ins):
        steps += 1
        if steps > max_steps:
            ended = "step limit"
            break
        i = prog.ins[k]
        t, off = i.get("type"), i["offset"]
        visits[off] = visits.get(off, 0) + 1
        if visits[off] > 50:
            ended = "loop"
            break
        nxt = k + 1
        if t == "jump":
            nxt = prog.at.get(i["target"], len(prog.ins))
        elif t in COND:
            a = value(i.get("var"))
            b = value(i.get("value")) if "value" in i else 0
            if a is None or b is None:
                taken = bool(choices.get(off, choices.get(str(off), False)))
                kv = var_key(i.get("var"))
                txt = (var_name(kv) if kv else "?") + (
                    " == 0" if t == "cond_zero" else " != 0" if t == "cond_not_zero"
                    else " %s %s" % (COND_TEXT[t], b if b is not None else "?"))
                if not any(d["offset"] == off for d in decisions):
                    decisions.append(dict(offset=off, text=txt, value=taken))
                ok = taken
            else:
                ok = COND[t](a, b)
            if not ok:
                nxt = prog.at.get(i["target"], len(prog.ins))
        elif t == "sound_kludge_4c":
            vals = [value(a) for a in i.get("args", [])]
            if vals and vals[0] == -1:
                trace.append(dict(offset=off, kind="flush"))
                close()
            else:
                batch.append(vals)
                batch_ranges.append({ai: rng_of(a) for ai, a in enumerate(i.get("args", []))
                                     if vals[ai] is None and rng_of(a)})
                trace.append(dict(offset=off, kind="kludge", args=vals))
        elif t in ("start_sound", "start_music"):
            s = value(i.get("sound"))
            starts.append(s)
            trace.append(dict(offset=off, kind="start", sound=s))
        elif t in ("stop_sound", "stop_music"):
            s = value(i.get("sound")) if t == "stop_sound" else None
            close()
            if s is not None:
                if execute:
                    execute([[9, s]])
                batches.append(dict(commands=[[9, s]], results=None))
            trace.append(dict(offset=off, kind="stop", sound=s))
        elif t == "is_sound_running":
            s = value(i.get("sound"))
            rk = var_key(i.get("result"))
            if rk:
                if is_running and s is not None:
                    env[rk] = 1 if is_running(s) else 0
                else:
                    env.pop(rk, None)
        elif t == "move":
            rk = var_key(i.get("result"))
            if rk:
                v = value(i.get("value"))
                r = rng_of(i.get("value"))
                ranges.pop(rk, None)
                if v is None:
                    env.pop(rk, None)
                    if r:
                        ranges[rk] = r
                else:
                    env[rk] = v
        elif t == "expression":
            rk = var_key(i.get("result"))
            if rk:
                v = expr(i.get("ops", []))
                ranges.pop(rk, None)
                env.pop(rk, None)
                if isinstance(v, int):
                    env[rk] = v
                elif isinstance(v, tuple):
                    ranges[rk] = (v[1], v[2])
        elif t == "get_random":
            rk = var_key(i.get("result"))
            m = value(i.get("max"))
            if rk:
                env.pop(rk, None)
                ranges.pop(rk, None)
                if m is not None:
                    ranges[rk] = (0, m)
        elif t in ("increment", "decrement"):
            rk = var_key(i.get("var"))
            if rk in env:
                env[rk] += 1 if t == "increment" else -1
        elif t in ("add", "subtract", "multiply", "divide", "and", "or"):
            rk, v = var_key(i.get("var", i.get("result"))), value(i.get("value"))
            if rk in env and v is not None:
                a = env[rk]
                env[rk] = {"add": a + v, "subtract": a - v, "multiply": a * v,
                           "divide": int(a / v) if v else 0, "and": a & v, "or": a | v}[t]
            elif rk:
                env.pop(rk, None)
        elif t in FRAME_OPS:
            close()
        elif t in END_OPS or (t == "stop_script" and value(i.get("script")) == 0):
            ended = "stopScript(0)" if t == "stop_script" else "end"
            break
        elif "result" in i:
            rk = var_key(i.get("result"))
            if rk:
                env.pop(rk, None)
                ranges.pop(rk, None)
        k = nxt
    close()
    return dict(batches=batches, trace=trace, decisions=decisions, ended=ended)


def flatten(result):
    return [c for b in result["batches"] for c in b["commands"]]
