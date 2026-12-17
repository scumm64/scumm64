#!/usr/bin/env python3
"""Reachability oracle for a room whose layout scripts re-lock its walkboxes.

Why this exists
---------------
MI1's hell maze (room 39) asks "can the ego walk to cave X?" by walking an
invisible actor there (LS_208: actor 8 parked at the object, actor 9 walked to
it from the ego, reachable iff getDist(8,9) < 8).  SCUMM v4 scripts have no
reachability primitive, so the original borrows the pathfinder.  SCUMM64 has two
NPC sprite slots and LS_207's direction helpers (actors 10/11) already hold
both, so the probe actors never walk and the probe always says "no".

Everything the probe depends on is build-time data: the layout the two
dispatcher scripts rolled (they record it in a global), the box geometry, and
the objects' walk points (moved by the layouts' drawObject calls).  This module
reproduces the probe's answer from that data, porting the pieces of ScummVM's
walk code the answer depends on:

  * adjacency  -- ScummEngine::areBoxesNeighbors (boxes.cpp), which is what
    createBoxMatrix() rebuilds the matrix from after every re-lock;
  * snapping   -- Actor::adjustXYToBeInBox (actor.cpp), v3/v4 flavour, with
    getClosestPtOnBox / closestPtOnLine / checkXYInBoxBounds (boxes.cpp);
  * walking    -- Actor::walkActor gives up at once when getNextBox() finds no
    route, so the walker either reaches the snapped destination or does not
    move at all.

so probe(ego_box, target) = the snapped destination is in ego_box's connected
component AND it is within 8 (Chebyshev, getDist) of the object's walk point.

The emitter half (see `emit_probe_script`) turns the answer table into a
replacement SCUMM v4 script for the probe, which the normal converter then
translates like any other script.  Which scripts play which role is game
knowledge and comes from patches.json ("maze_oracle"), never from here.

Usage:
    python3 tools/convert/maze_oracle.py --room 39 --dump        # print the table
    python3 tools/convert/maze_oracle.py --room 39 -o OUT.dmp     # emit the probe
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import itertools
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / 'convert/re'))
from game_paths import GamePaths  # noqa: E402
from scumm_reader import make_reader  # noqa: E402

BOX_INVISIBLE = 0x80


# --------------------------------------------------------------------------
# ScummVM ports (engines/scumm/boxes.cpp, actor.cpp) -- keep them literal.
# C integer division truncates toward zero; Python's // floors.
# --------------------------------------------------------------------------

def _cdiv(a, b):
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def load_boxes(bx_path):
    """[(ul, ur, lr, ll)] in raw SCUMM coordinates, from a BX.dmp."""
    d = Path(bx_path).read_bytes()
    assert d[4:6] == b'BX', bx_path
    n = d[6]
    boxes = []
    for i in range(n):
        c = struct.unpack('<8h', d[7 + 20 * i:7 + 20 * i + 16])
        boxes.append(((c[0], c[1]), (c[2], c[3]), (c[4], c[5]), (c[6], c[7])))
    return boxes


def are_boxes_neighbors(b1, b2):
    """ScummEngine::areBoxesNeighbors minus the invisibility test (the caller
    filters by the open set)."""
    box2 = [list(p) for p in b1]
    box = [list(p) for p in b2]
    for _ in range(4):
        for _ in range(4):
            ul2, ur2 = box2[0], box2[1]
            ul, ur = box[0], box[1]
            if ur2[0] == ul2[0] and ul[0] == ul2[0] and ur[0] == ul2[0]:
                a0, a1 = sorted((ul2[1], ur2[1]))
                c0, c1 = sorted((ul[1], ur[1]))
                if not (c1 < a0 or c0 > a1 or
                        ((c0 == a1 or c1 == a0) and a1 != a0 and c0 != c1)):
                    return True
            if ur2[1] == ul2[1] and ul[1] == ul2[1] and ur[1] == ul2[1]:
                a0, a1 = sorted((ul2[0], ur2[0]))
                c0, c1 = sorted((ul[0], ur[0]))
                if not (c1 < a0 or c0 > a1 or
                        ((c0 == a1 or c1 == a0) and a1 != a0 and c0 != c1)):
                    return True
            box2 = box2[1:] + box2[:1]
        box = box[1:] + box[:1]
    return False


def _closest_pt_on_line(s, e, p):
    lx, ly = e[0] - s[0], e[1] - s[1]
    if e[0] == s[0]:
        rx, ry = s[0], p[1]
    elif e[1] == s[1]:
        rx, ry = p[0], s[1]
    else:
        dist = lx * lx + ly * ly
        if abs(lx) > abs(ly):
            a = _cdiv(s[0] * ly, lx)
            b = _cdiv(p[0] * lx, ly)
            c = _cdiv((a + b - s[1] + p[1]) * ly * lx, dist)
            rx, ry = c, _cdiv(c * ly, lx) - a + s[1]
        else:
            a = _cdiv(s[1] * lx, ly)
            b = _cdiv(p[1] * ly, lx)
            c = _cdiv((a + b - s[0] + p[0]) * ly * lx, dist)
            rx, ry = _cdiv(c * lx, ly) - a + s[0], c
    if abs(ly) < abs(lx):
        if lx > 0:
            if rx < s[0]:
                rx, ry = s
            elif rx > e[0]:
                rx, ry = e
        else:
            if rx > s[0]:
                rx, ry = s
            elif rx < e[0]:
                rx, ry = e
    else:
        if ly > 0:
            if ry < s[1]:
                rx, ry = s
            elif ry > e[1]:
                rx, ry = e
        else:
            if ry > s[1]:
                rx, ry = s
            elif ry < e[1]:
                rx, ry = e
    return rx, ry


def _closest_pt_on_box(box, p):
    ul, ur, lr, ll = box
    best, out = 0xFFFFFF, None
    for s, e in ((ul, ur), (ur, lr), (lr, ll), (ll, ul)):
        t = _closest_pt_on_line(s, e, p)
        d = (p[0] - t[0]) ** 2 + (p[1] - t[1]) ** 2
        if d < best:
            best, out = d, t
    return best, out


def _compare_slope(p1, p2, p3):
    return (p2[1] - p1[1]) * (p3[0] - p1[0]) <= (p3[1] - p1[1]) * (p2[0] - p1[0])


def _in_box(box, p):
    """checkXYInBoxBounds, v4 flavour (no line-segment special case)."""
    ul, ur, lr, ll = box
    xs, ys = (ul[0], ur[0], lr[0], ll[0]), (ul[1], ur[1], lr[1], ll[1])
    if p[0] < min(xs) or p[0] > max(xs) or p[1] < min(ys) or p[1] > max(ys):
        return False
    return (_compare_slope(ul, ur, p) and _compare_slope(ur, lr, p) and
            _compare_slope(lr, ll, p) and _compare_slope(ll, ul, p))


def _quick_reject(box, p, t):
    xs = [q[0] for q in box]
    ys = [q[1] for q in box]
    return (p[0] - t > max(xs) or p[0] + t < min(xs) or
            p[1] - t > max(ys) or p[1] + t < min(ys))


def adjust_xy(boxes, open_set, p):
    """Actor::adjustXYToBeInBox for a non-player, box-respecting actor.
    -> ((x, y), box) ; box None when nothing is open."""
    last = None
    for threshold in (30, 80, 0):
        best, best_box = 0xFFFF, None
        for b in range(len(boxes) - 1, -1, -1):      # firstValidBox = 0 (v4)
            if b not in open_set:
                continue
            if threshold > 0 and _quick_reject(boxes[b], p, threshold):
                continue
            if _in_box(boxes[b], p):
                return p, b
            d, pt = _closest_pt_on_box(boxes[b], p)
            if d < best:
                last = pt
                if d == 0:
                    return pt, b
                best, best_box = d, b
        if threshold == 0 or threshold * threshold >= best:
            return last, best_box
    return last, None


# --------------------------------------------------------------------------
# Reading the room's own scripts
# --------------------------------------------------------------------------

def _lit(v):
    return v.get('value') if isinstance(v, dict) and v.get('type') == 'literal' else None


def _local(v):
    return v.get('id') if isinstance(v, dict) and v.get('type') == 'local' else None


def read_script(path):
    b = Path(path).read_bytes()
    hl = 6 if b[4:6] in (b'EN', b'EX') else 7
    return make_reader(b[hl:]).disasm_all()


def parse_layout_script(insts):
    """-> (locked_range:set, {K: {'open': set, 'draw': {obj: (cx, cy)}}},
          selector_local, record_global)

    The dispatcher idiom: lock a range with a Local loop, pick Local[S], record
    it in a global (anti-repeat), then `if (Local[S] == K) { drawObject...;
    setBoxFlags(b, 0)... }` per layout."""
    locked = set()
    for i, inst in enumerate(insts):
        if inst['type'] == 'set_box_flags' and _lit(inst.get('val')) == 128:
            b = inst.get('box')
            if _lit(b) is not None:
                locked.add(_lit(b))
            elif _local(b) is not None:
                # Local[n] loop: the move before it is the start, the
                # compare after the increment is the bound.
                lid = _local(b)
                start = next(_lit(x.get('value')) for x in reversed(insts[:i])
                             if x['type'] == 'move' and _local(x.get('result')) == lid)
                bound = next(_lit(x.get('value')) for x in insts[i:]
                             if x['type'].startswith('cond_') and _local(x.get('var')) == lid)
                locked.update(range(start, bound + 1))
    layouts, cur, sel = {}, None, None
    for inst in insts:
        if (inst['type'] == 'cond_eq' and _local(inst.get('var')) is not None
                and _lit(inst.get('value')) is not None
                and _lit(inst['value']) > 0):
            if sel is None or _local(inst['var']) == sel:
                sel = _local(inst['var'])
                cur = layouts.setdefault(_lit(inst['value']), {'open': set(), 'draw': {}})
                continue
        if cur is None:
            continue
        if inst['type'] == 'draw_object' and _lit(inst.get('x')) not in (None, 255):
            cur['draw'][_lit(inst['obj'])] = (_lit(inst['x']), _lit(inst['y']))
        elif inst['type'] == 'set_box_flags' and _lit(inst.get('val')) == 0:
            cur['open'].add(_lit(inst['box']))
    record = None
    for inst in insts:
        if (inst['type'] == 'move' and _local(inst.get('value')) == sel
                and inst.get('result', {}).get('type') == 'global'):
            record = inst['result']['id']
    return locked, layouts, sel, record


class Maze:
    """All the data the probe's answer depends on, for one room."""

    def __init__(self, room, spec, gp=None):
        gp = gp or GamePaths()
        self.room = room
        self.spec = spec
        rdir = next(Path(gp.base, 'unpacked').glob(f'DISK*/LE/LF_{room:03d}/RO'))
        self.boxes = load_boxes(rdir / 'BX.dmp')
        n = len(self.boxes)
        self.adj = {i: {j for j in range(n) if j != i and
                        are_boxes_neighbors(self.boxes[i], self.boxes[j])}
                    for i in range(n)}
        sdir = rdir / 'scripts'
        self.halves = []
        for name in spec['layout_scripts']:
            locked, layouts, sel, record = parse_layout_script(read_script(sdir / f'{name}.dmp'))
            assert layouts and record is not None, f'{name}: layout idiom not recognised'
            self.halves.append({'script': name, 'locked': locked,
                                'layouts': layouts, 'record': record})
        self.all_locked = set().union(*(h['locked'] for h in self.halves))
        self.always = set(range(n)) - self.all_locked
        # Object walk points and static positions (RAW SCUMM units).
        objs = {}
        objects_json = Path(gp.base, 'rooms').glob(f'room_{room:03d}_*/objects.json')
        for o in json.load(open(next(objects_json))):
            objs[o['id']] = o
        self.objects = objs
        # The probe's targets: every literal the picker loads into the
        # probe's argument local.
        picker = read_script(sdir / f"{spec['picker_script']}.dmp")
        arg = spec['picker_arg_local']
        self.targets = sorted({_lit(i['value']) for i in picker
                               if i['type'] == 'move' and _local(i.get('result')) == arg
                               and _lit(i.get('value')) is not None})

    # -- one lock state ---------------------------------------------------
    def open_set(self, combo, order):
        """Boxes open after the dispatchers ran in `order` (indices into
        self.halves, last one wins), each having picked combo[i]."""
        flags = {b: 0 for b in range(len(self.boxes))}
        for b in self.all_locked:
            flags[b] = BOX_INVISIBLE
        for hi in order:
            h = self.halves[hi]
            for b in h['locked']:
                flags[b] = BOX_INVISIBLE
            for b in h['layouts'][combo[hi]]['open']:
                flags[b] = 0
        return {b for b, f in flags.items() if not f & BOX_INVISIBLE}

    def walk_point(self, obj, combo):
        o = self.objects[obj]
        x, y = o['walk_x'], o['walk_y']
        for hi, h in enumerate(self.halves):
            d = h['layouts'][combo[hi]]['draw'].get(obj)
            if d is not None:
                # o5_drawObject: od.walk += new_pos*8 - od.pos
                return (x + d[0] * 8 - o['x'], y + d[1] * 8 - o['y'])
        return (x, y)

    def drawn(self, obj, combo):
        """Is obj on screen in this combo?  Objects no dispatcher ever draws
        are permanent; the rest are parked off-room unless their layout draws
        them (LS_206 rejects a parked candidate before probing)."""
        dispatched = any(obj in L['draw'] for h in self.halves
                         for L in h['layouts'].values())
        if not dispatched:
            return True
        return any(obj in h['layouts'][combo[hi]]['draw']
                   for hi, h in enumerate(self.halves))

    def components(self, open_set):
        comp = {}
        for s in sorted(open_set):
            if s in comp:
                continue
            comp[s] = s
            stack = [s]
            while stack:
                i = stack.pop()
                for j in self.adj[i]:
                    if j in open_set and j not in comp:
                        comp[j] = s
                        stack.append(j)
        return comp

    def probe_table(self, combo, order):
        """{target: set of ego boxes from which LS_208 would answer 1}."""
        op = self.open_set(combo, order)
        comp = self.components(op)
        out = {}
        for t in self.targets:
            wp = self.walk_point(t, combo)
            dest, dbox = adjust_xy(self.boxes, op, wp)
            if dbox is None or max(abs(dest[0] - wp[0]), abs(dest[1] - wp[1])) >= 8:
                out[t] = set()
                continue
            out[t] = {b for b in op if comp[b] == comp[dbox]}
        return out

    def combos(self):
        return list(itertools.product(*(sorted(h['layouts']) for h in self.halves)))


