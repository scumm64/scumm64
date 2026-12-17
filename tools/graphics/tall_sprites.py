"""Full-size characters (game.json "tall_sprites"): the bake.

A tall figure is 63 rows.  Rows 0-20 are the head cell, 1:1.  Rows 21-62 are
the body: 21 stored rows the VIC shows twice ($D017).  Byte 63 of the head cell
(the VIC does not fetch it) is the frame's SHAPE, which the engine reads from
the cell it shows (src/game/tall.inc):

  0 NORMAL   42 rows, two cells (128 B): a figure that fits at full size
  1 STRETCH  one body cell, 12 px wide, over-wide rows squeezed (128 B)
  2 T        the body is two cells side by side, 24 px wide (192 B)

Every pooled costume of a tall_sprites game is drawn at the ego's world scale
and gets shape 0 or 1 by its own height.  The costumes of `ego_t` also get a T
blob under pool id costume | $80 (build_crt.py), which the ego wears.

game.json "tall_sprites":
  ego_t       costumes the ego can wear, baked as T
  pre_chores  {costume: [chores]}: the chores posted before the one drawn
              (default [1], SCUMM's init chore), as scripts leave the limbs --
              a helmet that only its own chore puts on
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import render_costume as rc

NORMAL, STRETCH, T = 0, 1, 2
X0, COLS, TALL = 16, 32, 63
T_DIR = 36                      # 4 facings x (stand, 6 walk, 2 talk)
T_SLOT = 192
WALK_FRAMES = 6
EGO_T_ID = 0x80

_CFG = None


def cfg():
    global _CFG
    if _CFG is None:
        try:
            from game_paths import GamePaths
            _CFG = GamePaths().manifest().get('tall_sprites') or {}
        except FileNotFoundError:
            _CFG = {}
    return _CFG


def enabled():
    return bool(cfg())


def _pre_chores(path):
    return cfg().get('pre_chores', {}).get(str(rc._costume_id_of(path)), [1])


# --- the figure: SCUMM limb state -------------------------------------------

def _seq(c, b, e):
    """A limb's cel slots; the 0x78 sound commands draw nothing new."""
    return [i for i in range(b, e + 1)
            if c.data[c.anim_cmds_base + i] & 0x7F != 0x78] or [b]


def limbs(c, anims):
    """Limb state after anims [(anim, step)...]: limbs persist from anim to
    anim, an FFFF entry turns a limb OFF, sound slots drop out of the loop."""
    state = [rc.LimbState() for _ in range(16)]
    d = c.data
    for anim, step in anims:
        if anim >= c.num_anim:
            continue
        r = rc.u16(d, c.data_offsets_base + anim * 2)
        if not r:
            continue
        mask = rc.u16(d, r)
        r += 2
        for i in range(16):
            if not mask & (0x8000 >> i):
                continue
            limb = state[i]
            j = rc.u16(d, r)
            r += 2
            if j == 0xFFFF:
                limb.curpos, limb.active = 0xFFFF, False
                continue
            extra = d[r]
            r += 1
            cmd = d[c.anim_cmds_base + j]
            if cmd == rc.CMD_UNSTOP:
                limb.stopped = False
            elif cmd == rc.CMD_STOP:
                limb.stopped = True
            else:
                q = _seq(c, j, j + (extra & 0x7F))
                limb.curpos, limb.end, limb.active = q[step % len(q)], q[-1], True
    return state


def walk_len(c, od):
    n = [len(_seq(c, l.curpos & 0x7FFF, l.end)) for l in rc.decode_anim(c, 8 + od)
         if l.active and l.curpos != 0xFFFF]
    return max(n) if n else 1


def figure(c, path, od, mirror, anim=None, step=0):
    """The costume facing `od` (SCUMM oldDir) after its pre-chores and, if
    given, `anim` (a chore's first anim: 8 = walk, 16 = talk) at `step`."""
    anims = [(b * 4 + od, 0) for b in _pre_chores(path)]
    if anim is not None:
        anims.append((anim + od, step))
    return rc._composite_limbs(c, limbs(c, anims), mirror)


# --- scale and shape ---------------------------------------------------------

_HEIGHT, _WORLD = {}, {}


def height(c, path):
    """Rows from the feet up of the tallest stand / walk frame, unscaled."""
    if path not in _HEIGHT:
        h = 1
        for fac in range(4):
            od, mir = rc.scumm_facing_render(c, fac)
            for an, st in [(None, 0)] + [(8, k) for k in range(walk_len(c, od))]:
                f = figure(c, path, od, mir, an, st)
                top = rc._content_bbox(f)[0] if f else None
                if f and rc._content_bbox(f)[1] >= 0:
                    h = max(h, f.oy - top + 1)
        _HEIGHT[path] = h
    return _HEIGHT[path]


def world_scale():
    """The primary ego costume fills the 63 rows; everybody shares its scale."""
    if 's' not in _WORLD:
        import anim_frames
        from game_paths import GamePaths
        p = anim_frames.find_costume(int(GamePaths().manifest()['ego']['costume']))
        p = str(p)
        _WORLD['s'] = min(1.0, TALL / height(rc.load_costume(p), p))
    return _WORLD['s']


def scale(c, path):
    return min(world_scale(), TALL / height(c, path))


def shape_of(c, path):
    return STRETCH if height(c, path) * scale(c, path) > rc.SPR_H + 0.5 else NORMAL


# --- the cells ---------------------------------------------------------------

