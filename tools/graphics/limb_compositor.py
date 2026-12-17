#!/usr/bin/env python3
"""Runtime limb compositor — build-side model (docs/archive/design_runtime_limb_compositor.md).

Phase 0 measured, for each composited costume, what the compositor bank holds
and how much work the 6502 does (`measure`, `cycles`).  Phase 1 emits the
compositor banks (`emit`, §"Bank emitter" below) for build_crt.py to place.

  1. Chore set (§5.1): every chore a script can post on an actor wearing the
     costume.  Taken from the source bytecode:
       - a script that sets costume X on an actor operand (actorOps setCostume)
         and then animates / TalkAnimNr's the same operand gives those chores to
         X (linear scan, last costume set on that operand wins);
       - scripts declared per costume (`post_scripts`) give every chore they
         post, on any actor (SC_098 posts on its args); a chore held in a local
         resolves to every literal the script moves into that local;
       - chores declared outright (`chores`), for posts the scan cannot see.
     Consecutive posts on one actor operand with no break between them are a
     same-tick GROUP (SC_098's pairs).
  2. State walk (§5.1): BFS over limb states, faithful to ScummVM
     ClassicCostumeLoader::costumeDecodeData / increaseAnim and
     Actor::startAnimActor (init chore resets the costume).  Edges: post a
     group, or one animation step of every limb.
  3. Draw key: the (limb, cel code) tuple of the limbs drawn.  Cel positions
     follow from the codes (accumulated moves), so this is the layout key.
  4. Cover (§5.3): exact <=3 cells, any offset, at most one X-expanded.

Usage: limb_compositor.py measure|cycles|emit|bankcheck [--costume N ...]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import glob
import math
import random
import sys
from collections import deque
from pathlib import Path

HERE = TOOLS
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / 'convert/re'))

from render_costume import (load_costume, u16, costume_cell_scale, _facing_mirror,  # noqa: E402
                            _nearest_c64, pick_actor_sprite_color,
                            CODE_NOTHING, CMD_STOP, CMD_UNSTOP)
from game_paths import GamePaths  # noqa: E402

CW, CH = 12, 21            # sprite cell, game px (multicolour)
XW = 24                    # X-expanded cell width, game px
MAX_CELLS = 3
INIT_CHORE = 1             # initActor default _initFrame (v3-v5)
TALK_DEFAULT = (4, 5)      # initActor default _talkStartFrame / _talkStopFrame

# Composited costumes and what the scan cannot derive: data/<game>/
# limb_compositor.json (its _comment documents the fields).  load_decl() fills
# COMPOSITED = {costume: spec}.
COMPOSITED = {}


def load_decl(gp):
    import json
    path = gp.limb_compositor_decl
    COMPOSITED.clear()
    if path.exists():
        for k, v in json.load(open(path))['costumes'].items():
            COMPOSITED[int(k)] = v
    return path


def facings(spec):
    """The SCUMM directions (oldDir: 0 W, 1 E, 2 S, 3 N) a costume is baked
    for.  `facing` is one direction (a fighter never turns) or a list (an actor
    that walks, CO_092 in the hell maze): one block per direction, all in the
    same bank; the runtime picks the block by the actor's facing."""
    f = spec['facing']
    return list(f) if isinstance(f, (list, tuple)) else [f]


# --------------------------------------------------------------------------
# Script scan

def _script_path(gp, name):
    hits = glob.glob(str(gp.base / 'unpacked' / 'DISK*' / 'LE' / 'LF_*' / f'{name}.dmp'))
    return hits[0] if hits else None


def _disasm(path, game):
    from scumm_reader import make_reader
    return make_reader(open(path, 'rb').read()[6:], game).disasm_all()


def _lit(node):
    if isinstance(node, dict) and node.get('type') == 'literal':
        return node['value']
    return None


def _operand_key(node):
    return None if node is None else (node.get('type'), node.get('id', node.get('value')))


def _is_chore(v):
    return 0 <= v < 244                     # 244.. = turn / set dir / stop


_COND = {'cond_eq', 'cond_ne', 'cond_lt', 'cond_le', 'cond_gt', 'cond_ge',
         'cond_zero', 'cond_not_zero', 'cond_class_of_is', 'cond_state'}
_GLUE = _COND | {'jump'}                     # may sit between two same-tick posts


def script_groups(ins, max_paths=20000):
    """Same-tick post groups in one script, path-sensitive: {(actor key,
    (chore, ...))}.  Every path through the script is followed (each
    condition both ways, its operands unknown); locals carry the literals
    moved into them along that path.  Consecutive animate_actor on one actor
    operand, with only conditions / jumps between, are one group.  A post whose
    chore is unknown on that path is dropped (declare it per costume)."""
    at = {i['offset']: n for n, i in enumerate(ins)}
    out, paths = set(), [0]

    def flush(cur):
        if cur and cur[1] and all(v is not None and _is_chore(v) for v in cur[1]):
            out.add((cur[0], tuple(cur[1])))

    def run(n, env, cur, seen):
        while n < len(ins):
            paths[0] += 1
            if paths[0] > max_paths:
                raise RuntimeError('script_groups: path limit')
            i = ins[n]
            t = i.get('type')
            if t == 'animate_actor':
                a = _operand_key(i.get('actor'))
                node = i.get('anim')
                v = _lit(node)
                if v is None and isinstance(node, dict) and node.get('type') == 'local':
                    v = env.get(node['id'])
                if cur and cur[0] == a:
                    cur = (a, cur[1] + [v])
                else:
                    flush(cur)
                    cur = (a, [v])
                n += 1
                continue
            if t not in _GLUE:
                flush(cur)
                cur = None
            if t == 'move':
                r = i.get('result') or {}
                if r.get('type') == 'local':
                    env = dict(env)
                    env[r['id']] = _lit(i.get('value'))
            if t == 'jump' or t in _COND:
                tgt = at.get(i.get('target'))
                if tgt is None or tgt <= n:          # back edge: stop this path
                    if t == 'jump':
                        flush(cur)
                        return
                    n += 1
                    continue
                if t in _COND:
                    run(tgt, env, cur, seen)         # condition false
                    n += 1                           # condition true
                    continue
                n = tgt
                continue
            if t in ('stop', 'stop_object_code'):
                break
            n += 1
        flush(cur)

    run(0, {}, None, None)
    return out


def dressing_scan(gp, game):
    """{costume: {'chores': {chore}, 'talk': {(start, stop)}}} from every
    script that sets a literal costume on an actor operand, then posts on it.
    An actor held in a GLOBAL also links across scripts: a literal chore any
    script posts on that global counts for every costume some script dresses
    it in (MI1: SC_110 dresses Var[269] as the opponent, SC_070 then posts
    the draw-sword chore on Var[269])."""
    out = {}
    g_wear, g_post = {}, {}
    for path in sorted(glob.glob(str(gp.base / 'unpacked' / 'DISK*' / 'LE' / 'LF_*' / 'SC_*.dmp')) +
                       glob.glob(str(gp.base / 'unpacked' / 'DISK*' / 'LE' / 'LF_*' / 'RO' / 'LS_*.dmp')) +
                       glob.glob(str(gp.base / 'unpacked' / 'DISK*' / 'LE' / 'LF_*' / 'RO' / 'EN*.dmp')) +
                       glob.glob(str(gp.base / 'unpacked' / 'DISK*' / 'LE' / 'LF_*' / 'RO' / 'EX*.dmp'))):
        try:
            ins = _disasm(path, game)
        except Exception:
            continue
        wearing = {}
        for i in ins:
            t = i.get('type')
            if t == 'actor_ops':
                a = _operand_key(i.get('actor'))
                for sub in i.get('ops') or []:
                    s = sub.get('sub', 0) & 0x1F
                    if s == 1:
                        wearing[a] = _lit(sub.get('val'))
                        if a and a[0] == 'global' and wearing[a] is not None:
                            g_wear.setdefault(a, set()).add(wearing[a])
                    elif s == 5 and wearing.get(a) is not None:
                        st, sp = _lit(sub.get('a1')), _lit(sub.get('a2'))
                        if st is not None and sp is not None:
                            out.setdefault(wearing[a], {'chores': set(), 'talk': set()})['talk'].add((st, sp))
            elif t == 'animate_actor':
                a = _operand_key(i.get('actor'))
                v = _lit(i.get('anim'))
                if wearing.get(a) is not None and v is not None and _is_chore(v):
                    out.setdefault(wearing[a], {'chores': set(), 'talk': set()})['chores'].add(v)
                if a and a[0] == 'global' and v is not None and _is_chore(v):
                    g_post.setdefault(a, set()).add(v)
    for a, costumes in g_wear.items():
        for co in costumes:
            out.setdefault(co, {'chores': set(), 'talk': set()})['chores'] |= g_post.get(a, set())
    return out


def chore_spec(costume, gp, game, dressing):
    """-> (singles {chore}, groups [(chore, ...)]) for one composited costume."""
    spec = COMPOSITED[costume]
    singles = {INIT_CHORE} | set(spec.get('chores', ()))
    d = dressing.get(costume, {'chores': set(), 'talk': set()})
    singles |= d['chores']
    if not d['talk']:
        d = dict(d, talk={TALK_DEFAULT})        # initActor default TalkAnimNr
    groups = set()
    for name in spec.get('post_scripts', ()):
        groups |= {g for _actor, g in script_groups(_disasm(_script_path(gp, name), game))}
    return singles, sorted(groups), sorted(d['talk'])


# --------------------------------------------------------------------------
# Limb engine (ScummVM ClassicCostumeLoader, v4/v5)

