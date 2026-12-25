#!/usr/bin/env python3
"""Generate the whole-game object_defs.json for the object-model migration
(persistent per-object state across rooms).

Every SCUMM object that is EVER stateful (setState / setOwnerOf / pickupObject
target, per a descumm scan cross-checked against dobj.xml) gets a persistent
COMPACT SCUMM64 id in [20, MAX_OBJECTS).  Every other object that appears in the
game keeps a room-only SCUMM64 id >= MAX_OBJECTS:

  - non-stateful with SCUMM id >= MAX_OBJECTS  -> identity (already room-only).
  - non-stateful with SCUMM id <  MAX_OBJECTS  -> POOL id 40000+scumm (above
    all real ids <=999 and all descumm var-arg noise <=31093; u16-safe).

Ids are a pure function of the game data plus two per-game files
(docs/archive/plan_vanilla_and_recipes.md M3; this tool never reads its own previous
output): data/<game>/object_ids.json pins the ids that must stay put
(savegames, snapshots, byte patches name them), and every unpinned object
that needs one takes the next free compact slot in [20, MAX_OBJECTS), in
SCUMM-id order.  data/<game>/object_overrides.json holds the curated
name / flags / initial_room, each tied to the scan value it replaces.
game.json object_scan.compact "owner" limits compact ids to objects that need
more than one bit (owner written, containment parent, stateful_pin).

This is a full whole-game map (both carts, one id-space) -> the 3c per-cart
layer becomes redundant.  Reads ground truth from the unpacked SCUMM data
(dobj.xml + object dir names) so it is reproducible.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse, json, re, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(TOOLS))
from game_paths import GamePaths, default_game

from toolpath import DESCUMM  # noqa: E402
POOL_BASE = 40000   # non-stateful scumm<MAX_OBJECTS -> POOL_BASE+scumm

# SC_002's GIVE dispatch only fires verb 80 on a target that passes
# classOfIs(obj, person), and that class bit is synthesised by
# build_class_table.py from the "person" flag below.  So an object whose OC
# defines a verb-80 handler MUST carry the flag or it silently swallows every
# GIVE click.  Deriving it here (rather than hand-authoring the flag) keeps
# object_defs.json reproducible from the unpacked game data — the same signal
# tools/checks/audit_person_classes.py enforces at build time, read one layer earlier
# (the OC event table, not the converted scripts.json).
# Both verb ids are game facts: game.json "object_scan" {"talk_verb",
# "give_fallback_verb"} (null = the game has no such verb).


# An object needs a persistent state/owner slot iff a script ever READS or
# WRITES its state or owner: getState / setState / getObjectOwner / setOwnerOf /
# pickupObject.  Reads matter as much as writes (a getState(322) branch means
# the door's open/closed state must persist).  The id can be a literal, or
# VAR_ME inside the object's own OC (self-state — doors, mugs).  Objects
# setState'd only via a script arg (startScript(25,[322,..]) -> setState(Var))
# are still caught because their OC reads getState(literal)/getState(VAR_ME).
_STATE_LIT = re.compile(
    r"(?:setState\w*|getState|setOwnerOf|getObjectOwner|ownerOf|pickupObject)"
    r"\((\d+)[,)]")
_STATE_SELF = re.compile(
    r"(?:setState\w*|getState|setOwnerOf|getObjectOwner|ownerOf|pickupObject)"
    r"\(VAR_ME")

# --- object-id WALKS -------------------------------------------------------------
# SCUMM animates a stack of frame objects by walking their ids rather than
# naming them:
#
#     Local[0] = 151; drawObject(Local[0]); breakHere(); Local[0]++;
#     unless (Local[0] > 156) goto ...
#
# `++` only lands on the next frame if the id map is AFFINE over the walked
# run — every id shifted by the same constant. The compact space is not affine
# (it renumbers arbitrarily), so no id inside a walked run may be compacted:
# the run has to be all-identity (scumm >= max_objects) or all-pool
# (scumm < max_objects, +POOL_BASE). Both are affine; mixing them is not.
# main() enforces that below, and the converter remaps the seed/bound literals
# to match (scumm2mi64/ls.py, objid_cursor_vars).
_OFFSET = re.compile(r"^\[([0-9A-F]{4})\]")
_CURSOR = re.compile(r"(?:drawObject|setState\w*|getState)"
                     r"\((Local\[\d+\]|Var\[\d+\])")
_CUR_DEF = re.compile(r"(Local\[\d+\]|Var\[\d+\])\s*=")
_CUR_ASSIGN = re.compile(r"(Local\[\d+\]|Var\[\d+\])\s*=\s*(\d+);")
_CUR_BOUND = re.compile(r"\((Local\[\d+\]|Var\[\d+\])\s*(?:>=|<=|==|!=|>|<)"
                        r"\s*(\d+)\).*goto ([0-9A-F]{4})")
# A walk whose literals span more than this is not a frame family; ignore it
# rather than pin a huge id range.  40, not 32: the Scumm Bar's LS_204 tears
# the pirate tableau down with `Local[0] = 335 ... unless (Local[0] > 369)`,
# a span of 34.  At 32 that walk was discarded, scumm 368 ("pirate") was free
# to take a compact id, and the teardown loop then cleared EXT2[368] while the
# pirate's real state sat in the compact slot — one pirate left standing in
# the deserted bar.  40 adds that one walk game-wide and nothing else (48 and
# 64 add nothing further).  Keep in step with ls.py's OBJID_WALK_SPAN.
_WALK_MAX_SPAN = 40
# An OWNERSHIP walk is the one shape that must NOT be evicted from the compact
# space.  MI1's two banana piles are picked up two at a time by
#
#     Local[0] = 274; pickupObject(Local[0]); setState(Local[0],0);
#     Local[0]++; unless (Local[0] > 275) goto ...
#
# and an object has to have a COMPACT id to be carryable at all: obj_state[]
# stops at MAX_OBJECTS and inventory[] is a u8 array, so an identity-space id
# has nowhere to store an owner.  So the object must be compact to be carried
# and must not be compact to be walked.  scumm2mi64/util.py's
# find_ownership_walk_unrolls() resolves that by UNROLLING these loops in the
# converter — the `++` disappears, affinity stops applying, and each literal is
# remapped on its own — so here we simply do not record the walk.
#
# The two sides must stay in step.  They do so by construction: the ownership
# op is the loop top and the bound is the last line, so a descumm run either
# sees the whole loop (both sides fire) or aborts before the seed (neither
# does).  scumm2mi64 also asserts at build time that every id it unrolls got a
# compact id, which catches any drift from the other direction.
_CUR_OWN = re.compile(r"(?:pickupObject|setOwnerOf)\((Local\[\d+\]|Var\[\d+\])")


def _scan_id_walks(out, label, walks, own_walks):
    """Collect (label, lo, hi) object-id walk ranges from one descumm dump.

    Bounded by the cursor variable's LIVE RANGE, because SCUMM reuses Local[0]
    and Var[100] as scratch counters: room 11's LS_205 walks frames 133..137
    with Local[0] and then runs a plain `Local[0] = 15` countdown with the same
    local.  A literal counts only if the variable reaches a setState/drawObject
    use before being reassigned (seed), or if the backward branch it bounds
    encloses such a use (loop bound).  This MUST stay in step with
    scumm2mi64/ls.py's _move_is_objid_cursor / _cmp_is_objid_cursor_bound —
    the generator decides which ids may be compacted, the converter remaps the
    literals, and they have to agree on which literals those are.
    """
    lines = []                       # (offset, text)
    for raw in out.splitlines():
        m = _OFFSET.match(raw.strip())
        if m:
            lines.append((int(m.group(1), 16), raw))
    uses = []                        # (offset, var) — cursor operand sites
    defs = {}                        # var -> [offset, ...]
    owned = set()                    # vars this script takes ownership of
    for off, text in lines:
        for v in _CURSOR.findall(text):
            uses.append((off, v))
        for v in _CUR_DEF.findall(text):
            defs.setdefault(v, []).append(off)
        for v in _CUR_OWN.findall(text):
            owned.add(v)
    if not uses:
        return
    anchors = {}                     # var -> {seed literal, ...}
    every = {}                       # var -> {every literal seen with it, ...}
    for off, text in lines:
        for v, n in _CUR_ASSIGN.findall(text):
            every.setdefault(v, set()).add(int(n))
            nxt = min((o for o in defs.get(v, ()) if o > off), default=None)
            if any(u == v and o > off and (nxt is None or o < nxt)
                   for o, u in uses):
                anchors.setdefault(v, set()).add(int(n))     # seed
        for v, n, _tgt in _CUR_BOUND.findall(text):
            every.setdefault(v, set()).add(int(n))
    # A seed anchors the walk; any other literal within _WALK_MAX_SPAN of one
    # belongs to the same frame family.  Mirrors ls.py's _is_objid_cursor_literal
    # — the two MUST agree, or the generator frees an id the converter does not
    # remap (or the reverse).
    lits = {}
    for v, a in anchors.items():
        lits[v] = {n for n in every.get(v, ())
                   if any(abs(n - x) <= _WALK_MAX_SPAN for x in a)}
    for cur, s in lits.items():
        if len(s) < 2:
            continue
        if cur in owned:
            # Ownership walk — the converter unrolls it, so these ids stay
            # eligible for compact slots.  See _CUR_OWN.
            #
            # The loop is ALSO the only evidence that these objects are
            # pickupable and stateful: both banana piles are only ever touched
            # through the cursor, so the literal pickupObject(n)/setState(n,..)
            # scans below never see them.  (SC_001 does list them literally,
            # but descumm aborts at $074A of 3619 bytes and never reaches that
            # block.)  Report the
            # range so scan_scripts() can classify them from the loop itself,
            # which needs no descumm completeness at all.
            print(f"  id-walk: {label} {cur} takes ownership of its cursor "
                  f"({min(s)}..{max(s)}) — unrolled, not evicted")
            own_walks.append((f"{label} {cur}", min(s), max(s)))
            continue
        lo, hi = min(s), max(s)
        if lo < 1 or hi - lo > _WALK_MAX_SPAN:
            continue
        walks.append((f"{label} {cur}", lo, hi))


def scan_scripts_descumm_n(unpacked: Path, talk_verb, give_verb):
    """LEGACY backend (game.json object_scan.backend == "descumm-n"; MI1).

    Return (stateful, pickupable, talkable, give_fallback, walks) from a
    `descumm -n` scan of every script dmp (OC/LS/SC/EN/EX/CO).  `-n` is
    descumm's Indy3-256 mode, not the game's dialect, and it desyncs in many
    scripts, so this scan MISSES objects — see scan_scripts_reader() and
    docs/plans/plan_loom_ega_v3.md M2.11 for the measured MI1 delta.  Kept only so
    an MI1 regen reproduces the committed object_defs.json.  `give_fallback`
    is the set of objects with a give-fallback handler (they need the person
    class, see the object_scan note above); `walks` are the object-id walk
    ranges — see _scan_id_walks."""
    stateful = set(); pickup = set(); setowner = set(); talkable = set()
    give_fallback = set()
    walks = []; own_walks = []
    files = []
    for f in sorted(unpacked.rglob("*.dmp")):
        n = f.name
        if (n == "OC.dmp" or n in ("EN.dmp", "EX.dmp")
                or ((n.startswith(("LS_", "SC_", "CO_"))) and n.endswith(".dmp"))):
            files.append(f)
    for dmp in files:
        try:
            r = subprocess.run([DESCUMM, "-n", str(dmp)],
                               capture_output=True, text=True, timeout=5)
            out = r.stdout + r.stderr
        except Exception:
            continue
        _scan_id_walks(out, str(dmp).split("/LE/")[-1], walks, own_walks)
        is_oc = dmp.name == "OC.dmp"
        oc_id = None
        if is_oc:
            m = re.search(r"/objects/(\d+)_", str(dmp))
            oc_id = int(m.group(1)) if m else None
        in_events = False
        for line in out.splitlines():
            for m in _STATE_LIT.finditer(line):
                stateful.add(int(m.group(1)))
            if is_oc and oc_id is not None and _STATE_SELF.search(line):
                stateful.add(oc_id)
            # flag-detection signals (for object_defs flags)
            for m in re.finditer(r"setOwnerOf\((\d+),", line):
                setowner.add(int(m.group(1)))
            for m in re.finditer(r"pickupObject\((\d+)\)", line):
                pickup.add(int(m.group(1)))
            if is_oc and "pickupObject(VAR_ME)" in line and oc_id is not None:
                pickup.add(oc_id)
            if is_oc:
                s = line.strip()
                if s == "Events:":
                    in_events = True
                elif in_events:
                    if s.startswith("[") or s == "END":
                        in_events = False
                    elif oc_id is None:
                        pass
                    elif talk_verb is not None and (
                            s.startswith(f"{talk_verb:X} - ")
                            or s.startswith(f"{talk_verb:02X} - ")):
                        talkable.add(oc_id)
                    elif give_verb is not None and s.startswith(
                            f"{give_verb:02X} - "):
                        give_fallback.add(oc_id)
    # An ownership walk picks up and setStates every id in its range through
    # the cursor, so the range itself classifies them — see _scan_id_walks.
    for label, lo, hi in own_walks:
        rng = set(range(lo, hi + 1))
        new = rng - (pickup | setowner)
        pickup |= rng
        stateful |= rng
        if new:
            print(f"  ownership walk {label}: {sorted(new)} are pickupable "
                  f"and stateful by the loop itself")
    pickupable = pickup | setowner    # owner-tracked == inventory-able
    return stateful, pickupable, talkable, give_fallback, walks


# --- reader backend ----------------------------------------------------------
# The same facts as scan_scripts_descumm_n(), read from the in-repo reader in
# the game's own dialect (tools/lib/scumm_reader.py; 0 desyncs vs descumm on MI1
# and Loom, tools/checks/check_reader_parity.py).  Operates on decoded instructions,
# so the id-walk rules below are the structured twins of the regexes above
# and MUST stay in step with ls.py's objid-cursor rules the same way.
_R_STATE_OPS = {"set_state", "if_state", "if_not_state", "set_owner",
                "get_object_owner", "pickup_object2", "pickup_object"}
_R_PICKUP_OPS = {"pickup_object2", "pickup_object"}
_R_CURSOR_OPS = {"draw_object", "set_state", "if_state", "if_not_state"}
_R_OWN_OPS = {"pickup_object2", "pickup_object", "set_owner"}
# Read-modify-write ops: descumm prints them as `+=`/`++`, which _CUR_DEF
# does not count as a (re)definition of the cursor.
_R_UPDATE_OPS = {"add", "subtract", "multiply", "divide", "and", "or",
                 "increment", "decrement"}
_VAR_ME = 7


def _r_var(v):
    if isinstance(v, dict) and v.get("type") in ("local", "global"):
        return (v["type"], v["id"])
    return None


def _r_lit(v):
    if isinstance(v, dict) and v.get("type") == "literal":
        return v["value"]
    return None


def _r_scan_id_walks(insts, label, walks, own_walks):
    """Structured twin of _scan_id_walks (same seed/bound/live-range rules)."""
    uses, defs, owned = [], {}, set()
    for i in insts:
        t, off = i.get("type"), i["offset"]
        if t in _R_CURSOR_OPS and _r_var(i.get("obj")):
            uses.append((off, _r_var(i["obj"])))
        r = _r_var(i.get("result"))
        if r and t not in _R_UPDATE_OPS:
            defs.setdefault(r, []).append(off)
        if t in _R_OWN_OPS and _r_var(i.get("obj")):
            owned.add(_r_var(i["obj"]))
    if not uses:
        return
    anchors, every = {}, {}
    for i in insts:
        t, off = i.get("type"), i["offset"]
        if (t == "move" and _r_var(i.get("result"))
                and _r_lit(i.get("value")) is not None):
            v, n = _r_var(i["result"]), _r_lit(i["value"])
            every.setdefault(v, set()).add(n)
            nxt = min((o for o in defs.get(v, ()) if o > off), default=None)
            if any(u == v and o > off and (nxt is None or o < nxt)
                   for o, u in uses):
                anchors.setdefault(v, set()).add(n)          # seed
        if (t and t.startswith("cond_") and _r_var(i.get("var"))
                and _r_lit(i.get("value")) is not None):
            every.setdefault(_r_var(i["var"]), set()).add(_r_lit(i["value"]))
    for v, a in anchors.items():
        s = {n for n in every.get(v, ())
             if any(abs(n - x) <= _WALK_MAX_SPAN for x in a)}
        if len(s) < 2:
            continue
        name = f"{'Local' if v[0] == 'local' else 'Var'}[{v[1]}]"
        if v in owned:
            print(f"  id-walk: {label} {name} takes ownership of its cursor "
                  f"({min(s)}..{max(s)}) — unrolled, not evicted")
            own_walks.append((f"{label} {name}", min(s), max(s)))
            continue
        lo, hi = min(s), max(s)
        if lo < 1 or hi - lo > _WALK_MAX_SPAN:
            continue
        walks.append((f"{label} {name}", lo, hi))


def draw_persistent_objects(unpacked: Path):
    """Objects whose drawObject must PERSIST across room visits (plan
    plan_loom_ega_v3.md M4.4) — reader backend only.

    ScummVM o5_drawObject: putState(obj, 1) after zeroing every object of the
    room with the same x/y/width/height (its "family"); the state table is
    global and room entry draws every local object whose state is non-zero.
    SCUMM64 keeps per-object state in two tiers: compact ids (obj_state,
    persisted and saved) and the EXT2 side table, which game_change_room
    CLEARS on every room change.  EXT2 is therefore faithful only when the
    room's entry resets the family itself.  An image-bearing object drawn by
    any script is covered when the room's EN — or a local script EN starts —
    draws a member of its family, setStates it, or walks it in a setState
    id-walk; anything else (drawn by a global, an LS, an OC) would vanish on
    re-entry, so it needs a compact id.  Members of an id-walk cannot take
    one (the affine rule in main()) and are reported there.
    """
    import xml.etree.ElementTree as ET
    from scumm_reader import iter_all_scripts
    room_of, rect, has_img = {}, {}, {}
    for hd in unpacked.glob("DISK*/LE/LF_*/RO/objects/*/OBHD.xml"):
        x = ET.parse(hd).getroot()
        code = x.find("code")
        if code is None:
            continue
        oid = int(x.find("id").text)
        room_of[oid] = int(re.search(r"LF_(\d+)", str(hd)).group(1))
        rect[oid] = tuple(int(code.find(k).text)
                          for k in ("x", "y", "width", "height"))
        oi = hd.parent / "OI.dmp"
        has_img[oid] = oi.exists() and oi.stat().st_size > 8   # 8 = bare header
    family = {}
    for oid, r in room_of.items():
        family.setdefault((r, rect[oid]), set()).add(oid)

    scripts = {(k, key): insts for k, key, insts in iter_all_scripts(unpacked)}
    entry = {}                         # room -> EN + local scripts EN starts
    for (k, key), insts in scripts.items():
        if k == "ROOM" and key[1] == "EN":
            started = {_r_lit(i.get("script")) for i in insts
                       if i.get("type") == "start_script"}
            entry[key[0]] = [insts] + [
                v for (k2, key2), v in scripts.items()
                if k2 == "ROOM" and key2[0] == key[0]
                and key2[1].startswith("LS_") and int(key2[1][3:]) in started]
    covered = {}
    for r, groups in entry.items():
        cov = covered.setdefault(r, set())
        for insts in groups:
            walks = []
            _r_scan_id_walks(insts, "", walks, [])
            for _l, lo, hi in walks:
                cov |= set(range(lo, hi + 1))
            for i in insts:
                n = _r_lit(i.get("obj"))
                if n is None or n not in room_of:
                    continue
                if i.get("type") == "draw_object":
                    cov |= family[(room_of[n], rect[n])]
                elif i.get("type") == "set_state":
                    cov.add(n)
    out = set()
    for (k, key), insts in scripts.items():
        for i in insts:
            if i.get("type") != "draw_object":
                continue
            n = _r_lit(i.get("obj"))
            if n is None or n not in room_of or not has_img[n]:
                continue
            if n not in covered.get(room_of[n], ()):
                out.add(n)
    return out


def scan_scripts_reader(unpacked: Path, talk_verb, give_verb):
    """Same contract as scan_scripts_descumm_n(), from the dialect reader."""
    from scumm_reader import iter_all_scripts, oc_verb_table
    stateful = set(); pickup = set(); setowner = set(); talkable = set()
    give_fallback = set()
    walks = []; own_walks = []
    for kind, key, insts in iter_all_scripts(unpacked):
        label = f"{kind}{key}"
        oc_id = key[1] if kind == "OC" else None
        _r_scan_id_walks(insts, label, walks, own_walks)
        for i in insts:
            t = i.get("type")
            if t not in _R_STATE_OPS:
                continue
            o = i.get("obj")
            n = _r_lit(o)
            if n is None and oc_id is not None and _r_var(o) == ("global", _VAR_ME):
                n = oc_id
            if n is None:
                continue
            stateful.add(n)
            if t == "set_owner":
                setowner.add(n)
            elif t in _R_PICKUP_OPS:
                pickup.add(n)
    for oc in sorted(unpacked.glob("DISK*/LE/LF_*/RO/objects/*/OC.dmp")):
        try:
            sid = int(oc.parent.name.split("_")[0])
        except ValueError:
            continue
        verbs = [v for v, _off in oc_verb_table(oc.read_bytes())]
        if talk_verb is not None and talk_verb in verbs:
            talkable.add(sid)
        if give_verb is not None and give_verb in verbs:
            give_fallback.add(sid)
    for label, lo, hi in own_walks:
        rng = set(range(lo, hi + 1))
        new = rng - (pickup | setowner)
        pickup |= rng
        stateful |= rng
        if new:
            print(f"  ownership walk {label}: {sorted(new)} are pickupable "
                  f"and stateful by the loop itself")
    persist = draw_persistent_objects(unpacked)
    if persist - stateful:
        print(f"  drawObject persistence (M4.4): {len(persist - stateful)} "
              f"objects drawn outside their room's entry need a compact id: "
              f"{sorted(persist - stateful)}")
    stateful |= persist
    return stateful, pickup | setowner, talkable, give_fallback, walks


def scan_scripts(unpacked: Path, manifest: dict):
    """Dispatch on game.json "object_scan" (required: a missing section is a
    hard error, not a silent default — see game_config.py)."""
    cfg = manifest.get("object_scan")
    if cfg is None:
        sys.exit("gen_object_defs_wholegame: game.json has no \"object_scan\" "
                 "section ({backend, talk_verb, give_fallback_verb}).")
    backend = cfg["backend"]
    args = (cfg["talk_verb"], cfg["give_fallback_verb"])
    if backend == "reader":
        return scan_scripts_reader(unpacked, *args)
    if backend == "descumm-n":
        return scan_scripts_descumm_n(unpacked, *args)
    sys.exit(f"gen_object_defs_wholegame: unknown object_scan backend {backend!r}")


def cross_room_refs(unpacked: Path, home_room: dict):
    """SCUMM object ids that some script OUTSIDE the object's home room names
    by literal: a global script, or another room's EN/EX/LS/OC.  Such an
    object's state must survive a cart switch (the referencing script runs on
    other carts too), so the stable/local split keeps it STABLE.  Dialect
    reader; every object operand field the reader emits is named obj /
    obj_a / obj_b."""
    from scumm_reader import iter_all_scripts
    refs = {}

    def walk(o, room):
        if isinstance(o, dict):
            for k, v in o.items():
                if (k in ("obj", "obj_a", "obj_b") and isinstance(v, dict)
                        and v.get("type") == "literal"
                        and isinstance(v.get("value"), int)):
                    refs.setdefault(v["value"], set()).add(room)
                walk(v, room)
        elif isinstance(o, list):
            for v in o:
                walk(v, room)

    for kind, key, insts in iter_all_scripts(unpacked):
        room = None if kind == "SC" else key[0]
        walk(insts, room)
    return {sid for sid, rooms in refs.items()
            if any(r != home_room.get(sid) for r in rooms)}


def object_reach(unpacked: Path, stateful, pickupable, home_room, plan):
    """{scumm id: set of carts it can be reached on}, from limits.object_cart_plan.

    Home room's carts, plus the carts of any room naming it by literal, plus the
    carts that can run a global script naming it (found through literal starts;
    a script nothing starts by literal runs from the engine or a variable, so it
    counts as every cart).  A pickupable from a two-way cart can be carried to
    every two-way cart.  SC_1 past its setup is boot warps, not game code."""
    from scumm_reader import iter_all_scripts
    carts = plan["carts"]
    one_way = set(plan.get("one_way", ()))
    every = set(carts)
    two_way = every - one_way
    # One-way carts the inventory travels into (MI2: the Finale; SC_050 keeps
    # it, plan_mi2_hub_carts.md 10.2 item 4).  An item a script can give the
    # ego on a two-way cart (pickupObject, or setOwnerOf(obj, ego): a REAL
    # item, not scenery freed with owner 0/15) keeps its id there too, or the
    # Finale hands that id to one of its own objects and the carried item
    # shows as that object, or as nothing.  not_carried: items the story
    # provably takes before the crossing (each with its evidence in game.json).
    carried_into = set(plan.get("carried_into", ()))
    not_carried = set(plan.get("not_carried", ()))
    skip = set(plan.get("unreachable_scripts", ()))
    cameo = set(plan.get("cameo_rooms", ()))
    room_carts = {}
    for c, rooms in carts.items():
        for r in rooms:
            if r not in cameo or c in one_way:
                room_carts.setdefault(r, set()).add(c)
    refs, starts = {}, {}

    def walk(o, who, objects=True):
        if isinstance(o, dict):
            if o.get("type") in ("start_script", "chain_script"):
                v = o.get("script") or {}
                if v.get("type") == "literal":
                    starts.setdefault(v.get("value"), set()).add(who)
            for k, v in o.items():
                if (objects and k in ("obj", "obj_a", "obj_b") and isinstance(v, dict)
                        and v.get("type") == "literal"
                        and isinstance(v.get("value"), int)):
                    refs.setdefault(v["value"], set()).add(who)
                walk(v, who, objects)
        elif isinstance(o, list):
            for v in o:
                walk(v, who, objects)

    for kind, key, insts in iter_all_scripts(unpacked):
        if kind == "SC":
            n = key[0] if isinstance(key, tuple) else key
            if n == 1:
                # The prefix up to SC_1's branch to the intro runs on every cart.
                walk([i for i in insts if i.get("offset", 0) < 2522], ("all", 0))
                walk([i for i in insts if i.get("offset", 0) >= 2522], ("boot", 0), False)
                continue
            walk(insts, ("gs", n))
        else:
            walk(insts, ("room", key[0]))

    memo = {}

    def script_carts(n, seen=()):
        if n in memo:
            return memo[n]
        if n in skip or n in seen:
            return set()
        who = starts.get(n)
        out = set()
        if not who:
            out = set(every)
        else:
            for k in who:
                out |= who_carts(k, seen + (n,))
        if not seen:
            memo[n] = out
        return out

    def who_carts(k, seen=()):
        if k[0] == "all":
            return set(every)
        if k[0] == "boot":
            return {plan["boot_cart"]}
        if k[0] == "room":
            return set(room_carts.get(k[1], ()))
        return script_carts(k[1], seen)

    items = set()
    if carried_into:
        for kind, key, insts in iter_all_scripts(unpacked):
            for i in insts:
                t = i.get("type")
                o = i.get("obj") or {}
                n = o.get("value") if o.get("type") == "literal" else (
                    key[1] if kind == "OC" and o.get("type") == "global"
                    and o.get("id") == _VAR_ME else None)
                if n is None:
                    continue
                if t in _R_PICKUP_OPS:
                    items.add(n)
                elif t == "set_owner":
                    ow = i.get("owner") or {}
                    if ((ow.get("type") == "literal" and ow.get("value") == 1)
                            or (ow.get("type") == "global" and ow.get("id") == 1)):
                        items.add(n)
        items -= not_carried
    reach = {}
    for s in stateful:
        cs = set(room_carts.get(home_room.get(s, 0), ()))
        for k in refs.get(s, ()):
            cs |= who_carts(k)
        if s in pickupable and cs & two_way:
            cs |= two_way
        if s in items and cs & two_way:
            cs |= carried_into
        reach[s] = cs or set(every)
    return reach


CL24_BITS = 152     # tools/build/build_crt.py CL24_MAX


def class24_targets(unpacked: Path):
    """SCUMM ids some script changes untouchable on, by literal."""
    from scumm_reader import iter_all_scripts
    out = set()
    me = [None]     # the OC's own object while walking its handler (VAR_ME)
    # object_scan.cl24_var_me (Zak): count VAR_ME targets.  Off by default:
    # MI2 has one such object too, and adding it shifts its saved class-24
    # bit indices (a save break) -- a separate, deliberately approved change.
    from game_paths import GamePaths as _GP
    var_me = bool(_GP().manifest().get("object_scan", {}).get("cl24_var_me"))

    def walk(o):
        if isinstance(o, dict):
            obj = o.get("obj")
            target = None
            if isinstance(obj, dict) and obj.get("type") == "literal":
                target = obj["value"]
            elif (var_me and isinstance(obj, dict) and obj.get("type") == "global"
                    and obj.get("id") == 7 and me[0] is not None):
                # VAR_ME inside an object's own verb handler is that object:
                # the converter resolves it so (Zak room 35's large key 544,
                # setClass(VAR_ME, [152])).
                target = me[0]
            if o.get("type") == "set_class" and target is not None:
                obj = {"value": target}
                for x in o.get("classes", []):
                    v = x.get("value") if isinstance(x, dict) else x
                    # 0 = "clear every class" (ScummVM putClass(obj, 0):
                    # _classData = 0), untouchable included; the converter
                    # lowers it to the class-24 clear too (Zak room 27 LS_205,
                    # setClass(455, [0]) / ([1])).
                    if isinstance(v, int) and (v & 0x7F) in (0, 24, 32):
                        out.add(obj["value"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    for kind, key, insts in iter_all_scripts(unpacked):
        me[0] = key[1] if kind == "OC" else None
        walk(insts)
    return out


def _plan_runs(runs, reach, existing, compact_base, max_obj, cap=None,
               cheap=lambda o: False, reserved=()):
    """Rewrite the earlier-id hints so each id run sits in one consecutive block.

    The carts are nearly full (Phatt uses every id), so a run cannot just take
    fresh ids: the block's current holders move into the ids the run gives up,
    or into any id free on all their carts.  Of all blocks, the one that moves
    the fewest objects wins, so everything else keeps its id.  SCUMM ids in
    range keep themselves (compact_identity) and never move.  cap: the top of
    the compact space when wider than the identity split max_obj.  cheap(o):
    o may move at no cost (an object only the one-way cart has: no save from
    another cart holds its id); any other move costs 1000, so a block that
    renumbers a two-way object only wins when nothing else fits."""
    cap = cap or max_obj
    reserved = set(reserved)
    hint = {s: i for s, i in existing.items()
            if s in reach and i is not None and compact_base <= i < cap}
    for s in reach:
        if compact_base <= s < max_obj:
            hint[s] = s
    for lo, hi in runs:
        members = list(range(lo, hi + 1))
        missing = [m for m in members if m not in reach]
        if missing:
            sys.exit(f"id run {lo}..{hi}: {missing} not stateful "
                     "(add them to stateful_pins.objects)")
        if all(compact_base <= m < max_obj for m in members):
            continue                      # identity: already consecutive
        cs = set().union(*(reach[m] for m in members))
        n = len(members)
        mem = set(members)

        at = {}
        for o, j in hint.items():
            at.setdefault(j, []).append(o)

        def holders(i, carts, skip):
            return [o for o in at.get(i, ()) if o not in skip and reach[o] & carts]
        best = None
        for base in range(compact_base, cap - n + 1):
            block = range(base, base + n)
            occ = [o for i in block for o in holders(i, cs, mem)]
            if any(compact_base <= o < max_obj for o in occ):
                continue                  # a self-numbered object is in the way
            if any(i in reserved for i in block):
                continue
            cost = sum(0 if cheap(o) else 1000 for o in occ) + len(occ) + sum(
                1000 for k, m in enumerate(members)
                if m in hint and hint[m] != base + k and not cheap(m))
            if best is not None and cost >= best[3]:
                continue
            vacated = [hint[m] for m in members if m in hint and hint[m] not in block]
            moved, taken = {}, set(block)
            for o in occ:                 # each holder needs a new id
                for i in vacated + list(range(compact_base, cap)):
                    if i in taken or i in reserved:
                        continue
                    if not holders(i, reach[o], mem | {o} | set(moved)) and \
                            not any(moved[p] == i and reach[p] & reach[o] for p in moved):
                        moved[o] = i
                        taken.add(i)
                        break
                else:
                    break
            if len(moved) == len(occ):
                best = (base, occ, moved, cost)
                if not occ:
                    break
        if best is None:
            sys.exit(f"id run {lo}..{hi}: no consecutive block on {sorted(cs)}")
        base, occ, moved, _cost = best
        for k, m in enumerate(members):
            hint[m] = base + k
        hint.update(moved)
        print(f"  id run {lo}..{hi}: ids {base}..{base + n - 1}"
              + (f", moved {', '.join(f'{o}->{i}' for o, i in moved.items())}" if moved else ""))
    return hint


def assign_shared_ids(reach, existing, compact_base, max_obj, runs=(),
                      cap=None, reserved=(), cheap=lambda o: False):
    """{scumm id: compact id}, reusing an id only between objects that never share
    a cart.  A SCUMM id in range keeps itself (limits.compact_identity); other
    objects keep an earlier id where still free, widest reach first, so the Part
    One ids stay put when more carts are planned.

    `runs` (patches.json stateful_pins.id_runs) are placed first, each as ONE
    consecutive block: a script steps through them (`++`), orders them (`<`) or
    indexes by them (`obj - first`), which an id per object cannot survive.  A
    run keeps its earlier ids when those are already consecutive and free."""
    ids, owners = {}, {}
    # cap: the top of the compact id space when it is wider than the identity
    # split max_obj (limits.object_id_split); reserved: ids in [max_obj, cap)
    # that objects keep as their own (identity) number.
    cap = cap or max_obj
    reserved = set(reserved)

    def free(i, cs):
        return i not in reserved and not (owners.get(i, set()) & cs)

    def take(s, i):
        ids[s] = i
        owners.setdefault(i, set()).update(reach[s])

    for s in sorted(x for x in reach if compact_base <= x < max_obj):
        take(s, s)
    if runs:
        existing = _plan_runs(runs, reach, existing, compact_base, max_obj,
                              cap=cap, cheap=cheap, reserved=reserved)
        for lo, hi in runs:
            for m in range(lo, hi + 1):
                if m not in ids:
                    take(m, existing[m])
    rest = sorted((s for s in reach if s not in ids),
                  key=lambda s: (-len(reach[s]), s))
    for s in rest:
        old = existing.get(s)
        if old is not None and compact_base <= old < max_obj and free(old, reach[s]):
            take(s, old)
    for s in rest:
        if s in ids:
            continue
        for i in range(compact_base, cap):
            if free(i, reach[s]):
                take(s, i)
                break
        else:
            sys.exit(f"object {s}: no compact id free on {sorted(reach[s])}")
    return ids


def gate_parents(unpacked: Path):
    """SCUMM object ids used as a CONTAINMENT PARENT by some other object.

    An object's OBHD carries `parent` (a 1-based local index into its room's
    OC order list) and `parent_state`; ScummVM's findObject and drawRoomObject
    only touch/draw the child while the parent's state matches (that is how
    the cupboard hides the cereal, with no script involved).  SCUMM64 evaluates
    that gate at runtime against obj_state, so a parent needs a state slot —
    but a pure visibility parent is never a setState/getState/owner target, so
    the scan above would leave it room-only with nowhere to keep its state.
    Return those ids so main() can make them stateful.
    """
    parents = set()
    for order_path in sorted(unpacked.rglob("objects/order.xml")):
        m = re.search(r'block-type="OC">(.*?)</order-list>',
                      order_path.read_text(), re.S)
        if not m:
            continue
        order = [int(x) for x in
                 re.findall(r"<order-entry>(\d+)</order-entry>", m.group(1))]
        for obhd in sorted(order_path.parent.glob("*/OBHD.xml")):
            txt = obhd.read_text()
            pm = re.search(r"<parent>(.*?)</parent>", txt)
            if not pm:
                continue
            t = pm.group(1).strip()
            idx = int(t, 16) if t.lower().startswith("0x") else int(t)
            if idx and 1 <= idx <= len(order):
                parents.add(order[idx - 1])
    return parents


def object_meta(unpacked: Path):
    """SCUMM id -> (name, room) from the unpacked object dirs
    (.../LF_NNN/objects/SSSS_name/).

    The name is the object's OWN name, read from its OC block (u8 name offset
    at byte 18 of the v4 block, NUL-terminated) -- not the dir suffix, which
    ScummPacker filters to file-safe characters ("pot o' stew" -> "pot o
    stew", and the '@' padding a script later renames into is lost).  Dirs are
    walked in sorted order so an object present in several rooms resolves the
    same way on every machine (plan_vanilla_and_recipes.md M3)."""
    name = {}; room = {}
    for objdir in sorted(unpacked.rglob("objects")):
        lf = None
        for part in objdir.parts:
            m = re.match(r"LF_(\d+)$", part)
            if m:
                lf = int(m.group(1))
        for sub in sorted(objdir.iterdir()):
            if not sub.is_dir():
                continue
            m = re.match(r"(\d+)_(.*)$", sub.name)
            if not m:
                continue
            sid = int(m.group(1))
            nm = m.group(2)
            oc = sub / "OC.dmp"
            if oc.exists():
                b = oc.read_bytes()
                if len(b) > 19 and 19 <= b[18] < len(b):
                    end = b.find(b"\0", b[18])
                    nm = b[b[18]:end if end >= 0 else len(b)].decode("latin-1")
            name.setdefault(sid, nm)
            if lf is not None:
                room.setdefault(sid, lf)
    return name, room


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", default=default_game())
    ap.add_argument("-o", "--out", default=None)
    ap.add_argument("--summary-json", default=None)
    ap.add_argument("--unpacked", default=None,
                    help="scan this unpacked/ tree instead of data/<game>/unpacked (e.g. another "
                         "release or language: overrides written for a different scan are reported STALE)")
    args = ap.parse_args()

    # Pin the active game for everything downstream (the reader factory
    # and script_scan resolve the game from $SCUMM64_GAME).
    import os
    os.environ["SCUMM64_GAME"] = os.environ["MI64_GAME"] = args.game
    gp = GamePaths(args.game)
    # max_objects: the engine's obj_state slots, the top of the compact ids.
    # object_id_split: below it a non-compact SCUMM id is pooled, at or above
    # it it keeps its own number (default max_objects).  MI2 grew max_objects
    # 229 -> 236 for the Finale's carried items and kept the split at 229, so
    # no object changed number.
    cap_obj = int(gp.manifest()["limits"]["max_objects"])
    max_obj = int(gp.manifest()["limits"].get("object_id_split", cap_obj))
    global POOL_BASE
    POOL_BASE = int(gp.manifest()["limits"].get("pool_base", POOL_BASE))
    # First compact id.  Everything below it is reserved for ACTOR ids —
    # SCUMM shares one id space between objects and actors.  Single source:
    # game.json "limits", which also feeds game_limits.{h,inc}.
    compact_base = int(gp.manifest()["limits"].get("compact_id_base", 20))
    root = gp.root
    unpacked = Path(args.unpacked) if args.unpacked else root / "data" / args.game / "unpacked"
    canonical_defs = root / "data" / args.game / "object_defs.json"
    defs_path = Path(args.out) if args.out else canonical_defs

    # --- ground truth ---
    real = set(int(m) for m in re.findall(r"<id>(\d+)</id>",
               (unpacked / "dobj.xml").read_text()))
    stateful_raw, pickupable, talkable, give_fallback, walks = scan_scripts(unpacked, gp.manifest())
    # game.json limits.object_id_walks: runs a script walks by ARITHMETIC the
    # scan cannot see (`obj = base + getRandomNr(n)`, MI2 room 72's bone maze:
    # doorways 735+r, panels 741+r, and a panel loop from 741 up).  Declared
    # here, they get the walked-run rule below (no compact id; affine).
    for w in gp.manifest()["limits"].get("object_id_walks") or ():
        walks.append((f"declared {w['why']}", w["lo"], w["hi"]))
    # FL objects (tools/unpack/extract_fl_objects.py): images a room borrows from a
    # library room.  Their scripts free them with setOwnerOf(obj, 0) then
    # setOwnerOf(obj, 15) (ScummVM: owner 0 nukes the floating object), so the
    # scan calls them pickupable and they keep one id on every two-way cart.
    # They are no inventory, but dropping the flag moves MI2's save hash
    # ($D4 -> $0E, 2026-11-19): left as is until a save break is acceptable
    # (frees 19 ids on Phatt, 27 on Booty).
    import extract_fl_objects
    fl_objects = extract_fl_objects.load(args.game)
    stateful = stateful_raw & real            # filter descumm noise (e.g. id 0)
    # patches.json stateful_pins.carried: items a script hands the ego only
    # through a variable (Zak's pawn shop: pickupObject(Var[55]), the tool
    # kit's pickupObject(Local[1]) over 35..38), which the literal scan cannot
    # see.  They are inventory exactly like a literal pickup: an owner slot,
    # and one id on every two-way cart so the item survives a cart seam.
    _carried = set(json.loads(gp.patches.read_text())
                   .get("stateful_pins", {}).get("carried", [])) & real
    if _carried - pickupable:
        print(f"  carried pins (patches.json): {sorted(_carried - pickupable)}")
    pickupable = pickupable | _carried
    stateful |= _carried
    # A containment parent needs somewhere to keep the state its children are
    # gated on, even when no script ever touches it (see gate_parents).
    parents = gate_parents(unpacked) & real
    if parents - stateful:
        print(f"  gate parents made stateful: {sorted(parents - stateful)}")
    stateful |= parents
    # Data-side pins (patches.json "stateful_pins"): objects that need a
    # compact id for a reason the script scan cannot see -- a cross-room
    # class-24 change only persists in a compact obj_state slot.
    pins_cfg = json.loads(gp.patches.read_text()).get("stateful_pins", {})
    pins = set(pins_cfg.get("objects", [])) & real
    if pins - stateful:
        print(f"  stateful pins (patches.json): {sorted(pins - stateful)}")
    stateful |= pins
    # game.json object_scan.compact (plan_vanilla_and_recipes.md M3):
    #   "stateful" (default) -- every object a script sets/tests/owns gets a
    #     compact id;
    #   "owner" -- only objects that need more than one bit: an OWNER is
    #     written (pickupObject / setOwnerOf), a containment parent, or a
    #     stateful_pins entry.  An object that only ever toggles 0/1 keeps its
    #     state in the whole-game object-state bitset (game/objbits.s,
    #     docs/object_state_bits.md) like any EXT2 object.  MI1's literal
    #     states are all 0/1 (audited: 0 multi-state, 0
    #     variable-state objects among 328), so the reader scan's full
    #     stateful set fits without per-cart ids.
    compact_rule = gp.manifest()["object_scan"].get("compact", "stateful")
    if compact_rule == "owner":
        bit_only = stateful - (pickupable | parents | pins)
        print(f"  compact rule 'owner': {len(stateful) - len(bit_only)} objects need a "
              f"compact id, {len(bit_only)} keep 0/1 state in the object-state bitset")
        stateful -= bit_only
    elif compact_rule != "stateful":
        sys.exit(f"game.json object_scan.compact: unknown rule {compact_rule!r}")
    meta_name, meta_room = object_meta(unpacked)
    # An FL object belongs to the room that draws it, not to its library room.
    for sid, e in fl_objects.items():
        if len(e['hosts']) == 1:
            meta_room[sid] = next(iter(e['hosts']))
    all_appearing = set(meta_name) | stateful  # objects that exist in the game

    # --- object-id walks must map AFFINELY (see _scan_id_walks) -------------
    # Nothing inside a walked run may take a compact id, or the script's `++`
    # steps out of the frame family.  A run whose ids are all >= max_obj is
    # made all-identity; all < max_obj, all-pool.  Both are affine.  A run that
    # STRADDLES max_obj can be neither, and is a hard error rather than a
    # silently dead animation.
    walk_freed = {}
    # A walked run whose members are ALL pinned (object_ids.json) to
    # consecutive ids in the same order is affine as it stands -- a `++` over
    # it stays inside the family -- so it keeps its compact ids.  MI1's mugs
    # 373..377 (room 28 EN walks them) are pinned to 24..28 and carried; the
    # descumm-n scan never saw that walk, the reader does (M3).
    _pin_doc = gp.base / "object_ids.json"
    _pins_c = {int(k): int(v) for k, v in
               (json.loads(_pin_doc.read_text()).get("compact") or {}).items()} \
        if _pin_doc.exists() else {}
    for label, lo, hi in walks:
        ids = [i for i in range(lo, hi + 1) if i in all_appearing]
        if len(ids) < 2:
            continue
        if all(i in _pins_c for i in ids) and \
                [_pins_c[i] for i in ids] == list(range(_pins_c[ids[0]], _pins_c[ids[0]] + len(ids))) \
                and ids == list(range(ids[0], ids[0] + len(ids))):
            print(f"  id-walk: {label} over {ids[0]}..{ids[-1]} is pinned to consecutive "
                  f"ids {_pins_c[ids[0]]}..{_pins_c[ids[-1]]} -- affine, kept compact")
            continue
        if not (all(i >= max_obj for i in ids) or all(i < max_obj for i in ids)):
            sys.exit(f"object-id walk {label} spans [{lo},{hi}] = {ids}, which "
                     f"straddles max_objects ({max_obj}): part of it would be "
                     f"identity and part pooled, so the walk cannot be affine. "
                     f"Pin the run to consecutive ids in object_ids.json.")
        for i in ids:
            if i in stateful:
                stateful.discard(i)
                walk_freed.setdefault(i, label)
    if walk_freed:
        for sid, label in sorted(walk_freed.items()):
            print(f"  id-walk: scumm {sid} left the compact space "
                  f"({label} walks it)")

    # --- stable / cart-local split (game.json limits.object_ids "per_cart";
    # docs/plans/plan_indy3_ega_v3.md M4.4).  A whole-game compact space that does
    # not fit MAX_OBJECTS is split: STABLE objects keep one id everywhere —
    # pickupable (an owner must survive the cart seam), referenced by a script
    # outside their home room (global scripts run on every cart), pinned, or
    # in a room that is on more than one cart — and the rest are CART-LOCAL:
    # each cart reuses [stable_end, max_obj) for its own rooms' objects
    # (object_defs.json "id_by_cart"; the whole-game id is a pool id, so on
    # any other cart the object is an ordinary stateless room object).  The
    # engine's state-only load clears the local range at the seam.  A
    # stateful object whose room is on NO cart yet gets no compact id (pool)
    # until its room joins a cart. ---
    per_cart = gp.manifest()["limits"].get("object_ids", "whole_game") == "per_cart"
    cart_plan = gp.manifest()["limits"].get("object_cart_plan")
    room_carts = {}
    stable = set(stateful)
    if per_cart and not cart_plan:
        for c in gp.manifest().get("carts") or []:
            for r in c["rooms"]:
                room_carts.setdefault(r["scumm_id"], set()).add(c["id"])
        xref = cross_room_refs(unpacked, meta_room)
        stable = {s for s in stateful
                  if s in pickupable or s in xref or s in pins
                  or len(room_carts.get(meta_room.get(s, 0), ())) > 1}
        # game.json limits.stable_needs_cart: while only part of a game ships
        # (MI2's boot slice), an object whose room is on no cart stays in the
        # pool even if it is stable by the rules above: the whole game's
        # stable set does not fit the compact space.  That is a capacity debt
        # to repay before such a room ships (docs/archive/plan_mi2_boot_slice.md).
        if gp.manifest()["limits"].get("stable_needs_cart"):
            stable = {s for s in stable if room_carts.get(meta_room.get(s, 0))}
        local_of = {}       # scumm id -> its one cart
        unplaced = set()
        for s in sorted(stateful - stable):
            cs = room_carts.get(meta_room.get(s, 0), set())
            if len(cs) == 1:
                local_of[s] = next(iter(cs))
            else:
                unplaced.add(s)
        print(f"  per-cart ids: {len(stable)} stable ({len(stable & pickupable)} "
              f"pickupable, {len(stable & xref)} referenced outside their room), "
              f"{len(local_of)} cart-local, {len(unplaced)} stateful in rooms on "
              f"no cart yet (left in the pool)")

    # game.json limits.compact_identity: a stateful object keeps its SCUMM id as
    # its compact id whenever that id is in [compact_base, max_obj).  The
    # converter rewrites a compare's literal as an object id unless proven
    # otherwise, and MI2's objects start so low that they collide with its verbs,
    # coordinates and counters (SC_14's `Var[100] > 128` became `> 74`).  With
    # identity the rewrite is a no-op below max_obj, whatever the literal means.
    # Spread through the range there is no contiguous top to reuse, so every
    # stateful object on a cart is stable: one cart's worth, for now.
    compact_identity = bool(gp.manifest()["limits"].get("compact_identity"))
    if compact_identity and per_cart and not cart_plan:
        stable |= set(local_of)
        local_of = {}
    if cart_plan:
        local_of = {}

    # --- id pins + overrides (plan_vanilla_and_recipes.md M3): the output is a
    # pure function of the game data and two per-game files, never of this
    # generator's previous output.
    #   object_ids.json       {"compact": {scumm: id}, "by_cart": {scumm: {cart: id}}}
    #                         ids deliberately kept stable: savegames, snapshots,
    #                         byte patches and boot hardcodes name them.  An
    #                         unpinned stateful object takes the next free id.
    #   object_overrides.json {scumm: {"name"|"flags"|"initial_room": value,
    #                         "_scanned": {field: value the scan gives}}}
    #                         curated fields; an override whose "_scanned" value
    #                         no longer matches the scan (another release or
    #                         language) is reported and NOT applied.
    gdir = root / "data" / args.game
    pin_doc = json.loads((gdir / "object_ids.json").read_text()) \
        if (gdir / "object_ids.json").exists() else {}
    ov_doc = json.loads((gdir / "object_overrides.json").read_text()) \
        if (gdir / "object_overrides.json").exists() else {}
    overrides = {int(k): v for k, v in ov_doc.items() if not k.startswith("_")}
    pinned = {int(k): int(v) for k, v in (pin_doc.get("compact") or {}).items()}
    ex_local = {int(k): {c: int(i) for c, i in v.items()}
                for k, v in (pin_doc.get("by_cart") or {}).items()}
    ex_compact_ids = {i for i in pinned.values() if i < max_obj}
    preserved = {s: i for s, i in pinned.items() if i < max_obj}
    # ...except an object the id-walk rule just evicted: it must NOT be
    # resurrected by a pin.
    for sid in walk_freed:
        if sid in preserved:
            ex_compact_ids.discard(preserved.pop(sid))
    if compact_identity:    # derived from the scan alone, nothing to keep
        preserved, ex_compact_ids = {}, set()
    def sid_of(o): return o.get("scumm_id", o["id"])
    stale_overrides = []

    def overridden(sid, field, scanned):
        ov = overrides.get(sid)
        if not ov or field not in ov:
            return scanned
        want = (ov.get("_scanned") or {}).get(field, scanned)
        if want != scanned:
            stale_overrides.append((sid, field, want, scanned))
            return scanned
        return ov[field]

    def name_of(sid):
        return overridden(sid, "name", meta_name.get(sid, ""))

    def room_of(sid):
        return overridden(sid, "initial_room", meta_room.get(sid, 0))

    def scanned_flags(sid):
        # Language-neutral: from script evidence only.  (An "openable" flag
        # used to come from ENGLISH name keywords; nothing reads it --
        # obj_get_flags() was dead-stripped 2026-07-04 -- so it is gone.)
        fl = []
        if sid in pickupable:
            fl.append("pickupable")
        if sid in talkable:
            fl.extend(["person", "talkable"])
        elif sid in give_fallback:
            fl.append("person")
        return fl

    def flags_of(sid):
        return list(overridden(sid, "flags", scanned_flags(sid)))

    # --- assign compact ids ---
    used = set(ex_compact_ids)
    def next_free():
        for i in range(compact_base, max_obj):
            if i not in used:
                return i
        raise RuntimeError("out of compact slots")

    compact = {}   # scumm id -> compact SCUMM64 id
    # Preserve ALL existing compact assignments — they were deliberately
    # compacted (inventory items), even ones the literal-int scan can't
    # confirm stateful (e.g. picked up via a variable).  Keeps boot-inventory
    # hardcodes valid.
    for sid, mi in preserved.items():
        compact[sid] = mi
    # Add compact ids for newly-stateful objects not already compact.
    # (per_cart: only the STABLE ones; locals follow, per cart.)
    if cart_plan:
        stable = set()      # assign_shared_ids below owns every id
    if compact_identity:
        for sid in sorted(s for s in stable if compact_base <= s < max_obj):
            used.add(sid); compact[sid] = sid
    for sid in sorted(s for s in stable if s not in preserved and s not in compact):
        i = next_free(); used.add(i); compact[sid] = i

    # --- cart-local ids: [stable_end, max_obj) per cart ---
    local_ids = {}      # scumm id -> {cart: id}
    stable_end = max(compact.values(), default=compact_base - 1) + 1
    if per_cart:
        by_cart = {}
        for sid, cart in local_of.items():
            by_cart.setdefault(cart, []).append(sid)
        for cart, sids in sorted(by_cart.items()):
            taken = set()
            for sid in sids:          # preserved per-cart ids first
                old = ex_local.get(sid, {}).get(cart)
                if old is not None and stable_end <= old < max_obj and old not in taken:
                    local_ids[sid] = {cart: old}; taken.add(old)
            nxt = stable_end
            for sid in sorted(sids):
                if sid in local_ids:
                    continue
                while nxt in taken:
                    nxt += 1
                if nxt >= max_obj:
                    sys.exit(f"cart {cart}: {len(sids)} cart-local objects do "
                             f"not fit [{stable_end}, {max_obj}) above the "
                             f"{stable_end - compact_base} stable ids — "
                             f"split the cart or shrink the stable set")
                local_ids[sid] = {cart: nxt}; taken.add(nxt)
            print(f"  cart {cart}: {len(sids)} local ids in "
                  f"[{stable_end}, {max(taken) + 1 if taken else stable_end})")

    # --- hub carts (limits.object_cart_plan): one id per object, shared between
    # objects that never meet on a cart.  An object on every planned cart is an
    # ordinary stable id; the rest ride in id_by_cart under each of their carts,
    # with one value, so a script converted without a cart still resolves it.
    if cart_plan:
        reach = object_reach(unpacked, stateful, pickupable, meta_room, cart_plan)
        old_ids = {s: next(iter(by.values())) for s, by in ex_local.items()}
        old_ids.update(compact)
        # Whole-game compact ids too: the run planner must see who holds what.
        # (Without runs they are re-derived first-fit, which gives the same ids.)
        if pins_cfg.get("id_runs"):
            old_ids = {**{s: i for s, i in pinned.items() if i < max_obj}, **old_ids}
        shared = assign_shared_ids(reach, old_ids, compact_base, max_obj,
                                   [tuple(r) for r in pins_cfg.get("id_runs", [])],
                                   cap=cap_obj,
                                   reserved={i for i in range(max_obj, cap_obj)
                                             if i in all_appearing and i not in reach},
                                   cheap=lambda o: bool(reach[o]) and reach[o] <= set(cart_plan.get("one_way", ())))
        every = set(cart_plan["carts"])
        compact = {s: i for s, i in shared.items() if reach[s] == every}
        local_ids = {s: {c: shared[s] for c in sorted(reach[s])}
                     for s in shared if reach[s] != every}
        for alias, real_cart in cart_plan.get("aliases", {}).items():
            for s, by in local_ids.items():
                if real_cart in by:
                    by[alias] = by[real_cart]
        per = {c: sum(1 for s in reach if c in reach[s]) for c in sorted(every)}
        print(f"  object_cart_plan: {len(stateful)} stateful, {len(compact)} on every "
              f"cart, objects per cart {per}, of {max_obj - compact_base} ids")
        stable_end = max_obj

    # --- build the full id map + defs list ---
    defs = []
    id_map = {}   # scumm -> mi64 (only non-identity)
    # 1) stateful compact
    for sid in sorted(compact, key=lambda s: compact[s]):
        mi = compact[sid]
        id_map[sid] = mi
        defs.append({"id": mi, "scumm_id": sid, "name": name_of(sid),
                     "flags": flags_of(sid), "initial_room": room_of(sid)})
    # 1b) cart-local: whole-game id = pool (scumm < max_obj) or identity,
    #     i.e. a stateless room object on every other cart; the cart's own
    #     compact id rides in id_by_cart (game_paths.apply_cart_ids).
    for sid in sorted(local_ids):
        mi = POOL_BASE + sid if sid < max_obj else sid
        id_map[sid] = mi
        defs.append({"id": mi, "scumm_id": sid, "id_by_cart": local_ids[sid],
                     "name": name_of(sid), "flags": flags_of(sid),
                     "initial_room": room_of(sid)})
    # 2) non-stateful appearing with scumm < max_obj -> pool (room-only)
    pool = sorted(s for s in all_appearing
                  if s not in compact and s not in local_ids and s < max_obj)
    for sid in pool:
        mi = POOL_BASE + sid
        id_map[sid] = mi
        defs.append({"id": mi, "scumm_id": sid, "name": name_of(sid),
                     "flags": flags_of(sid), "initial_room": room_of(sid)})
    # game_change_room.s keeps loadRoomWithEgo's "walk-to armed" flag in bit 6
    # of the target object id's hi byte (EGO_OBJ_ID_HI_MASK); every id the
    # converter can emit there must leave that bit clear.
    assert all(not (mi >> 8) & 0x40 for mi in id_map.values()), \
        "an object id has bit 14 set: game_change_room.s's walk-armed flag collides"
    # 3) non-stateful with scumm >= max_obj -> identity room-only (name entry)
    for sid in sorted(s for s in all_appearing
                      if s not in compact and s not in local_ids and s >= max_obj):
        defs.append({"id": sid, "name": name_of(sid),
                     "flags": flags_of(sid), "initial_room": room_of(sid)})

    defs.sort(key=lambda e: e["id"])

    # --- class-24 store index (gfx/conv_class24.s): by object, not by id, so a
    # saved bit means the same object on every cart.  Objects only on the one-way
    # cart come last and may wrap onto bits of objects no one returns to.
    if cart_plan:
        c24 = class24_targets(unpacked)
        one_way = set(cart_plan.get("one_way", ()))
        cameo = set(cart_plan.get("cameo_rooms", ()))
        two_way_rooms = {r for c, rooms in cart_plan["carts"].items() if c not in one_way
                         for r in rooms if r not in cameo}
        # An actor id (below compact_base, no home room) is not an object:
        # Zak's setClass(5 dolphin / 10, [untouchable]).  In the store it
        # wrapped onto a real object's bit.
        c24 = {s for s in c24 if not (s < compact_base and not meta_room.get(s, 0))}
        near = sorted(s for s in c24 if meta_room.get(s, 0) in two_way_rooms)
        far = sorted(s for s in c24 if meta_room.get(s, 0) not in two_way_rooms)
        if len(near) > CL24_BITS:
            sys.exit(f"class-24 store: {len(near)} two-way objects > {CL24_BITS} bits")
        index = {s: i for i, s in enumerate(near)}
        index.update({s: (len(near) + i) % CL24_BITS for i, s in enumerate(far)})
        for e in defs:
            s = sid_of(e)
            if s in index:
                e["cl24"] = index[s]
        print(f"  class-24 store: {len(near)} two-way, {len(far)} one-way, of {CL24_BITS} bits")

    # --- validate: no SCUMM64 id collisions ---
    seen = {}
    for e in defs:
        if e["id"] in seen:
            sys.exit(f"COLLISION SCUMM64 id {e['id']}: {seen[e['id']]} vs {e}")
        seen[e["id"]] = e
    n_compact = sum(1 for e in defs if e["id"] < max_obj)
    if n_compact >= max_obj - compact_base:
        sys.exit(f"compact overflow: {n_compact} >= {max_obj-compact_base}")

    # --- write (one entry per line, matching update_obj_defs style) ---
    lines = ["  " + json.dumps(e, ensure_ascii=False) for e in defs]
    defs_path.write_text("[\n" + ",\n".join(lines) + "\n]\n")

    summary = {
        "max_objects": max_obj,
        "object_ids": "per_cart" if per_cart else "whole_game",
        "stable_end": stable_end,
        "cart_local": len(local_ids),
        "stateful": len(stateful),
        "compact_total": n_compact,
        "compact_preserved": len(set(preserved) & set(compact)),
        "compact_new": len(compact) - len(set(preserved) & set(compact)),
        "pool_remapped": len(pool),
        "identity_nameonly": sum(1 for e in defs if e["id"] >= max_obj and "scumm_id" not in e),
        "defs_total": len(defs),
        "highest_compact": max((e["id"] for e in defs if e["id"] < max_obj), default=0),
        "id_map_entries": len(id_map),
    }
    print(json.dumps(summary, indent=2))
    if args.summary_json:
        Path(args.summary_json).write_text(json.dumps(
            {**summary, "id_map": {str(k): v for k, v in sorted(id_map.items())}}, indent=1))
    # patches.json stateful_pins.id_runs: runs a script steps through and orders,
    # so their compact ids must stay consecutive on every cart that has them.
    for lo, hi in pins_cfg.get("id_runs", []):
        by_sid = {sid_of(e): e for e in defs}
        for cart in {c for i in range(lo, hi + 1)
                     for c in by_sid.get(i, {}).get("id_by_cart", {})}:
            got = [by_sid[i].get("id_by_cart", {}).get(cart) for i in range(lo, hi + 1)]
            if got != list(range(got[0] or 0, (got[0] or 0) + len(got))):
                sys.exit(f"object id run {lo}..{hi} on {cart} is not consecutive: {got}")
    for sid, field, want, got in stale_overrides:
        print(f"  STALE override: scumm {sid} {field}: written for scan value "
              f"{want!r}, this input gives {got!r} -- not applied")
    print(f"wrote {defs_path} ({len(defs)} entries)")


if __name__ == "__main__":
    main()