def rows63(fig, s):
    out = []
    for r in range(TALL):
        sy = fig.oy + int(round((r - (TALL - 1)) / s))
        row = []
        for dx in range(-X0, X0):
            sx = fig.ox + dx * 2
            row.append(fig.grid[sy][sx] if 0 <= sy < fig.h and 0 <= sx < fig.w else -1)
        out.append(row)
    return out


def halve(rows):
    """The 42 body rows -> 21, per pixel the value its neighbours agree with."""
    out = []
    for k in range(21, TALL, 2):
        a, b, p = rows[k], rows[k + 1], rows[k - 1]
        q = rows[k + 2] if k + 2 < TALL else b
        m = []
        for x in range(COLS):
            va, vb = a[x], b[x]
            if va == vb:
                m.append(va)
                continue

            def votes(v):
                n = (p[x] == v) + (q[x] == v)
                for nx in (x - 1, x + 1):
                    if 0 <= nx < COLS:
                        n += (a[nx] == v) + (b[nx] == v)
                return n
            m.append(va if votes(va) >= votes(vb) else vb)
        out.append(m)
    return out


def squeeze(body):
    """Rows wider than 12 px narrowed to fit, each with its neighbours."""
    def need(r):
        ex = [x - X0 for x, v in enumerate(r) if v >= 0]
        return max(1.0, -min(ex) / 6.0, (max(ex) + 1) / 6.0) if ex else 1.0
    k = [need(r) for r in body]
    out = []
    for i, r in enumerate(body):
        near = k[max(0, i - 1):i + 2]
        f = max(k[i], sum(near) / len(near))
        n = []
        for dx in range(-X0, X0):
            sx = X0 + int(round(dx * f))
            n.append(r[sx] if 0 <= sx < COLS else -1)
        out.append(n)
    return out


def cell(rows, x0, mc0, mc1, ink, pad=0):
    code = {mc0: 1, mc1: 3, ink: 2}
    out = bytearray()
    for r in rows:
        for b in range(3):
            v = 0
            for p in range(4):
                e = r[X0 + x0 + b * 4 + p]
                v |= (code[rc._nearest_c64(e, [mc0, mc1, ink])] if e >= 0 else 0) << (6 - 2 * p)
            out.append(v)
    out.append(pad)
    return bytes(out)


def frame(fig, s, mc0, mc1, spr, shape):
    """One frame's cells, or None for a blank figure."""
    if fig is None or rc._content_bbox(fig)[1] < 0:
        return None
    up, lo = rc.spr_halves(spr)
    rows = rows63(fig, s)
    if shape == NORMAL:
        return (cell(rows[21:42], -6, mc0, mc1, up, NORMAL)
                + cell(rows[42:], -6, mc0, mc1, lo))
    body = halve(rows)
    head = cell(rows[:21], -6, mc0, mc1, up, shape)
    if shape == T:
        return head + cell(body, -12, mc0, mc1, lo) + cell(body, 0, mc0, mc1, lo)
    return head + cell(squeeze(body), -6, mc0, mc1, lo)


def grid_frames(path, mc0, mc1, spr, shape, walk_frames=WALK_FRAMES, talk=False):
    """4 facings x (stand, walk_frames, talk pair), or None when the costume
    draws nothing.  A blank facing takes the first facing that draws."""
    c = rc.load_costume(path)
    s = scale(c, path)
    per = []
    for fac in range(4):
        od, mir = rc.scumm_facing_render(c, fac)

        def mk(anim=None, step=0, fig=None):
            return frame(fig or figure(c, path, od, mir, anim, step),
                         s, mc0, mc1, spr, shape)
        # Stand: the pre-chores; a costume with blank init cels (MI1's CO_051)
        # shows its stand chore (12-15) instead.
        stand = mk() or mk(12)
        n = walk_len(c, od)
        walk = [mk(8, (k * n) // walk_frames if n > walk_frames else k % n) or stand
                for k in range(walk_frames)]
        row = [stand] + walk
        if talk:
            cand = []
            for k in range(8):
                f = mk(16, k)
                if f and f not in cand:
                    cand.append(f)
            row += cand[:2] if len(cand) >= 2 else [stand, (cand + [stand])[0]]
        per.append(row)
    sub = next((r for r in per if r[0] is not None), None)
    if sub is None:
        return None
    return [f for r in per for f in (r if r[0] is not None else sub)]


def pool_grid(path, mc0, mc1, spr, walk_frames=WALK_FRAMES):
    """The pool's stand / walk grid (render_costume.emit_npc_pool_blob's
    layout, 128 B a frame), at full size."""
    shape = shape_of(rc.load_costume(path), path)
    fr = grid_frames(path, mc0, mc1, spr, shape, walk_frames)
    return b''.join(fr) if fr else None


def t_blob(path, mc0, mc1, spr):
    """(blob, spr): the ego's T frames.  A frame directory (pool_blob.py FD
    header, dir_len 36) in 192 B slots, slot 0 = the header; CP format 3."""
    import pool_blob
    spr = rc.resolve_spr(spr, path, mc0, mc1)
    fr = grid_frames(path, mc0, mc1, spr, T, talk=True)
    assert fr and len(fr) == T_DIR, path
    phys, where, dirs = [], {}, []
    for f in fr:
        if f not in where:
            phys.append(f)
            where[f] = len(phys)
        dirs.append(where[f])
    hdr = bytearray(pool_blob.FD_MAGIC) + bytes([pool_blob.FD_VERSION, 2, len(phys), T_DIR])
    hdr += bytes(dirs)
    hdr += b'\0' * (T_SLOT - len(hdr))
    return bytes(hdr) + b''.join(phys), spr