class Limbs:
    """Per-costume limb semantics over immutable state tuples.
    state = (stopped_mask, ((curpos, start, end, frame) * 16))."""

    def __init__(self, c, facing):
        self.c, self.facing = c, facing
        self.cmds = c.data[c.anim_cmds_base:]

    def reset(self):
        return (0, tuple((0xFFFF, 0, 0, 0xFFFF) for _ in range(16)))

    def decode(self, state, chore):
        """startAnimActor(chore): init chore resets, then costumeDecodeData."""
        if chore == INIT_CHORE:
            state = self.reset()
        stopped, limbs = state
        limbs = list(limbs)
        c, d = self.c, self.c.data
        anim = self.facing + chore * 4
        if anim > c.num_anim - 1:
            return (stopped, tuple(limbs))
        off = u16(d, c.data_offsets_base + anim * 2)
        if off == 0:
            return (stopped, tuple(limbs))
        r = off
        mask = u16(d, r); r += 2
        i = 0
        while mask & 0xFFFF:
            if mask & 0x8000:
                j = u16(d, r); r += 2
                if j == 0xFFFF:
                    limbs[i] = (0xFFFF, 0, limbs[i][2], anim)
                else:
                    extra = d[r]; r += 1
                    cmd = self.cmds[j]
                    if cmd == CMD_UNSTOP:
                        stopped &= ~(1 << i)
                    elif cmd == CMD_STOP:
                        stopped |= 1 << i
                    else:
                        cp = j | (0x8000 if extra & 0x80 else 0)
                        limbs[i] = (cp, j, j + (extra & 0x7F), anim)
            i += 1
            mask = (mask << 1) & 0xFFFF
        return (stopped, tuple(limbs))

    def step(self, state):
        """increaseAnims: every limb with curpos != 0xFFFF (stopped ones too)."""
        stopped, limbs = state
        out = []
        for cp, start, end, fr in limbs:
            if cp == 0xFFFF:
                out.append((cp, start, end, fr))
                continue
            hi = cp & 0x8000
            i = cp & 0x7FFF
            for _ in range(256):             # ScummVM loops until a non-skip cmd
                if not hi:
                    if i >= end:
                        i = start
                    else:
                        i += 1
                else:
                    if i != end:
                        i += 1
                nc = self.cmds[i]
                if nc in (0x7C, 0x78) and start != end:
                    continue
                break
            out.append((i | hi, start, end, fr))
        return (stopped, tuple(out))

    def settled(self, state):
        """Every play-once limb holds at its end."""
        return all(cp == 0xFFFF or not cp & 0x8000 or (cp & 0x7FFF) == e
                   for cp, _s, e, _f in state[1])

    def draw_key(self, state):
        """((limb, code), ...) for the limbs drawLimb would draw."""
        stopped, limbs = state
        key = []
        for i, (cp, _s, _e, _f) in enumerate(limbs):
            if cp == 0xFFFF or stopped & (1 << i):
                continue
            code = self.cmds[cp & 0x7FFF] & 0x7F
            if code == CODE_NOTHING:
                continue
            key.append((i, code))
        return tuple(key)


def walk(lm, singles, groups, model='free', anytime=(), terminal=(), cap=200000):
    """BFS over limb states from costume init.  -> ({state}, {draw_key}).

    free:    any chore of any group may be posted alone, at any step.
    grouped: groups are posted whole (same tick), at any step.
    settled: as grouped, but a post lands only once every play-once limb has
             reached its end; chores in `anytime` (talk) still land at any
             step.  Scripts that post before an animation finishes reach
             states outside this set.
    terminal: once a post includes one of these chores, only `anytime` chores
             and the init chore follow."""
    posts = [(ch,) for ch in sorted(singles)]
    if model == 'free':
        posts += [(ch,) for g in groups for ch in g if (ch,) not in posts]
    else:
        posts += [g for g in groups if g not in posts]
    posts = list(dict.fromkeys(posts))
    anytime, terminal = set(anytime), set(terminal)
    start = (False, lm.decode(lm.reset(), INIT_CHORE))
    seen = {start}
    q = deque([start])
    while q:
        ended, s = q.popleft()
        nxt = [(ended, lm.step(s))]
        settled = model != 'settled' or lm.settled(s)
        for g in posts:
            free = set(g) <= anytime
            if not free and not settled:
                continue
            if ended and not free and g != (INIT_CHORE,):
                continue
            t = s
            for ch in g:
                t = lm.decode(t, ch)
            nxt.append((False if g == (INIT_CHORE,) else ended or bool(set(g) & terminal), t))
        for t in nxt:
            if t not in seen:
                seen.add(t)
                if len(seen) > cap:
                    raise RuntimeError(f'state walk exceeded {cap} states')
                q.append(t)
    states = {st for _e, st in seen}
    return states, {lm.draw_key(st) for st in states}


# --------------------------------------------------------------------------
# Cels and placement (build model = runtime model)

class Cel2:
    """One limb cel at game scale, mirrored for the costume's facing: 2-bit
    codes rows[y][x] (0 transparent), and scaled rel/move.  The runtime places
    it at (acc_x + rel_x, acc_y + rel_y) and then acc += move — no mirroring
    or scaling at runtime."""
    __slots__ = ('w', 'h', 'rel_x', 'rel_y', 'move_x', 'move_y', 'rows')

    def wbytes(self):
        return (self.w + 3) // 4

    def size(self):
        return 6 + self.wbytes() * self.h


def make_cel(c, limb, code, s, mirror, colmap):
    d = c.data
    frameptr = u16(d, c.frame_offsets_base + limb * 2)
    src = u16(d, frameptr + code * 2)
    from render_costume import s16, decode_rle_col_major
    w, h = u16(d, src), u16(d, src + 2)
    rx, ry, mx, my = s16(d, src + 4), s16(d, src + 6), s16(d, src + 8), s16(d, src + 10)
    px = decode_rle_col_major(d, src + 12, w, h)
    e = Cel2()
    e.w = max(1, math.ceil(w / 2 * s))
    e.h = max(1, math.ceil(h * s))
    rel_x = math.floor(rx / 2 * s)
    e.rel_y = math.floor(ry * s)
    e.move_x = round(mx / 2 * s)
    e.move_y = -round(my * s)                # drawLimb: _ymove -= move_y
    rows = []
    for y in range(e.h):
        sy = min(h - 1, int(y / s))
        row = []
        for x in range(e.w):
            sx = min(w - 1, int(x * 2 / s))
            ci = px[sy][sx]
            row.append(0 if ci == 0 else colmap(c.palette[ci] if ci < len(c.palette) else ci))
        rows.append(row)
    if mirror:                               # ScummVM's flipped draw: pixel 0 at
        rows = [r[::-1] for r in rows]       # -(acc + rel), the cel extends left:
        e.rel_x = math.floor((1 - (rx + w)) / 2 * s)   # left = -(rel + w) + 1 native
        e.move_x = -e.move_x
    else:
        e.rel_x = rel_x
    e.rows = rows
    return e


def place(key, cels):
    """[(cel, left, top)] for a draw key, anchor (feet) at (0, 0)."""
    out, ax, ay = [], 0, 0
    for lc in key:
        e = cels[lc]
        out.append((e, ax + e.rel_x, ay + e.rel_y))
        ax += e.move_x
        ay += e.move_y
    return out


def pixels(placed):
    px = set()
    for e, l, t in placed:
        for y, row in enumerate(e.rows):
            for x, v in enumerate(row):
                if v:
                    px.add((l + x, t + y))
    return px


# --------------------------------------------------------------------------
# Cover

def cover(px, limit=MAX_CELLS + 1):
    """Exact min cover by CHx(CW | XW) cells (at most one XW), < limit cells.
    -> [(left, top, w)] or None."""
    if not px:
        return []
    y0 = min(p[1] for p in px)
    x0 = min(p[0] for p in px) - XW
    H = max(p[1] for p in px) - y0 + 1
    rows = [0] * H
    for x, y in px:
        rows[y - y0] |= 1 << (x - x0)
    best = [limit, None]

    def rec(rows, start, n, used_x, cells):
        while start < H and not rows[start]:
            start += 1
        if start == H:
            if n < best[0]:
                best[0], best[1] = n, list(cells)
            return
        if n + 1 >= best[0]:
            return
        r = rows[start]
        bx = (r & -r).bit_length() - 1
        for w in ((CW,) if used_x else (CW, XW)):
            full = (1 << w) - 1
            for left in range(bx - w + 1, bx + 1):
                nr = list(rows)
                m = ~(full << left)
                for yy in range(start, min(H, start + CH)):
                    nr[yy] &= m
                rec(nr, start, n + 1, used_x or w == XW, cells + [(left + x0, start + y0, w)])
    rec(rows, 0, 0, False, [])
    return best[1]


def covers_min(px, n, cap=400):
    """Up to `cap` canonical covers with exactly n cells (n = the minimum)."""
    y0 = min(p[1] for p in px)
    x0 = min(p[0] for p in px) - XW
    H = max(p[1] for p in px) - y0 + 1
    rows = [0] * H
    for x, y in px:
        rows[y - y0] |= 1 << (x - x0)
    out = []

    def rec(rows, start, k, used_x, cells):
        if len(out) >= cap:
            return
        while start < H and not rows[start]:
            start += 1
        if start == H:
            out.append(list(cells))
            return
        if k == n:
            return
        r = rows[start]
        bx = (r & -r).bit_length() - 1
        for w in ((CW,) if used_x else (CW, XW)):
            full = (1 << w) - 1
            for left in range(bx - w + 1, bx + 1):
                nr = list(rows)
                m = ~(full << left)
                for yy in range(start, min(H, start + CH)):
                    nr[yy] &= m
                rec(nr, start, k + 1, used_x or w == XW, cells + [(left + x0, start + y0, w)])
    rec(rows, 0, 0, False, [])
    return out


def _covers_all(px, cells):
    return all(any(_in_cell(x, y, c) for c in cells) for x, y in px)


def _blit_cost(dx, wb, rows, x_exp):
    """Cycles compose.s spends on one cel in one cell (calibrated on py65)."""
    cost = 150
    if x_exp:
        odd = dx & 1
        hwb = (wb + 1 + odd) // 2
        cost += 60 + rows * (25 + (60 if odd else 30) * hwb)
        dx, wb = dx >> 1, hwb
    k0, p = dx >> 2, dx & 3
    ja = max(0, -k0 if p == 0 else -1 - k0)
    nb = max(0, min(wb, 3 - k0) - ja)
    return cost + rows * (38 + nb * (28 if p == 0 else 50))