# --------------------------------------------------------------------------
# Runtime model: what the replacement probe computes, and its self-check
# --------------------------------------------------------------------------

class ProbeModel:
    """The replacement probe's decision procedure, as data.

    The ego's position is summarised as one of a few NODES:
      * a seam node (side, level) when the ego stands where the crossing
        cutscene leaves it: x inside that side's landing window (every landing
        a real crossing produces, in SCUMM64 units), level from y.  Its mask bits
        come from the boxes that touch the other half at that level;
      * otherwise the group of the cave it came out of (the teleport's global):
        the caves each dispatcher draws form one group per half, and objects no
        dispatcher draws (the fixed cave) one group each.
    For every layout combination, each TARGET group gets a bitmask over those
    nodes: bit n set = the probe answers 1 from node n.  Nodes on the right-hand
    seam (the side the ego reaches after the LEFT half re-rolled) take their
    bits from the lock state in which the first dispatcher ran last; every
    other node from room-entry order.  `verify()` replays every scenario the
    probe is asked in and compares against probe_table(); the build refuses a
    model that disagrees anywhere.
    """

    WINDOW = 2          # SCUMM64 px either side of a crossing landing

    def __init__(self, maze, x_scale):
        m = self.m = maze
        spec = m.spec
        self.x_scale = x_scale
        self.side_of = {}
        for hi, h in enumerate(m.halves):
            for b in h['locked']:
                self.side_of[b] = hi
        # Seam levels: connected groups of the cross-half adjacency.
        cross = [(a, b) for a in m.adj for b in m.adj[a]
                 if a in self.side_of and b in self.side_of
                 and self.side_of[a] != self.side_of[b] and a < b]
        levels = []
        for a, b in cross:
            hit = [lv for lv in levels if a in lv or b in lv]
            merged = set((a, b)).union(*hit) if hit else {a, b}
            levels = [lv for lv in levels if lv not in hit] + [merged]
        # Top level first (smaller y), so node order is stable.
        levels.sort(key=lambda lv: min(min(p[1] for p in m.boxes[b]) for b in lv))
        self.nodes = []                       # (kind, key, boxes|objs)
        for side in range(len(m.halves)):
            for li, lv in enumerate(levels):
                self.nodes.append(('seam', (side, li),
                                   sorted(b for b in lv if self.side_of[b] == side)))
        self.came_from_objs = self._came_from_objs()
        self.groups = []                      # target / came-from groups
        for hi, h in enumerate(m.halves):
            objs = sorted({o for L in h['layouts'].values() for o in L['draw']}
                          & set(m.targets))
            if objs:
                self.groups.append(objs)
        for t in m.targets:
            if not any(t in g for g in self.groups):
                self.groups.append([t])
        for g in self.groups:
            if set(g) & self.came_from_objs:
                self.nodes.append(('cave', tuple(g), g))
        self.right_seam = {i for i, n in enumerate(self.nodes)
                           if n[0] == 'seam' and n[1][0] == len(m.halves) - 1}
        # Where the ego stands decides the node -- NOT its walkbox: SCUMM64's
        # getActorWalkBox is find_box, the first box CONTAINING the point in
        # index order, locked or not, while SCUMM's _walkbox is the open box
        # adjustXYToBeInBox chose.  Cave mouths on a seam line (room 39's cave
        # 507 at (292,56) lies on box 28) then read as the seam.  A crossing
        # leaves the ego exactly at seam_walk_x, which no cave mouth is near
        # (verify() asserts it), so position is unambiguous.
        ys = [(min(min(p[1] for p in m.boxes[b]) for b in lv),
               max(max(p[1] for p in m.boxes[b]) for b in lv)) for lv in levels]
        self.level_splits = [(ys[i][1] + ys[i + 1][0]) // 2 for i in range(len(ys) - 1)]
        # The window per side spans every landing a real crossing produces
        # (the walk target is snapped, so it is not always seam_walk_x itself).
        self.landings = [self._landings(side) for side in range(len(spec['seam_walk_x']))]
        self.windows = []
        for side, lands in enumerate(self.landings):
            xs = {int(p[0] * x_scale) for _, _, _, p in lands}
            self.windows.append((min(xs), max(xs)))
        assert len(self.nodes) <= 7, 'masks are packed 2 per 16-bit word'
        # Exclusivity: a group shares one mask, so a combo draws <= 1 member.
        for combo in m.combos():
            for g in self.groups:
                assert sum(m.drawn(t, combo) for t in g if len(g) > 1) <= 1, (combo, g)

    def _came_from_objs(self):
        m = self.m
        gid = m.spec['came_from_global']
        sdir = next(Path(GamePaths().base, 'unpacked').glob(
            f'DISK*/LE/LF_{m.room:03d}/RO/scripts'))
        objs = set()
        for f in sorted(sdir.glob('*.dmp')):
            for i in read_script(f):
                r = i.get('result') or {}
                if (i['type'] == 'move' and r.get('type') == 'global'
                        and r.get('id') == gid and _lit(i.get('value'))):
                    objs.add(_lit(i['value']))
        return objs & set(m.targets)

    def _landings(self, side):
        """Every real crossing into `side`: [(combo, order, box, pos)].
        The cutscene walks the ego to (seam_walk_x[side], its own y); y is a
        seam level's, and the crossing only happened if the ego ends on one of
        `side`'s seam boxes (else it could not get across and did not move)."""
        m = self.m
        n = len(m.halves)
        x = m.spec['seam_walk_x'][side]
        # Crossing INTO `side` re-rolls the other half, which then runs last.
        order = tuple(i for i in range(n) if i != 1 - side) + (1 - side,)
        seam_side = {b for kind, key, mem in self.nodes if kind == 'seam'
                     and key[0] == side for b in mem}
        seam_all = {b for kind, key, mem in self.nodes if kind == 'seam' for b in mem}
        ys = sorted({y for b in seam_all for y in range(
            min(p[1] for p in m.boxes[b]), max(p[1] for p in m.boxes[b]) + 1)})
        out = []
        for combo in m.combos():
            ops = m.open_set(combo, order)
            seen = set()
            for y in ys:
                p, b = adjust_xy(m.boxes, ops, (x, y))
                if b is None or b in seen:
                    continue
                seen.add(b)
                if b in seam_side:
                    out.append((combo, order, b, p))
        return out

    def node_of(self, pos, came_from):
        """pos = the ego's SCUMM position; the probe sees it in SCUMM64 units."""
        mx = int(pos[0] * self.x_scale)
        for side, (lo, hi) in enumerate(self.windows):
            if lo <= mx <= hi:
                level = sum(pos[1] > sp for sp in self.level_splits)
                for n, (kind, key, members) in enumerate(self.nodes):
                    if kind == 'seam' and key == (side, level):
                        return n
        for n, (kind, key, members) in enumerate(self.nodes):
            if kind == 'cave' and came_from in members:
                return n
        return None

    def masks(self, combo):
        """{group index: mask}"""
        m = self.m
        entry = m.probe_table(combo, tuple(range(len(m.halves))))
        other = m.probe_table(combo, tuple(reversed(range(len(m.halves)))))
        out = {}
        for gi, g in enumerate(self.groups):
            mask = 0
            for n, (kind, key, members) in enumerate(self.nodes):
                tab = other if n in self.right_seam else entry
                for t in g:
                    if not m.drawn(t, combo):
                        continue
                    if kind == 'seam':
                        hit = any(b in tab[t] for b in members)
                        # every open member box must agree (one component)
                        op = m.open_set(combo, (tuple(reversed(range(len(m.halves))))
                                                if n in self.right_seam
                                                else tuple(range(len(m.halves)))))
                        vals = {b in tab[t] for b in members if b in op}
                        assert len(vals) <= 1, ('seam level split', combo, key, t)
                    else:
                        hit = self._cave_hit(combo, members, t, entry)
                    if hit:
                        mask |= 1 << n
            out[gi] = mask
        return out

    def _cave_hit(self, combo, members, t, tab):
        """Probe answer when the ego stands where it came out of a cave of
        `members` (entry order)."""
        m = self.m
        op = m.open_set(combo, tuple(range(len(m.halves))))
        ans = set()
        for c in members:
            if not m.drawn(c, combo):
                continue
            box = self._ego_box_at_cave(combo, c, op)
            if box is not None:
                ans.add(box in tab[t])
        assert len(ans) <= 1
        return ans.pop() if ans else False

    def _ego_at_cave(self, combo, c, op):
        wp = self.m.walk_point(c, combo)
        return adjust_xy(self.m.boxes, op, wp)

    def _ego_box_at_cave(self, combo, c, op):
        return self._ego_at_cave(combo, c, op)[1]

    # -- the self-check ---------------------------------------------------
    def verify(self):
        """Replay: (a) room entry out of every drawn came-from cave; (b) the
        crossing cutscene landing at every reachable (seam_x, y).  Returns the
        number of cases checked; raises on the first disagreement."""
        m = self.m
        n_halves = len(m.halves)
        checked = 0
        self.skipped = 0            # (kept for the report; landings are pre-filtered)
        for combo in m.combos():
            masks = self.masks(combo)
            entry_order = tuple(range(n_halves))
            cases = []
            op = m.open_set(combo, entry_order)
            for c in sorted(self.came_from_objs):
                if not m.drawn(c, combo):
                    continue
                pos, box = self._ego_at_cave(combo, c, op)
                mx = int(pos[0] * self.x_scale)
                assert not any(lo <= mx <= hi for lo, hi in self.windows), \
                    f'{combo}: cave {c} mouth at SCUMM64 x={mx} sits in a seam window'
                cases.append((entry_order, box, pos, c, f'entry from {c}'))
            for side, lands in enumerate(self.landings):
                for c2, order, b, p in lands:
                    if c2 == combo:
                        cases.append((order, b, p, None, f'crossed to side {side} at {p}'))
            for order, box, pos, came, why in cases:
                truth = m.probe_table(combo, order)
                node = self.node_of(pos, came)
                for gi, g in enumerate(self.groups):
                    for t in g:
                        if not m.drawn(t, combo) or t == came:
                            continue
                        want = box in truth[t]
                        got = node is not None and bool(masks[gi] >> node & 1)
                        if want != got:
                            raise AssertionError(
                                f'probe model disagrees: combo={combo} {why} '
                                f'ego box {box} node {node} target {t}: '
                                f'truth {want}, model {got}')
                        checked += 1
        return checked


# --------------------------------------------------------------------------
# Emitter: the replacement probe as MI64 bytecode
# --------------------------------------------------------------------------

def emit_probe(conv, maze, remap, gremap, ops, x_scale):
    """Append the replacement probe to `conv` (a ScriptConverter whose caller
    already emitted the argument prologue: target object in Local[0]).

    remap:  SCUMM object id -> SCUMM64 id;  gremap: SCUMM global -> SCUMM64 global;
    ops:    the opcode namespace (scumm2mi64.opcodes).
    x_scale: SCUMM x -> SCUMM64 x (the room's --x-scale).
    Uses Local[1..6] as scratch.
    """
    model = ProbeModel(maze, x_scale)
    n = model.verify()
    spec = maze.spec
    E = conv.emit
    lab = iter(range(0x7F000000, 0x7FFFFFFF))   # synthetic label keys

    def label():
        return next(lab)

    def jz(t):
        E(ops.OP_JZ)
        conv.emit_jump_fixup(t)

    def jnz(t):
        E(ops.OP_JNZ)
        conv.emit_jump_fixup(t)

    def jmp(t):
        E(ops.OP_JMP)
        conv.emit_jump_fixup(t)

    def ldi(v):
        E(ops.OP_LDI, v & 0xFF, (v >> 8) & 0xFF)

    res = gremap(spec['probe_result_global'])
    done = label()
    # SCUMM's putActor is synchronous and SCUMM64's is queued: in the entry chain
    # the teleport's put is still pending here.  One tick lets it land (the
    # original probe spent many ticks walking, so the caller already waits).
    E(ops.OP_YIELD)
    ldi(0)
    E(ops.OP_STG, res)
    E(ops.OP_GETACTX, 1)
    E(ops.OP_STL, 1)                              # Local[1] = ego x (SCUMM64 units)
    E(ops.OP_GETACTY, 1)
    E(ops.OP_STL, 5)                              # Local[5] = ego y (scratch)
    node_labels = [label() for _ in model.nodes]
    for side, (lo, hi) in enumerate(model.windows):
        not_here = label()
        E(ops.OP_LDL, 1)
        ldi(lo)
        E(ops.OP_GE)
        jz(not_here)
        E(ops.OP_LDL, 1)
        ldi(hi)
        E(ops.OP_LE)
        jz(not_here)
        # level = number of splits above y; test from the lowest level up
        levels = sorted({key[1] for kind, key, _ in model.nodes
                         if kind == 'seam' and key[0] == side}, reverse=True)
        for level in levels:
            ni = next(i for i, (k, key, _) in enumerate(model.nodes)
                      if k == 'seam' and key == (side, level))
            if level == 0:
                jmp(node_labels[ni])
            else:
                E(ops.OP_LDL, 5)
                ldi(model.level_splits[level - 1])
                E(ops.OP_GT)
                jnz(node_labels[ni])
        conv.record_label(not_here)
    came = gremap(spec['came_from_global'])
    for ni, (kind, key, members) in enumerate(model.nodes):
        if kind != 'cave':
            continue
        for o in members:
            E(ops.OP_LDG, came)
            ldi(remap(o))
            E(ops.OP_EQ)
            jnz(node_labels[ni])
    jmp(done)                                     # unknown position: answer 0
    select = label()
    for ni in range(len(model.nodes)):
        conv.record_label(node_labels[ni])
        ldi(1 << ni)
        E(ops.OP_STL, 2)                          # Local[2] = node bit
        ldi(1 << (ni + 7))
        E(ops.OP_STL, 3)                          # Local[3] = node bit << 7
        jmp(select)
    # -- per-combo masks: Local[4..6] = three words, two groups per word
    conv.record_label(select)
    ng = len(model.groups)
    assert ng <= 6
    for w in range(3):
        ldi(0)
        E(ops.OP_STL, 4 + w)
    test = label()
    rec = [gremap(h['record']) for h in maze.halves]
    by_first = {}
    for combo in maze.combos():
        by_first.setdefault(combo[0], []).append(combo)
    for first, combos in sorted(by_first.items()):
        nxt_first = label()
        E(ops.OP_LDG, rec[0])
        ldi(first)
        E(ops.OP_EQ)
        jz(nxt_first)
        for combo in combos:
            nxt = label()
            E(ops.OP_LDG, rec[1])
            ldi(combo[1])
            E(ops.OP_EQ)
            jz(nxt)
            mk = model.masks(combo)
            for w in range(3):
                word = 0
                for k in range(2):
                    gi = 2 * w + k
                    if gi < ng:
                        word |= mk[gi] << (7 * k)
                if word:
                    ldi(word)
                    E(ops.OP_STL, 4 + w)
            jmp(test)
            conv.record_label(nxt)
        jmp(done)                                 # unknown second layout
        conv.record_label(nxt_first)
    jmp(done)                                     # unknown first layout
    # -- dispatch on the target: group gi lives in word gi//2, half gi%2
    conv.record_label(test)
    hit = label()
    for gi, g in enumerate(model.groups):
        grp = label()
        for t in g:
            E(ops.OP_LDL, 0)
            ldi(remap(t))
            E(ops.OP_EQ)
            jnz(grp)
        skip = label()
        jmp(skip)
        conv.record_label(grp)
        E(ops.OP_LDL, 4 + gi // 2)
        E(ops.OP_LDL, 2 + gi % 2)
        E(ops.OP_BAND)
        jnz(hit)
        jmp(done)
        conv.record_label(skip)
    jmp(done)
    conv.record_label(hit)
    ldi(1)
    E(ops.OP_STG, res)
    conv.record_label(done)
    E(ops.OP_STOP)
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--room', type=int, required=True)
    ap.add_argument('--x-scale', type=float, default=0.5)
    ap.add_argument('--dump', action='store_true', help='print every combo\'s masks')
    ap.add_argument('--json', help='write {combo: {target: [ego boxes]}} for cross-checks')
    args = ap.parse_args()
    gp = GamePaths()
    spec = json.load(open(gp.patches))['maze_oracle'][str(args.room)]
    m = Maze(args.room, spec, gp)
    model = ProbeModel(m, args.x_scale)
    print('windows', model.windows, 'level splits', model.level_splits)
    print('targets', m.targets, 'groups', model.groups)
    print('nodes', [(k, key, mem) for k, key, mem in model.nodes])
    print('verified', model.verify(), 'probe answers against the ScummVM-port table;',
          model.skipped, 'crossing landings skipped (ego could not reach the far side)')
    if args.dump:
        for combo in m.combos():
            print(combo, {tuple(model.groups[g]): f'{v:07b}' for g, v in model.masks(combo).items()})
    if args.json:
        out = {}
        for combo in m.combos():
            for order in (tuple(range(len(m.halves))), tuple(reversed(range(len(m.halves))))):
                out[f'{combo[0]},{combo[1]},{"".join(map(str, order))}'] = {
                    str(t): sorted(v) for t, v in m.probe_table(combo, order).items()}
        json.dump(out, open(args.json, 'w'), indent=1)


if __name__ == '__main__':
    main()