def cover_cost(cells, placed):
    """Estimated compose cycles for cells (priority order) over placements
    [(limb, e, l, t, [(x, y)])]: each cell draws the limbs with a pixel that
    no earlier cell holds (cell_limbs)."""
    need = [set() for _ in cells]
    for limb, e, l, t, pts in placed:
        for x, y in pts:
            for i, c in enumerate(cells):
                if _in_cell(x, y, c):
                    need[i].add(limb)
                    break
    cost = 1000 * len(cells)
    for i, (cl, ct, cw) in enumerate(cells):
        for limb, e, l, t, _pts in placed:
            if limb not in need[i]:
                continue
            r0, r1 = max(t, ct), min(t + e.h, ct + CH)
            if r1 > r0 and l < cl + cw and l + e.w > cl:
                cost += _blit_cost(l - cl, e.wbytes(), r1 - r0, cw == XW)
    return cost


def cover_cheapest(px, placed, n):
    """Among the minimal covers, the cheapest to composite: canonical covers
    ranked by cover_cost, then each cell slid within the slack that keeps
    every pixel covered.  Cells come back in priority order (normal first)."""
    cands = [cell_priority(c) for c in covers_min(px, n)]
    cands.sort(key=lambda c: cover_cost(c, placed))
    best, best_cost = None, None
    for cells in cands[:4]:
        cur, cur_cost = list(cells), cover_cost(cells, placed)
        improved = True
        while improved:
            improved = False
            for i in range(len(cur)):
                cl, ct, cw = cur[i]
                for ddx in range(-3, 4):
                    for ddy in range(-3, 4):
                        if not ddx and not ddy:
                            continue
                        trial = list(cur)
                        trial[i] = (cl + ddx, ct + ddy, cw)
                        if not _covers_all(px, trial):
                            continue
                        tc = cover_cost(trial, placed)
                        if tc < cur_cost:
                            cur, cur_cost, improved = trial, tc, True
                cl, ct, cw = cur[i]
        if best_cost is None or cur_cost < best_cost:
            best, best_cost = cur, cur_cost
    return best


def cover_clipped(px):
    """Best 3 cells by greedy coverage when no exact 3-cover exists.
    -> (cells, lost pixel count)."""
    rest, cells, used_x = set(px), [], False
    for _ in range(MAX_CELLS):
        if not rest:
            break
        xs = [p[0] for p in rest]; ys = [p[1] for p in rest]
        best = None
        for w in ((CW,) if used_x else (CW, XW)):
            for l in range(min(xs) - w + 1, max(xs) + 1):
                for t in range(min(ys) - CH + 1, max(ys) + 1):
                    n = sum(1 for x, y in rest if l <= x < l + w and t <= y < t + CH)
                    if best is None or n > best[0]:
                        best = (n, (l, t, w))
        l, t, w = best[1]
        cells.append((l, t, w)); used_x |= w == XW
        rest = {(x, y) for x, y in rest if not (l <= x < l + w and t <= y < t + CH)}
    return cells, len(rest)


def blit_bytes(placed, cells):
    """Destination bytes the blitter touches: per cell, per overlapping cel,
    clipped rows x bytes spanned (a shifted cel row spans one extra byte)."""
    n = 0
    for (cl, ct, cw) in cells:
        step = 2 if cw == XW else 1          # X-expanded cell: 2 game px per sprite px
        for e, l, t in placed:
            x0, x1 = max(l, cl), min(l + e.w, cl + cw)
            y0, y1 = max(t, ct), min(t + e.h, ct + CH)
            if x0 >= x1 or y0 >= y1:
                continue
            sx0 = (x0 - cl) // step
            sx1 = (x1 - 1 - cl) // step
            n += (sx1 // 4 - sx0 // 4 + 1) * (y1 - y0)
    return n


# --------------------------------------------------------------------------
# Measurement

PIN_ROLES = ('mc0', 'mc1', 'ink')


def pin_colour(v, mc0, mc1, ink):
    """An ega_map value -> C64 colour: a role name ('mc0' = bit-pair 01,
    'mc1' = 11, 'ink' = the costume's own 10) or a literal C64 colour."""
    if isinstance(v, str):
        return {'mc0': mc0, 'mc1': mc1, 'ink': ink}[v]
    return int(v)


def measure_costume(co, gp, game, dressing, model, head_union=True, cheap=True, facing=None):
    spec = COMPOSITED[co]
    spec = dict(spec, facing=facings(spec)[0] if facing is None else facing)
    path = _script_path(gp, f'CO_{co:03d}')
    c = load_costume(path)
    apply_cel_alias(c, spec.get('cel_alias', {}))
    s = costume_cell_scale(_script_path(gp, f"CO_{spec['scale_of']:03d}"))
    singles, groups, talk = chore_spec(co, gp, game, dressing)
    lm = Limbs(c, spec['facing'])
    tk = {ch for p in talk for ch in p}
    states, keys = walk(lm, singles | tk, groups, model, anytime=tk,
                        terminal=spec.get('terminal', ()))
    # ScummVM ClassicCostumeRenderer draws a cel FLIPPED when _mirror is false
    # (_mirror = oldDir != 0 || header): flipped for West only, as stored
    # otherwise — anim_frames.flip_for.  render_costume._facing_mirror is the
    # inverse, so it cannot be used as "flip" here.
    mirror = not _facing_mirror(spec['facing'], c.mirror)
    from render_costume import SHARED_MC0 as mc0, SHARED_MC1 as mc1
    # The sprite colour of code %10: declared (`ink`, the curator's pick where
    # the auto pick reads wrong — as animation_catalog's `spr` is for pooled
    # sprites) or auto-picked; every cel is quantized against it.
    spr = spec.get('ink')
    if spr is None:
        spr = pick_actor_sprite_color(path, mc0, mc1)
    code_of = {mc0: 1, spr: 2, mc1: 3}
    # `ega_map`: EGA colours pinned to one of those three C64 colours, where the
    # nearest-colour pick reads wrong (CO_044 with a skin ink: the light-grey
    # blade and the dark-grey hair would turn pink).
    # A pin names a ROLE ('mc0', 'mc1', 'ink': survives a change of the
    # shared inks, game.json sprite_shared_inks) or, as older entries do, a
    # C64 colour that must be one of the three.
    pinned = {int(k): pin_colour(v, mc0, mc1, spr)
              for k, v in spec.get('ega_map', {}).items()}
    if any(v not in code_of for v in pinned.values()):
        raise ValueError(f"CO_{co:03d} ega_map: colours must be one of "
                         f"{sorted(code_of)} (mc0, mc1, ink) or a role name")
    colmap = lambda ega: code_of[pinned.get(ega) if ega in pinned  # noqa: E731
                                 else _nearest_c64(ega, [mc0, mc1, spr])]
    cels = {}
    for k in keys:
        for lc in k:
            if lc not in cels:
                cels[lc] = make_cel(c, lc[0], lc[1], s, mirror, colmap)
    # Layout key = the draw key minus the head limbs (the limbs the talk
    # chores name): the layout of a body key covers the union of every head
    # variant reachable with it, so talking never multiplies the table.
    head = set()
    if head_union:
        for ch in tk:
            fresh = lm.decode((0, lm.reset()[1]), ch)
            head |= {i for i, l in enumerate(fresh[1]) if l[3] != 0xFFFF}
    groups_px = {}
    for k in keys:
        if k:
            lk = tuple(lc for lc in k if lc[0] not in head)
            groups_px.setdefault(lk, []).append(k)
    hist, layouts, lost, worst, work = {}, set(), 0, 0, []
    totpx = 0
    layout_of, masks_of, miss_of = {}, {}, {}
    half = set()
    drawn = sorted({lc[0] for k in keys for lc in k})
    assert len(drawn) <= 8, f'CO_{co:03d}: more than 8 drawn limbs'
    limb_bits = {l: i for i, l in enumerate(drawn)}
    for lk, ks in groups_px.items():
        px = frozenset().union(*(pixels(place(k, cels)) for k in ks))
        totpx += len(px)
        cells, miss = cover(px), 0
        if cells is None:
            cells, miss = cover_clipped(px)
        elif cheap:
            placed = {}
            for k in ks:
                for lc, (e, l, t) in zip(k, place(k, cels)):
                    placed.setdefault((lc, l, t), (lc[0], e, l, t, [
                        (l + x, t + y) for y, row in enumerate(e.rows) for x, v in enumerate(row) if v]))
            cells = cover_cheapest(px, list(placed.values()), len(cells))
        cells = cell_priority(cells)
        layout_of[lk] = cells
        lost += miss; worst = max(worst, miss)
        b = len(cells) + (10 if miss else 0)
        hist[b] = hist.get(b, 0) + 1
        masks = tuple(sum(1 << limb_bits[l] for l in need)
                      for need in cell_limbs(ks, cells, cels))
        masks_of[lk], miss_of[lk] = masks, miss
        layouts.add((tuple(cells), masks))
        work += [blit_bytes(place(k, cels), cells) for k in ks]
        for k in ks:                         # cels an X-expanded cell draws, by parity
            for e, l, t in place(k, cels):
                for (cl, ct, cw) in cells:
                    if cw == XW and l < cl + cw and l + e.w > cl and t < ct + CH and t + e.h > ct:
                        half.add((id(e), (l - cl) & 1))
    keys_n = len(groups_px)
    # anim defs + command bytes the reachable states use
    cmd_idx = {cp & 0x7FFF for st in states for cp, _s, _e, _f in st[1] if cp != 0xFFFF}
    for st in states:
        for cp, s0, e0, _f in st[1]:
            if cp != 0xFFFF:
                cmd_idx |= set(range(s0, e0 + 1))
    chores = singles | {ch for g in groups for ch in g}
    anim_bytes = 0
    for ch in chores:
        a = spec['facing'] + ch * 4
        if a >= c.num_anim:
            continue
        off = u16(c.data, c.data_offsets_base + a * 2)
        if not off:
            continue
        mask = u16(c.data, off)
        anim_bytes += 2 + 3 * bin(mask).count('1')
    cel_bytes = sum(e.size() for e in cels.values())
    by_id = {id(e): e for e in cels.values()}
    half_bytes = sum(2 + ((by_id[i].w + p + 1) // 2 + 3) // 4 * by_id[i].h for i, p in half)
    # layout table: perfect hash slot = check byte + layout index
    hash_bytes = 2 * keys_n + (keys_n + 3) // 4           # + displacement bytes
    # layout record: count + per cell (dx, dy, flags, limb mask)
    lay_bytes = sum(1 + 4 * len(L) for L, _m in layouts)
    return {
        'co': co, 'singles': sorted(singles), 'groups': len(groups), 'talk': talk,
        'states': len(states), 'keys': len(keys), 'lkeys': keys_n, 'head': sorted(head),
        'cels': len(cels),
        'limbs': sorted({lc[0] for lc in cels}), 'scale': s,
        'hist': dict(sorted(hist.items())), 'layouts': len(layouts),
        'lost': lost, 'worst': worst, 'totpx': totpx,
        'work_avg': sum(work) / max(1, len(work)), 'work_max': max(work or [0]),
        'cel_bytes': cel_bytes, 'half': len(half), 'half_bytes': half_bytes, 'anim_bytes': anim_bytes + len(cmd_idx),
        'hash_bytes': hash_bytes, 'lay_bytes': lay_bytes,
        'big': max(cels.values(), key=lambda e: e.w * e.h),
        'model': {'cels': cels, 'keys': keys, 'head': head, 'layout_of': layout_of, 'ink': spr,
                  'masks_of': masks_of, 'miss_of': miss_of, 'drawn': drawn,
                  'costume': c, 'limbs': lm, 'chores': chores | tk, 'states': states,
                  'posts': (singles | tk, groups, tk)},
    }


# --------------------------------------------------------------------------
# 6502 cell compositor under py65 (tools/graphics/limbcomp/compose.s)

SPIKE = HERE / 'graphics/limbcomp'
T_ADDR = {'HI1': 0x1000, 'LO1': 0x1100, 'MH1': 0x1200, 'ML1': 0x1300,
          'HI2': 0x1400, 'LO2': 0x1500, 'MH2': 0x1600, 'ML2': 0x1700,
          'HI3': 0x1800, 'LO3': 0x1900, 'MH3': 0x1A00, 'ML3': 0x1B00,
          'M0': 0x1C00, 'DECH': 0x1D00, 'DECL': 0x1E00}
ZP_JOBP, ZP_OUTP = 0xD6, 0xD8
JOB, BLOCK, CELS, STUB = 0x3000, 0x0800, 0x4000, 0x0200


def _opaque_clear(b):
    """AND mask clearing the opaque pixel pairs of byte b."""
    m = 0
    for k in range(4):
        if (b >> (6 - 2 * k)) & 3:
            m |= 3 << (6 - 2 * k)
    return ~m & 0xFF


def _dec_pair(b, hi):
    out = 0
    for q in range(2):
        a, c = (b >> (6 - 4 * q)) & 3, (b >> (4 - 4 * q)) & 3
        out |= (a or c) << (6 - 2 * q)
    return out if hi else out >> 4


def compositor_tables():
    t = {}
    for p in (1, 2, 3):
        hi = [b >> (2 * p) for b in range(256)]
        lo = [(b << (8 - 2 * p)) & 0xFF for b in range(256)]
        t[f'HI{p}'], t[f'LO{p}'] = hi, lo
        t[f'MH{p}'] = [_opaque_clear(v) for v in hi]
        t[f'ML{p}'] = [_opaque_clear(v) for v in lo]
    t['M0'] = [_opaque_clear(b) for b in range(256)]
    t['DECH'] = [_dec_pair(b, True) for b in range(256)]
    t['DECL'] = [_dec_pair(b, False) for b in range(256)]
    return t


def cel_record(e):
    out = bytearray([e.wbytes(), e.h])
    for row in e.rows:
        for j in range(e.wbytes()):
            v = 0
            for k in range(4):
                x = j * 4 + k
                if x < e.w:
                    v |= row[x] << (6 - 2 * k)
            out.append(v)
    return bytes(out)


def ref_cell(placed, cell):
    """The block compose_cell must produce: 63 bytes (21 rows x 3)."""
    cl, ct, cw = cell
    grid = [[0] * 12 for _ in range(CH)]
    for e, l, t in placed:
        for y, row in enumerate(e.rows):
            gy = t + y - ct
            if not 0 <= gy < CH:
                continue
            if cw == CW:
                for x, v in enumerate(row):
                    gx = l + x - cl
                    if v and 0 <= gx < 12:
                        grid[gy][gx] = v
            else:                            # decimate this cel's row, pairs on the cell grid
                px = {l + x - cl: v for x, v in enumerate(row)}
                for q in range(12):
                    a, b = px.get(2 * q, 0), px.get(2 * q + 1, 0)
                    if a or b:
                        grid[gy][q] = a or b
    out = bytearray()
    for row in grid:
        for j in range(3):
            out.append(sum(row[j * 4 + k] << (6 - 2 * k) for k in range(4)))
    return bytes(out)


def build_spike(tmpdir):
    import subprocess
    obj, binp, lbl = (str(Path(tmpdir) / n) for n in ('c.o', 'c.bin', 'c.lbl'))
    subprocess.run(['ca65', '-t', 'none', str(SPIKE / 'compose.s'), '-o', obj], check=True)
    subprocess.run(['ld65', '-C', str(SPIKE / 'spike.cfg'), obj, '-o', binp, '-Ln', lbl], check=True)
    labels = {}
    for line in open(lbl):
        f = line.split()
        if len(f) >= 3 and f[0] == 'al':
            labels[f[2].lstrip('.')] = int(f[1], 16)
    return open(binp, 'rb').read(), labels


class Spike:
    def __init__(self, tmpdir):
        from py65.devices.mpu6502 import MPU
        code, labels = build_spike(tmpdir)
        self.mpu = MPU()
        self.mem = self.mpu.memory
        self.mem[0x2000:0x2000 + len(code)] = code
        for name, vals in compositor_tables().items():
            a = T_ADDR[name]
            self.mem[a:a + 256] = vals
        self.entry = labels['compose_cell']
        self.code_size = len(code)
        e = self.entry                       # STUB: jsr compose_cell / done: jmp done
        self.mem[STUB:STUB + 6] = [0x20, e & 0xFF, e >> 8, 0x4C, (STUB + 3) & 0xFF, (STUB + 3) >> 8]

    def load_cels(self, cels):
        self.addr, a = {}, CELS
        for lc, e in cels.items():
            rec = cel_record(e)
            self.mem[a:a + len(rec)] = rec
            self.addr[lc] = a
            a += len(rec)
        return a - CELS

    def run_cell(self, placed_lc, cell, limbs=None):
        cl, ct, cw = cell
        job = [1 if cw == XW else 0, 0]
        for lc, e, l, t in placed_lc:
            if l >= cl + cw or l + e.w <= cl or t >= ct + CH or t + e.h <= ct:
                continue
            if limbs is not None and lc[0] not in limbs:
                continue
            dx, dy = l - cl, t - ct
            assert -128 <= dx < 128 and -128 <= dy < 128
            a = self.addr[lc]
            job += [a & 0xFF, a >> 8, dx & 0xFF, dy & 0xFF]
            job[1] += 1
        self.mem[JOB:JOB + len(job)] = job
        self.mem[ZP_JOBP], self.mem[ZP_JOBP + 1] = JOB & 0xFF, JOB >> 8
        self.mem[ZP_OUTP], self.mem[ZP_OUTP + 1] = BLOCK & 0xFF, BLOCK >> 8
        m = self.mpu
        m.pc, m.sp = STUB, 0xFF
        c0 = m.processorCycles
        while m.pc != STUB + 3:
            m.step()
        return bytes(self.mem[BLOCK:BLOCK + 63]), m.processorCycles - c0


def cell_priority(cells):
    """Sprite order, top first: normal cells, then the X-expanded one, so a
    body pixel that a normal cell holds is drawn at full resolution."""
    return sorted(cells, key=lambda c: c[2] == XW)


def _in_cell(x, y, cell):
    cl, ct, cw = cell
    return cl <= x < cl + cw and ct <= y < ct + CH


def cell_limbs(keys, cells, cels):
    """Per cell (priority order), the limbs it must draw: those with a pixel
    in it that no higher-priority cell holds, in any key of the layout group.
    The layout record carries this as a per-cell limb mask."""
    out = [set() for _ in cells]
    for k in keys:
        for lc, (e, l, t) in zip(k, place(k, cels)):
            for y, row in enumerate(e.rows):
                for x, v in enumerate(row):
                    if not v:
                        continue
                    for i, cell in enumerate(cells):
                        if _in_cell(l + x, t + y, cell):
                            out[i].add(lc[0])
                            break
    return out


def cmd_cycles(args):
    import tempfile
    gp = GamePaths(args.game)
    load_decl(gp)
    dressing = dressing_scan(gp, gp.game)
    with tempfile.TemporaryDirectory() as td:
        sp = Spike(td)
        print(f"compose.s: {sp.code_size} B code + {len(T_ADDR) * 256} B tables")
        for co, f in [(co, f) for co in args.costume or sorted(COMPOSITED)
                      for f in facings(COMPOSITED[co])]:
            r = measure_costume(co, gp, gp.game, dressing, args.model,
                                cheap=not args.first_cover, facing=f)
            md = r['model']
            sp.load_cels(md['cels'])
            keys = sorted(k for k in md['keys'] if k)
            if args.sample and len(keys) > args.sample:
                keys = keys[::max(1, len(keys) // args.sample)]
            cyc, bad, per_cell = [], 0, []
            head = set(md['head'])
            group = {}
            for k in md['keys']:
                if k:
                    group.setdefault(tuple(lc for lc in k if lc[0] not in head), []).append(k)
            limbs_of = {}
            for k in keys:
                lk = tuple(lc for lc in k if lc[0] not in head)
                cells = cell_priority(md['layout_of'][lk])
                if lk not in limbs_of:
                    limbs_of[lk] = (None if args.all_cels
                                    else cell_limbs(group[lk], cells, md['cels']))
                placed = place(k, md['cels'])
                placed_lc = [(lc, e, l, t) for lc, (e, l, t) in zip(k, placed)]
                total = 0
                for i, cell in enumerate(cells):
                    limbs = None if limbs_of[lk] is None else limbs_of[lk][i]
                    got, n = sp.run_cell(placed_lc, cell, limbs)
                    total += n
                    per_cell.append(n)
                    want = [p for lc, p in zip(k, placed) if limbs is None or lc[0] in limbs]
                    if got != ref_cell(want, cell):
                        bad += 1
                        if bad <= 3:
                            print(f"   MISMATCH CO_{co:03d} key {k} cell {cell}")
                cyc.append(total)
            cyc.sort()
            print(f"CO_{co:03d}: {len(keys)} composites, cycles/composite avg {sum(cyc) / len(cyc):.0f}"
                  f"  p50 {cyc[len(cyc) // 2]}  p95 {cyc[int(len(cyc) * .95)]}  max {cyc[-1]}"
                  f"  | per cell avg {sum(per_cell) / len(per_cell):.0f}  | mismatched cells {bad}")


# --------------------------------------------------------------------------
# Bank emitter: data/<game>/limb_compositor/bank<i>.bin + manifest
#
# A compositor bank is a whole 16 KB EasyFlash bank (ROML+ROMH, $8000-$BFFF
# when mapped).  The compositor reads cels, anims and layouts while its own
# bank is mapped, so code, tables and data share it (design §5.4); a fight
# takes two banks (§0.4).  Layout:
#
#   $8000  code window: src/lc/lc_bank.s, placed by build_crt.py ($FF here);
#          the $0200 trampoline JSRs $8000, so the dispatcher sits there
#   $8E00  16 page tables, LC_TABLE_ORDER (compositor_tables() + PEARSON)
#   $9E00  header: 'L' 'C' format n, then n x (costume id, block.w)
#   ...    costume blocks, then $FF
#
# Costume block (all pointers absolute CPU addresses, little endian):
#   +0  id, facing (oldDir), ink (sprite colour of code %10)
#   +3  ndrawn, drawn limbs ascending   (limb index i = drawn[i]; bit i of a
#       cell's limb mask)
#       nbody, body limb indices        (into drawn; = drawn minus the talk
#       limbs, ascending; the hash key order)
#       chores.w, cmds.w, celdir.w, hash.w
#   chores: n, n x (chore, anim.w)       sorted by chore
#   anim:   n, n x (op << 5 | limb index, a, b) over the drawn limbs, in limb
#           order — the SCUMM anim record pre-chewed: op 0 = set looping
#           (curpos = start = a, end = b), 1 = set play-once, 2 = hide,
#           3 = stop, 4 = unstop
#   cmds:   the SCUMM command bytes of every [start, end] interval the anims
#           name, merged in order; a, b index this array (<= 255 bytes)
#   celdir: per drawn limb: first code, count, count x cel.w (0 = none)
#   cel:    wb, h, rel_x, rel_y, move_x, move_y (s8, game px, pre-mirrored),
#           rows (wb bytes each, 2 bpp)
#   hash:   bmask, mmask, seed1, seed2, layouts.w, disp[bmask+1],
#           slots[mmask+1] x (check, layout index; index $FF = empty)
#   layout: LC_LAYOUT_SIZE bytes: count, 3 x (dx, dy, flags, limb mask) —
#           cell left/top relative to the anchor, priority order (top first);
#           flags bit 0 = X-expanded
#
# Hash over the body key (per body limb: cel code if drawn, else $7B):
#   h1 = seed1, h2 = seed2; per byte k: h1 = P[h1 ^ k], h2 = P[h2 ^ k]
#   (P = the PEARSON page, a fixed permutation)
#   slot = (h2 ^ disp[h1 & bmask]) & mmask; hit iff slots[slot].check == h1

LC_BASE = 0x8000
LC_CODE = 0x8000                                     # code window $8000-$8DFF
LC_TABLES = 0x8E00
LC_TABLE_ORDER = ['HI1', 'LO1', 'MH1', 'ML1', 'HI2', 'LO2', 'MH2', 'ML2',
                  'HI3', 'LO3', 'MH3', 'ML3', 'M0', 'DECH', 'DECL', 'PEARSON']
LC_DATA = LC_TABLES + 256 * len(LC_TABLE_ORDER)      # $9E00
LC_FORMAT = 2
OP_SET, OP_ONCE, OP_HIDE, OP_STOP, OP_UNSTOP = range(5)
LC_LAYOUT_SIZE = 1 + 4 * MAX_CELLS
LC_NOT_DRAWN = CODE_NOTHING                          # $7B in a body key
BANK_SIZE = 0x4000


def pearson_table():
    import random
    t = list(range(256))
    random.Random(0x4C43).shuffle(t)
    return t


PEARSON = pearson_table()


def lc_hash(key, s1, s2):
    """Two Pearson hashes over the key (PEARSON is the bank's 16th table)."""
    h1, h2 = s1, s2
    for k in key:
        h1 = PEARSON[h1 ^ k]
        h2 = PEARSON[h2 ^ k]
    return h1, h2


def build_hash(keys):
    """CHD perfect hash over byte-string keys -> (bmask, mmask, s1, s2, disp,
    {key: slot})."""
    n = max(1, len(keys))
    m = 2
    while m < n:
        m *= 2
    while m <= 256:
        for b in sorted({max(1, m // 4), max(1, m // 2), m}):
            for s1 in range(256):
                for s2 in (0x5A, 0xC3):
                    hs = {k: lc_hash(k, s1, s2) for k in keys}
                    buckets = {}
                    for k, (h1, h2) in hs.items():
                        buckets.setdefault(h1 & (b - 1), []).append(k)
                    disp, used, slot_of = [0] * b, set(), {}
                    ok = True
                    for bk, ks in sorted(buckets.items(), key=lambda t: -len(t[1])):
                        for d in range(m):
                            sl = [(hs[k][1] ^ d) & (m - 1) for k in ks]
                            if len(set(sl)) == len(sl) and not used & set(sl):
                                disp[bk] = d
                                used |= set(sl)
                                slot_of.update(zip(ks, sl))
                                break
                        else:
                            ok = False
                            break
                    if ok:
                        return b - 1, m - 1, s1, s2, disp, slot_of
        m *= 2
    raise RuntimeError('no perfect hash found')


def _s8(v, what):
    if not -128 <= v < 128:
        raise ValueError(f'{what} = {v} does not fit a signed byte')
    return v & 0xFF


def _anim_raw(c, anim):
    """SCUMM anim record -> (mask, [(cmd index | $FFFF, extra | None)])."""
    off = u16(c.data, c.data_offsets_base + anim * 2)
    if not off:
        return None
    r = off
    mask = u16(c.data, r); r += 2
    ents, m = [], mask
    while m & 0xFFFF:
        if m & 0x8000:
            j = u16(c.data, r); r += 2
            if j == 0xFFFF:
                ents.append((j, None))
            else:
                ents.append((j, c.data[r])); r += 1
        m = (m << 1) & 0xFFFF
    return mask, ents


def apply_cel_alias(c, alias):
    """`cel_alias` {limb: {code: replacement}} (limb_compositor.json): every
    animation command of that limb that names `code` names `replacement`
    instead, so the dropped cel is never baked and its frame shows the kept
    one for the same tick.  How a costume too big for its bank sheds frames
    (CO_092's walk keeps every other step).  The costume's cmd
    bytes are shared across limbs, so only positions a limb's anims reach
    are rewritten; patches c.data in place."""
    if not alias:
        return
    amap = {int(l): {int(k): v for k, v in m.items()} for l, m in alias.items()}
    d = bytearray(c.data)
    base = c.anim_cmds_base
    done = set()
    for anim in range(c.num_anim):
        raw = _anim_raw(c, anim)
        if not raw:
            continue
        mask, ents = raw
        limbs = [i for i in range(16) if mask & (0x8000 >> i)]
        for limb, (j, ex) in zip(limbs, ents):
            if limb not in amap or j == 0xFFFF or ex is None:
                continue
            for k in range(j, j + (ex & 0x7F) + 1):
                if (limb, k) in done:
                    continue
                done.add((limb, k))
                code = d[base + k]
                if code in amap[limb]:
                    d[base + k] = amap[limb][code]
    c.data = bytes(d)


class _Asm:
    """Byte builder with labels, for absolute pointers fixed up at the end."""
    def __init__(self, base):
        self.base, self.buf, self.labels, self.fix = base, bytearray(), {}, []

    def label(self, name):
        self.labels[name] = self.base + len(self.buf)

    def ptr(self, name):
        self.fix.append((len(self.buf), name))
        self.buf += b'\0\0'

    def done(self):
        for at, name in self.fix:
            a = self.labels[name] if name is not None else 0
            self.buf[at], self.buf[at + 1] = a & 0xFF, a >> 8
        return bytes(self.buf)


def costume_block(co, spec, md, base):
    """One costume's block assembled at CPU address `base` (see above).
    -> (bytes, {'layouts': n, 'keys': n})"""
    c = md['costume']
    drawn = md['drawn']
    head = set(md['head'])
    body = [l for l in drawn if l not in head]
    a = _Asm(base)
    a.buf += bytes([co, spec['facing'], md['ink'], len(drawn)] + drawn +
                   [len(body)] + [drawn.index(l) for l in body])
    for name in ('chores', 'cmds', 'celdir', 'hash'):
        a.ptr(name)
    # anims over the drawn limbs, commands compacted to the intervals they name
    raws = {}
    for ch in sorted(md['chores']):
        anim = spec['facing'] + ch * 4
        if anim <= c.num_anim - 1:
            r = _anim_raw(c, anim)
            if r:
                raws[ch] = r
    cmd = lambda j: c.data[c.anim_cmds_base + j]  # noqa: E731
    ops, used = {}, set()
    for ch, (mask, ents) in raws.items():
        limbs = [i for i in range(16) if mask & (0x8000 >> i)]
        lst = []
        for limb, (j, x) in zip(limbs, ents):
            if limb not in drawn:
                continue
            if j == 0xFFFF:
                lst.append((OP_HIDE, limb, 0, 0))
            elif cmd(j) == CMD_STOP:
                lst.append((OP_STOP, limb, 0, 0))
            elif cmd(j) == CMD_UNSTOP:
                lst.append((OP_UNSTOP, limb, 0, 0))
            else:
                lst.append((OP_ONCE if x & 0x80 else OP_SET, limb, j, j + (x & 0x7F)))
                used |= set(range(j, j + (x & 0x7F) + 1))
        ops[ch] = lst
    order = sorted(used)
    if len(order) > 255:
        raise ValueError(f'CO_{co:03d}: {len(order)} command bytes (max 255)')
    new = {j: i for i, j in enumerate(order)}
    a.label('chores')
    a.buf.append(len(ops))
    for ch in ops:
        a.buf.append(ch)
        a.ptr(f'anim{ch}')
    for ch, lst in ops.items():
        a.label(f'anim{ch}')
        a.buf.append(len(lst))
        for op, limb, j0, j1 in lst:
            idx = drawn.index(limb)
            if op in (OP_SET, OP_ONCE):
                a.buf += bytes([op << 5 | idx, new[j0], new[j1]])
            else:
                a.buf += bytes([op << 5 | idx, 0, 0])
    a.label('cmds')
    a.buf += bytes(cmd(j) for j in order)
    # cels
    cels = md['cels']
    a.label('celdir')
    for limb in drawn:
        codes = sorted(code for l, code in cels if l == limb)
        first = codes[0]
        a.buf += bytes([first, codes[-1] - first + 1])
        for code in range(first, codes[-1] + 1):
            a.ptr(f'cel{limb}_{code}' if (limb, code) in cels else None)
    for (limb, code), e in sorted(cels.items()):
        a.label(f'cel{limb}_{code}')
        rec = cel_record(e)
        a.buf += rec[:2] + bytes([_s8(e.rel_x, 'rel_x'), _s8(e.rel_y, 'rel_y'),
                                  _s8(e.move_x, 'move_x'), _s8(e.move_y, 'move_y')]) + rec[2:]
    # layouts + hash
    recs, rec_idx, key_rec = [], {}, {}
    for lk, cells in sorted(md['layout_of'].items()):
        r = (tuple(cells), md['masks_of'][lk])
        if r not in rec_idx:
            rec_idx[r] = len(recs)
            recs.append(r)
        key_rec[body_key(lk, body)] = rec_idx[r]
    if len(recs) > 255:
        raise ValueError(f'CO_{co:03d}: {len(recs)} layouts (max 255)')
    bmask, mmask, s1, s2, disp, slot_of = build_hash(list(key_rec))
    a.label('hash')
    a.buf += bytes([bmask, mmask, s1, s2])
    a.ptr('layouts')
    a.buf += bytes(disp)
    slots = [[0, 0xFF] for _ in range(mmask + 1)]
    for k, sl in slot_of.items():
        slots[sl] = [lc_hash(k, s1, s2)[0], key_rec[k]]
    for chk, li in slots:
        a.buf += bytes([chk, li])
    a.label('layouts')
    for cells, masks in recs:
        r = bytearray([len(cells)])
        for (cl, ct, cw), m in zip(cells, masks):
            r += bytes([_s8(cl, 'cell dx'), _s8(ct, 'cell dy'), 1 if cw == XW else 0, m])
        a.buf += r.ljust(LC_LAYOUT_SIZE, b'\0')
    return a.done(), {'layouts': len(recs), 'keys': len(key_rec)}


def body_key(lk, body):
    d = dict(lk)
    return bytes(d.get(l, LC_NOT_DRAWN) for l in body)


class BankReader:
    """The runtime's view of a compositor bank image, in Python: what the
    6502 will do, used as the emit gate.  Duck-types Limbs for walk().
    State: (stopped mask over limb indices, ((cur, start, end, once) per
    drawn limb)), cur $FF = hidden."""

    def __init__(self, img, co, facing=None):
        self.m = img
        assert img[LC_DATA - LC_BASE:LC_DATA - LC_BASE + 2] == b'LC'
        n = self.b(LC_DATA + 3)
        # lc_bank.s's lookup: the block whose facing matches, else the
        # costume's first block (a single-facing costume matches any facing)
        self.cb = None
        for i in range(n):
            if self.b(LC_DATA + 4 + 3 * i) == co:
                cb = self.w(LC_DATA + 5 + 3 * i)
                if self.cb is None:
                    self.cb = cb
                if facing is not None and self.b(cb + 1) == facing:
                    self.cb = cb
                    break
        if self.cb is None:
            raise KeyError(co)
        p = self.cb
        self.facing, self.ink = self.b(p + 1), self.b(p + 2)
        nd = self.b(p + 3)
        self.drawn = [self.b(p + 4 + i) for i in range(nd)]
        p += 4 + nd
        nb = self.b(p)
        self.body = [self.b(p + 1 + i) for i in range(nb)]
        p += 1 + nb
        self.chores, self.cmds, self.celdir, self.hash = (self.w(p + 2 * i) for i in range(4))

    def b(self, a):
        return self.m[a - LC_BASE]

    def w(self, a):
        return self.b(a) | self.b(a + 1) << 8

    def cmd(self, j):
        return self.b(self.cmds + j)

    # --- limb engine (Limbs' contract) ---
    def reset(self):
        return (0, tuple((0xFF, 0, 0, 0) for _ in self.drawn))

    def decode(self, state, chore):
        if chore == INIT_CHORE:
            state = self.reset()
        stopped, limbs = state
        limbs = list(limbs)
        r = None
        for i in range(self.b(self.chores)):
            if self.b(self.chores + 1 + 3 * i) == chore:
                r = self.w(self.chores + 2 + 3 * i)
        if r is None:
            return (stopped, tuple(limbs))
        for e in range(self.b(r)):
            b0, x, y = (self.b(r + 1 + 3 * e + k) for k in range(3))
            op, i = b0 >> 5, b0 & 7
            if op in (OP_SET, OP_ONCE):
                limbs[i] = (x, x, y, 1 if op == OP_ONCE else 0)
            elif op == OP_HIDE:
                limbs[i] = (0xFF,) + limbs[i][1:]
            elif op == OP_STOP:
                stopped |= 1 << i
            else:
                stopped &= ~(1 << i)
        return (stopped, tuple(limbs))

    def step(self, state):
        stopped, limbs = state
        out = []
        for cur, start, end, once in limbs:
            if cur == 0xFF:
                out.append((cur, start, end, once))
                continue
            i = cur
            for _ in range(256):
                if not once:
                    i = start if i >= end else i + 1
                elif i != end:
                    i += 1
                if self.cmd(i) in (0x7C, 0x78) and start != end:
                    continue
                break
            out.append((i, start, end, once))
        return (stopped, tuple(out))

    def settled(self, state):
        return all(cur == 0xFF or not once or cur == end for cur, _s, end, once in state[1])

    def draw_key(self, state):
        stopped, limbs = state
        key = []
        for i, (cur, _s, _e, _o) in enumerate(limbs):
            if cur == 0xFF or stopped & (1 << i):
                continue
            code = self.cmd(cur) & 0x7F
            if code != CODE_NOTHING:
                key.append((self.drawn[i], code))
        return tuple(key)

    # --- lookups ---
    def cel(self, limb, code):
        p = self.celdir
        for l in self.drawn:
            first, cnt = self.b(p), self.b(p + 1)
            if l == limb:
                if first <= code < first + cnt:
                    a = self.w(p + 2 + 2 * (code - first))
                    return a or None
                return None
            p += 2 + 2 * cnt
        return None

    def layout(self, draw_key):
        """-> ([(dx, dy, w)], [mask]) or None on a miss."""
        d = dict(draw_key)
        key = bytes(d.get(self.drawn[i], LC_NOT_DRAWN) for i in self.body)
        h = self.hash
        bmask, mmask, s1, s2 = (self.b(h + i) for i in range(4))
        lay = self.w(h + 4)
        h1, h2 = lc_hash(key, s1, s2)
        disp = self.b(h + 6 + (h1 & bmask))
        sl = h + 6 + bmask + 1 + 2 * ((h2 ^ disp) & mmask)
        if self.b(sl + 1) == 0xFF or self.b(sl) != h1:
            return None
        r = lay + LC_LAYOUT_SIZE * self.b(sl + 1)
        cells, masks = [], []
        for i in range(self.b(r)):
            dx, dy, fl, m = (self.b(r + 1 + 4 * i + j) for j in range(4))
            cells.append((dx - 256 if dx > 127 else dx, dy - 256 if dy > 127 else dy,
                          XW if fl & 1 else CW))
            masks.append(m)
        return cells, tuple(masks)


def gate_costume(img, co, spec, md):
    """Emit gate: the bank, read the runtime's way, reproduces the model."""
    rd = BankReader(img, co, spec['facing'])
    singles, groups, tk = md['posts']
    _states, keys = walk(rd, singles, groups, 'settled', anytime=tk,
                         terminal=spec.get('terminal', ()))
    if keys != md['keys']:
        raise AssertionError(f'CO_{co:03d}: bank limb engine reaches {len(keys)} draw keys, '
                             f'model {len(md["keys"])}')
    head = set(md['head'])
    for k in keys:
        if not k:
            continue
        lk = tuple(lc for lc in k if lc[0] not in head)
        got = rd.layout(k)
        want = (list(md['layout_of'][lk]), md['masks_of'][lk])
        if got != want:
            raise AssertionError(f'CO_{co:03d}: key {k}: layout {got} != {want}')
        for lc in k:
            a = rd.cel(*lc)
            e = md['cels'][lc]
            rec = cel_record(e)
            if a is None or bytes(img[a - LC_BASE:a - LC_BASE + 2]) != rec[:2] or \
                    bytes(img[a - LC_BASE + 6:a - LC_BASE + 6 + len(rec) - 2]) != rec[2:]:
                raise AssertionError(f'CO_{co:03d}: cel {lc} does not read back')
    for lk, miss in md['miss_of'].items():
        if miss > spec.get('clip_px', 16):
            raise AssertionError(f'CO_{co:03d}: layout {lk} loses {miss} px '
                                 f'(clip_px {spec.get("clip_px", 16)})')


def costume_rooms(gp, game, co):
    """Rooms an actor wearing `co` is put in: in every script that dresses an
    actor operand in `co`, that operand's putActorInRoom rooms; a room held in
    a local resolves through the literal args of the script's callers."""
    paths = sorted(glob.glob(str(gp.base / 'unpacked' / 'DISK*' / 'LE' / 'LF_*' / 'SC_*.dmp')) +
                   glob.glob(str(gp.base / 'unpacked' / 'DISK*' / 'LE' / 'LF_*' / 'RO' / '*.dmp')))
    progs = {}
    for p in paths:
        try:
            progs[p] = _disasm(p, game)
        except Exception:
            continue
    # declared rooms (limb_compositor.json `rooms`): where the actor wears it
    # without a putActorInRoom the scan can see — the ego, dressed by a
    # global script (SC_107 hands it the navigator head in the hell maze)
    rooms, wants = set(COMPOSITED.get(co, {}).get('rooms', ())), []
    for p, ins in progs.items():
        dressed = {_operand_key(i.get('actor')) for i in ins if i.get('type') == 'actor_ops'
                   for sub in i.get('ops') or [] if (sub.get('sub', 0) & 0x1F) == 1
                   and _lit(sub.get('val')) == co}
        for i in ins:
            if i.get('type') == 'put_actor_in_room' and _operand_key(i.get('actor')) in dressed:
                r = i.get('room') or {}
                if r.get('type') == 'literal':
                    rooms.add(r['value'])
                elif r.get('type') == 'local' and Path(p).stem.startswith('SC_'):
                    wants.append((int(Path(p).stem[3:]), r['id']))
    for num, li in wants:
        for ins in progs.values():
            for i in ins:
                if i.get('type') == 'start_script' and _lit(i.get('script')) == num:
                    args = i.get('args') or []
                    if li < len(args) and _lit(args[li]) is not None:
                        rooms.add(_lit(args[li]))
    return sorted(r for r in rooms if r)


def input_signature(gp):
    """sha1 over everything the emitted banks depend on; build_crt.py refuses
    banks whose manifest carries another signature."""
    import hashlib
    h = hashlib.sha1()
    decl = load_decl(gp)
    files = [decl, Path(__file__), HERE / 'graphics/render_costume.py']
    for co, spec in sorted(COMPOSITED.items()):
        files.append(Path(_script_path(gp, f'CO_{co:03d}')))
        files.append(Path(_script_path(gp, f"CO_{spec['scale_of']:03d}")))
        files += [Path(_script_path(gp, n)) for n in spec.get('post_scripts', ())]
    for f in files:
        h.update(str(f.name).encode())
        h.update(f.read_bytes())
    return h.hexdigest()


def cmd_emit(args):
    import json
    gp = GamePaths(args.game)
    decl = load_decl(gp)
    out = gp.base / 'limb_compositor'
    if not decl.exists():
        # No declaration = no composited costumes (a vanilla build; the
        # Makefile packs the banks only when the declaration exists).  Remove
        # stale banks so nothing ships from a previous recipe.
        import shutil
        if out.exists():
            shutil.rmtree(out)
        print(f"limb_compositor: no {decl.name}: nothing to emit")
        return
    dressing = dressing_scan(gp, gp.game)
    # one block per (costume, facing); a costume's blocks share one bank (the
    # engine maps a costume to a bank, lc_draw.s lc_find_bank)
    models, bsize, sizes = {}, {}, {}
    for co, spec in sorted(COMPOSITED.items()):
        for f in facings(spec):
            r = measure_costume(co, gp, gp.game, dressing, 'settled', facing=f)
            models[co, f] = r['model']
            bsize[co, f] = len(costume_block(co, dict(spec, facing=f), models[co, f], LC_DATA)[0])
            print(f'CO_{co:03d} facing {f}: {bsize[co, f]} B, {r["lkeys"]} layout keys, '
                  f'{r["layouts"]} layouts, {r["hist"]} cells/key, worst clip {r["worst"]} px')
    # Packing units: (costume, facings).  A costume goes whole into one bank;
    # a walker too big for one is split by axis — W/E in one bank, S/N in
    # another (directory bit 6 marks the S/N bank, lc_draw.s picks by facing).
    cap = LC_BASE + BANK_SIZE - LC_DATA - 4
    units = []
    for co, spec in sorted(COMPOSITED.items()):
        fs = facings(spec)
        whole = sum(bsize[co, f] for f in fs) + 3 * len(fs)
        groups = [fs] if whole <= cap or len(fs) == 1 else \
            [g for g in ([f for f in fs if f < 2], [f for f in fs if f >= 2]) if g]
        units += [(co, tuple(g)) for g in groups]
    usize = {u: sum(bsize[u[0], f] for f in u[1]) for u in units}
    # A bank ships to every cart that has a room of one of its costumes, so
    # only costumes that share a room share a bank (the hell maze's walker
    # must not ride along on cart 1's fight banks, or the reverse).
    croom = {co: set(costume_rooms(gp, gp.game, co)) for co in COMPOSITED}
    # decreasing size, each into the bank with the most room that holds it
    # (worst fit: as few banks as first fit here, the spare space shared out)
    banks = []
    for u in sorted(units, key=lambda u: -usize[u]):
        room = [(cap - 3 * (sum(len(v[1]) for v in bk) + len(u[1]))
                 - sum(usize[v] for v in bk) - usize[u], i) for i, bk in enumerate(banks)
                if all(v[0] != u[0] and croom[v[0]] & croom[u[0]] for v in bk)]
        room = [r for r in room if r[0] >= 0]
        if room:
            banks[max(room)[1]].append(u)
        else:
            if 3 * len(u[1]) + usize[u] > cap:
                raise ValueError(f'CO_{u[0]:03d} facings {list(u[1])} ({usize[u]} B) '
                                 f'do not fit a compositor bank')
            banks.append([u])
    tables = dict(compositor_tables(), PEARSON=PEARSON)
    out.mkdir(exist_ok=True)
    t0 = LC_TABLES - LC_BASE
    for old in out.glob('bank*.bin'):
        old.unlink()
    manifest = {'_comment': 'Generated by tools/graphics/limb_compositor.py emit — do not edit.',
                'format': LC_FORMAT, 'signature': input_signature(gp),
                'code_window': [LC_CODE - LC_BASE, LC_TABLES - LC_BASE], 'banks': [], 'costumes': {}}
    for bi, bk in enumerate(banks):
        img = bytearray(b'\xFF' * BANK_SIZE)
        for ti, name in enumerate(LC_TABLE_ORDER):
            img[t0 + ti * 256:t0 + (ti + 1) * 256] = bytes(tables[name])
        units = [(co, f) for co, fs in bk for f in fs]
        hdr = bytearray(b'LC' + bytes([LC_FORMAT, len(units)]))
        a = LC_DATA + 4 + 3 * len(units)
        blocks = []
        for co, f in units:
            blk, info = costume_block(co, dict(COMPOSITED[co], facing=f), models[co, f], a)
            hdr += bytes([co, a & 0xFF, a >> 8])
            blocks.append(blk)
            e = manifest['costumes'].setdefault(str(co), dict(
                info, bank=bi, addr=a, bytes=0, facings={},
                rooms=costume_rooms(gp, gp.game, co)))
            if 'carts' in COMPOSITED[co]:
                e['carts'] = list(COMPOSITED[co]['carts'])
            e['facings'][str(f)] = dict(info, bank=bi, addr=a, bytes=len(blk))
            e['bytes'] += len(blk)
            a += len(blk)
        img[LC_DATA - LC_BASE:a - LC_BASE] = bytes(hdr) + b''.join(blocks)
        for co, f in units:
            gate_costume(img, co, dict(COMPOSITED[co], facing=f), models[co, f])
        end = a - LC_BASE
        free = []
        for lo, hi in ((end, 0x2000), (max(end, 0x2000), BANK_SIZE)):
            if hi > lo:
                free.append([lo, hi - lo])
        name = f'bank{bi}.bin'
        (out / name).write_bytes(bytes(img))
        manifest['banks'].append({'file': name, 'costumes': [co for co, _ in bk],
                                  'facings': {str(co): list(fs) for co, fs in bk},
                                  'data_end': end, 'free': free})
        print(f'bank{bi}: costumes {bk}, data ${LC_DATA:04X}-${a - 1:04X}, '
              f'{sum(f[1] for f in free)} B free — gate OK')
    (out / 'manifest.json').write_text(json.dumps(manifest, indent=1) + '\n')
    print(f'wrote {out}/manifest.json')


def cmd_bankcheck(args):
    """Run src/lc_bank.bin (lc/lc_bank.s) on py65 inside every emitted bank
    image, the way game/lc_draw.s drives it: one call per pass — reset +
    stand, then for every scripted chore group and talk chore: the posts,
    then enough steps to play them out.  The costumes take turns on ONE
    machine, each with its own sprite set, its LC_STATE swapped in and out
    (lc_draw.s's lc_swap) and every transient byte scrambled between passes,
    so state kept anywhere but LC_STATE shows up as a mismatch.  Every pass's
    sprite blocks are checked byte for byte against the Python model, and
    the placement (VIC registers, sprite pointers) against the layout."""
    import json
    from py65.devices.mpu6502 import MPU
    gp = GamePaths(args.game)
    load_decl(gp)
    d = gp.base / 'limb_compositor'
    man = json.load(open(d / 'manifest.json'))
    code = open(HERE.parent / 'src' / 'lc_bank.bin', 'rb').read()
    ram = {}
    for line in open(HERE.parent / 'src' / 'lc' / 'lc_ram.inc'):
        f = line.split(';')[0].split('=')
        if len(f) == 2 and f[0].strip().startswith('LC_') and f[1].strip()[:1] in '$0123456789':
            v = f[1].strip()
            ram[f[0].strip()] = int(v[1:], 16) if v.startswith('$') else int(v)
    st0, stn = ram['LC_STATE'], ram['LC_STOP'] + 1 - ram['LC_STATE']
    sets = [((1, 33), (2, 34), (5, 37)), ((3, 35), (4, 36), (6, 38))]
    set_mask = [sum(1 << sp for sp, _ in st) for st in sets]
    scroll, ax, ay = 0x0123, 0x0150, 120
    dressing = dressing_scan(gp, gp.game)
    jobs = []
    for b in man['banks']:
        img = bytearray(open(d / b['file'], 'rb').read())
        img[:len(code)] = code
        bf = b.get('facings', {})
        for co, f in [(co, f) for co in b['costumes']
                      for f in bf.get(str(co), facings(COMPOSITED[co]))]:
            md = measure_costume(co, gp, gp.game, dressing, 'settled', facing=f)['model']
            singles, groups, tk = md['posts']
            passes = [(ram['LC_F_RESET'] | ram['LC_F_FORCE'], [1, 3])] + [(0, [])] * 3
            for g in [tuple(g) for g in groups] + [(c,) for c in sorted(singles - {1})]:
                passes += [(0, list(g))] + [(0, [])] * 20
            jobs.append(dict(co=co, f=f, img=img, rd=BankReader(bytes(img), co, f), md=md,
                             passes=passes, st=None, cells=None, state=bytes(stn), blocks=bytes(192),
                             set=len(jobs) & 1))
    m = MPU()
    mem = m.memory
    mem[0x0200:0x0206] = [0x20, 0x00, 0x80, 0x4C, 0x03, 0x02]
    mem[0xCFEA], mem[0xCFEB] = scroll & 0xFF, scroll >> 8
    rnd = random.Random(64)
    loaded = None
    tot = bad = worst = recomposed = 0
    while any(j['passes'] for j in jobs):
        for j in jobs:
            if not j['passes']:
                continue
            flags, chores = j['passes'].pop(0)
            co, rd, md, si = j['co'], j['rd'], j['md'], j['set']
            head = set(md['head'])
            if loaded is not j['img']:
                mem[0x8000:0xC000] = j['img']
                loaded = j['img']
            for z in list(range(0x0B52, st0)) + list(range(st0 + stn, 0x0BC1)) + \
                    list(range(0x0340, 0x03C0)):
                mem[z] = rnd.randrange(256)
            mem[st0:st0 + stn] = j['state']
            for i, (_, blk) in enumerate(sets[si]):    # its sprite blocks, as it left them
                mem[blk * 64:blk * 64 + 64] = j['blocks'][i * 64:i * 64 + 64]
            vic0 = {r: rnd.randrange(256) for r in (0xD010, 0xD015, 0xD01D)}
            for r, v in vic0.items():
                mem[r] = v
            flags |= ram['LC_F_STEP']
            mem[0xCF07] = 0
            mem[ram['LC_IN_COSTUME']] = co
            mem[ram['LC_IN_FACING']] = j['f']
            mem[ram['LC_IN_FLAGS']] = flags
            mem[ram['LC_IN_NCHORE']] = len(chores)
            for i, ch in enumerate(chores):
                mem[ram['LC_IN_CHORES'] + i] = ch
            mem[ram['LC_IN_SET']] = si
            mem[ram['LC_IN_X']], mem[ram['LC_IN_X'] + 1] = ax & 0xFF, ax >> 8
            mem[ram['LC_IN_Y']] = ay
            for z in range(0xB0, 0xC0):
                mem[z] = z ^ 0x5A
            m.pc, m.sp = 0x0200, 0xFF
            c0, n = m.processorCycles, 0
            while m.pc != 0x0203:
                m.step()
                n += 1
                if n > 2_000_000:
                    raise RuntimeError(f'CO_{co:03d} {chores}: runaway')
            worst = max(worst, m.processorCycles - c0)
            recomposed += mem[ram['LC_RES_DIRTY']]
            tot += 1
            ok = all(mem[z] == z ^ 0x5A for z in range(0xB0, 0xC0))
            st = j['st']
            if flags & ram['LC_F_RESET']:
                st = rd.reset()
                j['cells'] = None
            for ch in chores:
                st = rd.decode(st, ch)
            k = rd.draw_key(st)
            lk = tuple(lc for lc in k if lc[0] not in head)
            cells = md['layout_of'].get(lk)
            if cells is not None:
                j['cells'] = cells
                masks = md['masks_of'][lk]
                placed = place(k, md['cels'])
                for i, (cell, msk) in enumerate(zip(cells, masks)):
                    blk = sets[si][i][1]
                    want = [p for lc, p in zip(k, placed)
                            if msk >> md['drawn'].index(lc[0]) & 1]
                    ok &= bytes(mem[blk * 64:blk * 64 + 63]) == ref_cell(want, cell)
            en = xx = msb = 0
            for i, (dx, dy, w) in enumerate(j['cells'] or ()):
                sp, blk = sets[si][i]
                px = ((ax + dx - scroll) << 1) + 24
                if w == XW:
                    xx |= 1 << sp
                if 0 <= px >> 8 < 2:
                    en |= 1 << sp
                    msb |= (px >> 8) << sp
                    ok &= mem[0xD000 + 2 * sp] == px & 0xFF
                    ok &= mem[0xD001 + 2 * sp] == (ay + dy + 50) & 0xFF
                    ok &= mem[0xD027 + sp] == rd.ink and mem[0x07F8 + sp] == blk
            for r, want in ((0xD010, msb), (0xD015, en), (0xD01D, xx)):
                ok &= mem[r] == (vic0[r] & ~set_mask[si] & 0xFF) | want
            st = rd.step(st)
            j['st'] = st
            cur = tuple(mem[ram['LC_CUR'] + i] for i in range(len(md['drawn'])))
            ok &= cur == tuple(l[0] for l in st[1])
            j['state'] = bytes(mem[st0:st0 + stn])
            j['blocks'] = b''.join(bytes(mem[blk * 64:blk * 64 + 64]) for _, blk in sets[si])
            if not ok:
                bad += 1
                if bad <= 5:
                    print(f'  MISMATCH CO_{co:03d} (set {si}) pass with chores {chores}, key {k}')
    print(f'lc_bank.bin ({len(code)} B): {tot} passes, {recomposed} recomposed, '
          f'{bad} mismatched, worst {worst} cycles')
    if bad:
        sys.exit(1)

def cmd_measure(args):
    gp = GamePaths(args.game)
    game = gp.game
    load_decl(gp)
    dressing = dressing_scan(gp, game)
    grand = 0
    for co, f in [(co, f) for co in args.costume or sorted(COMPOSITED)
                  for f in facings(COMPOSITED[co])]:
        r = measure_costume(co, gp, game, dressing, args.model, not args.no_head_union, facing=f)
        data = r['cel_bytes'] + r['anim_bytes'] + r['hash_bytes'] + r['lay_bytes']
        grand += data
        b = r['big']
        print(f"CO_{co:03d} facing {f}  scale {r['scale']:.3f}  chores {r['singles']} + {r['groups']} groups"
              f"  talk {r['talk']}")
        print(f"   states {r['states']}, draw keys {r['keys']} -> layout keys {r['lkeys']}"
              f" (head limbs {r['head']} unioned), cels {r['cels']} (limbs {r['limbs']},"
              f" biggest {b.w}x{b.h}), distinct layouts {r['layouts']}")
        print(f"   cells/layout key {r['hist']}  (1x = needs a 4th cell, clipped)"
              f"  lost {r['lost']}/{r['totpx']} px, worst key {r['worst']} px")
        print(f"   blit bytes/composite avg {r['work_avg']:.0f}, max {r['work_max']}")
        print(f"   bytes: cels {r['cel_bytes']}  anims+cmds {r['anim_bytes']}  hash {r['hash_bytes']}"
              f"  layouts {r['lay_bytes']}  = {data / 1024:.1f} KB"
              f"   (not stored: half-res cels for X-expanded cells, {r['half']} = {r['half_bytes']} B)")
    print(f"TOTAL ({args.model}) {grand / 1024:.1f} KB")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--game', default=None)
    sub = ap.add_subparsers(dest='cmd', required=True)
    m = sub.add_parser('measure')
    m.add_argument('--model', choices=('free', 'grouped', 'settled'), default='settled')
    m.add_argument('--costume', type=int, action='append')
    m.add_argument('--no-head-union', action='store_true',
                   help='key layouts on every drawn limb (no head union)')
    c = sub.add_parser('cycles', help='run tools/graphics/limbcomp/compose.s on py65 over every draw key')
    c.add_argument('--model', choices=('free', 'grouped', 'settled'), default='settled')
    c.add_argument('--costume', type=int, action='append')
    c.add_argument('--sample', type=int, default=0, help='at most N draw keys per costume')
    c.add_argument('--first-cover', action='store_true',
                   help='take the first minimal cover, not the cheapest to composite')
    c.add_argument('--all-cels', action='store_true',
                   help='every cel touching a cell is drawn into it (no per-cell limb masks)')
    sub.add_parser('emit', help='write data/<game>/limb_compositor/ (banks + manifest)')
    sub.add_parser('bankcheck', help='run src/lc_bank.bin on py65 in the emitted banks')
    args = ap.parse_args()
    if args.cmd == 'emit':
        cmd_emit(args)
    elif args.cmd == 'bankcheck':
        cmd_bankcheck(args)
    elif args.cmd == 'measure':
        cmd_measure(args)
    elif args.cmd == 'cycles':
        cmd_cycles(args)


if __name__ == '__main__':
    main()
