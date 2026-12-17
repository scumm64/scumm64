#!/usr/bin/env python3
"""
replay_state.py — build-portable game STATE for record/playback.

Shared by tools/emulator/replay_record.py and tools/emulator/replay_play.py.  Two jobs:

1. The ANCHOR.  A scenario starts from a story-state snapshot (the same
   regions the on-cart savegame carries: Var[], bitvars, obj_state,
   persist_val, actor_room, plus room + ego position), not from a VICE
   .vsf.  A .vsf pins the BUILD -- MAIN is a RAM image, so restoring one
   taken on build A while running build B executes build A's MAIN against
   build B's ROM banks.  A
   state anchor carries no code, so the same scenario replays on any build;
   it is only invalidated by a DATA change that renumbers objects, which
   SAVE_MAP_HASH detects.

   restore_anchor() pokes the regions and hands the scene rebuild to the
   engine through the pending-room mailbox -- byte-for-byte the contract
   saveload.s do_read uses for a full load, and the one
   progress_snapshot.py cmd_restore already uses.

2. The YARDSTICK.  "Same play" means the GAME STATE agrees at every event:
   room, inventory, the state of the objects the player touched.  It does
   NOT mean the RNG stream position agrees -- $DFEF is the most
   timing-sensitive byte in the machine, and two runs can differ there and
   still be the same play, which is precisely the working hypothesis for
   small engine changes.  compare_state() scores the former and reports the
   latter as information only.

Per-event the recorder stores the inventory (`inv`: compact ids with
owner == 1) and the obj_state DELTA since the previous event
(`obj_changes`: {id: [state, owner]}), with the full table once as
`obj_base` on the first event.  The replayer reconstructs the expected
table by applying the deltas cumulatively, so a divergence is reported by
object id and name, not as "472 bytes differ".
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import json
import os
import re
import sys
import time
from typing import Optional

sys.path.insert(0, str(TOOLS))
from progress_snapshot import (          # noqa: E402
    REGIONS, FORMAT_VERSION, VM_PENDING_ROOM, VM_SPAWN_X_LO,
    VM_LDROOM_PRESERVE_ACTORS, sav_to_snap, _load_obj_names, _git_head,
    REGION_FILL, REGION_RESET,
)

OBJ_STATE_ADDR = next(a for n, a, _ in REGIONS if n == "obj_state")
OBJ_STATE_SIZE = next(s for n, _, s in REGIONS if n == "obj_state")
OWNER_PLAYER = 0x01

VM_CUTSCENE_ACTIVE = 0xCFA5
VM_OVERRIDE_ACTIVE = 0xCFA6
VAR_HAVE_MSG = 0xCC26          # Var[3]
DLG_MODE = 0x02DA
VAR_CURSORSTATE = 0xCC88       # MI1 Var[52] cursor refcount: on iff (lo-1)&0xFF < 127


def cursorstate_addr() -> int:
    """The cursor refcount of the game in the tree (game_limits.h
    GS_CURSORSTATE_ADDR; Loom's is engine-owned Var[241])."""
    from replay_record import VAR_CURSORSTATE as v
    return v

ROOT = str(ROOT)
from replay_record import GAME_LIMITS_H_DEFAULT as LIMITS_H  # active game's


# ---------- low-level (callers hold the halted window) ---------------------


def _m(client, lo: int, hi: int) -> bytes:
    from replay_record import parse_mem
    raw = client.cmd_collect(f"m ${lo:04x} ${hi:04x}", prompts=1, timeout=4.0)
    return parse_mem(raw, lo, hi - lo + 1)


def _w(client, addr: int, data: bytes) -> None:
    for ofs in range(0, len(data), 16):
        chunk = data[ofs:ofs + 16]
        payload = " ".join(f"{b:02x}" for b in chunk)
        client.cmd_collect(f"> ${addr + ofs:04x} {payload}", prompts=1, timeout=2.0)


def read_obj_halted(client) -> bytes:
    """obj_state[] (472 B) — low RAM, any bank."""
    return _m(client, OBJ_STATE_ADDR, OBJ_STATE_ADDR + OBJ_STATE_SIZE - 1)


def read_regions_halted(client) -> dict:
    """Every persistent region, as {name: hex}.  `bank ram` must be selected
    (actor_room at $CEE6 is fine either way; nothing here is under the
    cart shadow, but the caller's other reads are)."""
    return {name: _m(client, addr, addr + size - 1).hex()
            for name, addr, size in REGIONS}


# ---------- pure helpers ---------------------------------------------------


_actor_id_limit = None


def actor_id_limit() -> int:
    """First compact OBJECT id (game.json limits.compact_id_base, MI1: 20).
    SCUMM shares one id space: ids below it are actors, and the scripts use
    those obj_state slots' owner byte for their own purposes (the grog mugs'
    cook/ego bookkeeping cycles obj 1's owner through 0..3), so an actor id
    with owner 1 is NOT an inventory item -- the coda replay saw a phantom
    item 1 and never matched the recorded inventory (2026-10-09)."""
    global _actor_id_limit
    if _actor_id_limit is None:
        try:
            from game_paths import GamePaths
            with open(GamePaths().manifest_path) as f:
                _actor_id_limit = int(json.load(f)["limits"]["compact_id_base"])
        except (OSError, ValueError, KeyError, TypeError):
            _actor_id_limit = 0
    return _actor_id_limit


def inv_of(obj: bytes) -> list:
    """Compact ids the player owns, sorted; actor ids excluded."""
    lo = actor_id_limit()
    return [i // 2 for i in range(0, len(obj) - 1, 2)
            if obj[i + 1] == OWNER_PLAYER and i // 2 >= lo]


# ---------- game-declared progress (game.json "replay") -------------------
#
# The object/inventory yardstick is blind to progress a game keeps in bit
# variables: MI1's insult sword fight advances by LEARNING (Bit[140+i] insult
# i, Bit[222+i] retort i) and touches no object until the Sword Master's
# T-shirt.  game.json "replay.progress_bits" declares those ranges; the
# recorder stores the set bits per event (`progress`), the replayer reads the
# live ones and compare_state() reports them like objects.  Bits are the
# converter's packed layout: Bit[N] = bit N&7 of byte PACKED_BIT_BASE + N>>3,
# PACKED_BIT_BASE = globals base + 2 * global_space.bit_vars.base (MI1 $CD38).

GLOBALS_BASE = 0xCC20
_facts = None


def replay_facts() -> dict:
    """The active game's replay facts ({} when absent).  Cached.

    Test configuration, not the game's port profile, so it lives in its own
    file, data/<game>/replay.json.  A game that still keeps it in
    game.json["replay"] is read from there."""
    global _facts
    if _facts is None:
        from game_paths import GamePaths
        gp = GamePaths()
        tests_file = gp.base / "replay.json"
        try:
            if tests_file.exists():
                _facts = json.loads(tests_file.read_text())
            else:
                with open(gp.manifest_path) as f:
                    _facts = json.load(f).get("replay", {}) or {}
        except (OSError, ValueError) as e:
            print(f"[replay] WARNING: replay facts unreadable ({e}); "
                  f"replaying without them", file=sys.stderr, flush=True)
            _facts = {}
        if not _facts:
            # Loud on purpose: without the facts the replayer still runs,
            # but drops the per-game policies (MI1's insult-fight player,
            # commit waits, ...) and fails in ways that look like engine
            # regressions.  A scratch tree copied without this file
            # failed MI1's part-1 chain at room 28 and room 49 on every build.
            print(f"[replay] WARNING: no replay facts for {gp.game}: "
                  f"{tests_file} is missing (a scratch tree needs it "
                  f"copied too); per-game replay policies are OFF",
                  file=sys.stderr, flush=True)
        # Facts the bit reads depend on, resolved once from the manifest.
        try:
            with open(GamePaths().manifest_path) as f:
                gs = json.load(f).get("global_space", {})
            _facts["_bit_base_var"] = int(gs["bit_vars"]["base"])
        except (OSError, ValueError, KeyError, TypeError):
            _facts["_bit_base_var"] = None
    return _facts


_remap = None


def scumm_var(v: int) -> int:
    """SCUMM64 Var[] slot of a SCUMM global, through the converter's own
    patches.json "global_remap" (MI1: 287 -> 215, 268 -> 133, 166 -> 209 ...;
    the manifest's replay facts are written in the game's SCUMM numbering,
    the numbering its scripts and ScummVM use).  An indexed array base is
    remapped the same way (util.py _emit_var_store: OP_STG_INDEXED on
    remap(base)), so `Var[base + k]` lives at scumm_var(base) + k."""
    global _remap
    if _remap is None:
        from game_paths import GamePaths
        try:
            with open(GamePaths().patches) as f:
                raw = json.load(f).get("global_remap", {}) or {}
            _remap = {int(k): int(x) for k, x in raw.items() if not str(k).startswith("_")}
        except (OSError, ValueError):
            _remap = {}
    return _remap.get(int(v), int(v))


_bit_remap = None


def scumm_bit(n: int) -> int:
    """Packed bit index of SCUMM Bit[n]: the converter's global_map.json
    "bit_remap" when the game has one (MI2: Bit[782] -> 677), else n."""
    global _bit_remap
    if _bit_remap is None:
        from game_paths import GamePaths
        try:
            with open(GamePaths().global_map) as f:
                raw = json.load(f).get("bit_remap", {}) or {}
            _bit_remap = {int(k): int(x) for k, x in raw.items()}
        except (OSError, ValueError):
            _bit_remap = {}
    return _bit_remap.get(int(n), int(n))


def boot_ready_halted(client) -> bool:
    """replay.json "boot_ready": conditions the boot must have reached before
    it counts as interactive gameplay, each {"bit": n, "value": 0|1} or
    {"var": n, "value": v} in SCUMM numbering; all must hold.  For a boot
    whose gaps look interactive to the engine-level test (no cutscene, no
    override, cursor on) while the game still has the player's UI off --
    MI2's SC_52 credits, between two overrides, with SC_16 having hidden the
    verbs and stopped the hover script (Bit[782] = 1) until the campfire
    story ends.  Machine halted.  True when nothing is declared."""
    for c in replay_facts().get("boot_ready") or []:
        if not isinstance(c, dict):
            continue
        if "bit" in c:
            base = packed_bit_base()
            if base is None:
                continue
            b = scumm_bit(c["bit"])
            byte = _m(client, base + (b >> 3), base + (b >> 3))[0]
            if bool(byte & (1 << (b & 7))) != bool(c.get("value", 1)):
                return False
        elif "var" in c:
            a = GLOBALS_BASE + 2 * scumm_var(c["var"])
            w = _m(client, a, a + 1)
            if (w[0] | (w[1] << 8)) != (int(c.get("value", 0)) & 0xFFFF):
                return False
    return True


def progress_ranges() -> list:
    """[{name, bit_base, first, last}, ...] as declared, [] when none."""
    return [r for r in replay_facts().get("progress_bits", [])
            if not str(r.get("name", "_")).startswith("_")]


def word_ranges() -> list:
    """game.json replay.progress_words: progress kept in whole globals, not
    packed bits (Loom: the draft table's learned/cast flags, the notes the
    ego can play).  Each entry is one of
      {name, var, count, stride, mask}  item k is SET when
                                        Var[var + k*stride] & mask
      {name, var, level: true, last}    items 1..Var[var] are SET (a count
                                        that only grows)
    normalised here to the progress_bits fields the scoring reads (first,
    last)."""
    out = []
    for r in replay_facts().get("progress_words", []) or []:
        if str(r.get("name", "_")).startswith("_"):
            continue
        r = dict(r)
        r["var"] = scumm_var(int(r["var"]))
        if r.get("level"):
            r["first"], r["last"] = 1, int(r.get("last", 255))
        else:
            r["first"], r["last"] = 0, int(r["count"]) - 1
            r["stride"] = int(r.get("stride", 1))
            r["mask"] = int(r["mask"])
        out.append(r)
    return out


def all_progress_ranges() -> list:
    """progress_bits ranges + progress_words ranges: what is scored."""
    return progress_ranges() + word_ranges()


def _word_items(r: dict, var_val) -> list:
    """Set items of one progress_words range; var_val(v) -> 16-bit Var[v]."""
    if r.get("level"):
        return list(range(1, min(var_val(r["var"]), r["last"]) + 1))
    return [k for k in range(r["first"], r["last"] + 1)
            if var_val(r["var"] + k * r["stride"]) & r["mask"]]


def _word_span(rngs: list) -> Optional[tuple]:
    vs = []
    for r in rngs:
        vs.append(r["var"])
        vs.append(r["var"] + (0 if r.get("level") else (r["last"]) * r["stride"]))
    return (min(vs), max(vs)) if vs else None


def packed_bit_base() -> Optional[int]:
    b = replay_facts().get("_bit_base_var")
    return None if b is None else GLOBALS_BASE + 2 * b


def _bit_set(packed: bytes, n: int) -> bool:
    i = n >> 3
    return i < len(packed) and bool(packed[i] & (1 << (n & 7)))


def progress_from_packed(packed: bytes) -> dict:
    """{range name: sorted list of SET item indices} from the packed bit
    bytes (relative to PACKED_BIT_BASE)."""
    out = {}
    for r in progress_ranges():
        out[r["name"]] = [i for i in range(int(r["first"]), int(r["last"]) + 1)
                          if _bit_set(packed, int(r["bit_base"]) + i)]
    return out


def progress_from_vars(vars_bytes: bytes) -> Optional[dict]:
    """Progress carried by an anchor's `vars` region (the packed bits and the
    progress words both live inside Var[])."""
    out = None
    base = packed_bit_base()
    if base is not None and progress_ranges():
        off = base - GLOBALS_BASE
        out = progress_from_packed(vars_bytes[off:])
    wr = word_ranges()
    if wr:
        def val(v):
            return (vars_bytes[2 * v] | (vars_bytes[2 * v + 1] << 8)) \
                if 2 * v + 1 < len(vars_bytes) else 0
        out = dict(out or {})
        for r in wr:
            out[r["name"]] = _word_items(r, val)
    return out


def _packed_len() -> int:
    top = 0
    for r in progress_ranges():
        top = max(top, int(r["bit_base"]) + int(r["last"]))
    for extra in replay_facts().get("_extra_bit_tops", []):
        top = max(top, int(extra))
    return (top >> 3) + 1


def read_packed_bits_halted(client) -> Optional[bytes]:
    """The packed bit bytes covering every declared range (`bank ram` is
    not needed: Var[] sits in low RAM under no shadow)."""
    base = packed_bit_base()
    if base is None or not progress_ranges():
        return None
    return _m(client, base, base + _packed_len() - 1)


def read_progress_halted(client) -> Optional[dict]:
    packed = read_packed_bits_halted(client)
    out = None if packed is None else progress_from_packed(packed)
    wr = word_ranges()
    if wr:
        lo, hi = _word_span(wr)
        raw = _m(client, GLOBALS_BASE + 2 * lo, GLOBALS_BASE + 2 * hi + 1)
        def val(v):
            return raw[2 * (v - lo)] | (raw[2 * (v - lo) + 1] << 8)
        out = dict(out or {})
        for r in wr:
            out[r["name"]] = _word_items(r, val)
    return out


def progress_diff(recorded: Optional[dict], live: Optional[dict]) -> tuple:
    """(missing, extra): lines naming every declared bit the live run lacks
    / has beyond the recording, `bit 140+7 (insult 7): live 0, recorded 1`
    style (without the DIFF prefix).  Identities only -- see
    progress_shortfall for what is SCORED."""
    if not recorded or live is None:
        return [], []
    missing, extra = [], []
    for r in all_progress_ranges():
        name = r["name"]
        if name not in recorded or name not in live:
            continue
        want, got = set(recorded[name]), set(live[name])
        for i in sorted(want ^ got):
            where = (f"bit {r['bit_base']}+{i}" if "bit_base" in r else
                     f"Var[{r['var']}]" if r.get("level") else
                     f"Var[{r['var'] + i * r['stride']}]&${r['mask']:04x}")
            line = (f"{where} ({name} {i}): "
                    f"live {int(i in got)}, recorded {int(i in want)}")
            (missing if i in want else extra).append(line)
    return missing, extra


def progress_shortfall(recorded: Optional[dict], live: Optional[dict]) -> list:
    """What is SCORED: per declared range, the COUNT of learned items.  The
    fight is random on both sides -- which insult a pirate throws, hence
    which retort he teaches -- so the recorded SET is one draw, not a
    requirement; a live run with as many of each as the player had is as
    far along (decided after a run that spent eight
    extra encounters chasing insults 3 and 4 that no pirate threw).  Lines
    like `insult count: live 14, recorded 20 (short by 6)`, empty when the
    live run is at least as far along in every range."""
    if not recorded or live is None:
        return []
    out = []
    for r in all_progress_ranges():
        name = r["name"]
        if name not in recorded or name not in live:
            continue
        top = int(r.get("score_last", r["last"]))     # scored part of the range
        want = len({i for i in recorded[name] if int(r["first"]) <= i <= top})
        got = len({i for i in live[name] if int(r["first"]) <= i <= top})
        if got < want:
            out.append(f"{name} count: live {got}, recorded {want} (short by {want - got}"
                       + (f", {name}s {r['first']}..{top} scored)" if top != int(r["last"]) else ")"))
    return out


def rebase_progress(events: list, first_recorded: dict, live: dict) -> list:
    """A chained recording's progress counts are what the player ARRIVED
    with plus what its own actions add; only the latter is this recording's
    claim.  When the live run reaches the hand-over with fewer of a range
    than the recording's first event has (the player fought pirates between
    two recording sessions: the second trial ends with 12 retorts and the
    third starts with 14), lower every recorded count of this
    recording by the difference, dropping ids the live run lacks (identity
    is never scored).  A live SURPLUS needs nothing: counts score as
    "at least".  Returns the lines to print, one per rebased range."""
    out = []
    if not first_recorded or live is None:
        return out
    for r in all_progress_ranges():
        name = r["name"]
        if name not in first_recorded or name not in live:
            continue
        lo, top = int(r["first"]), int(r.get("score_last", r["last"]))
        rec = {i for i in first_recorded[name] if lo <= i <= top}
        got = {i for i in live[name] if lo <= i <= top}
        d = len(rec) - len(got)
        if d <= 0:
            continue
        pick = sorted(rec - got)[:d]
        if len(pick) < d:
            pick += sorted(rec - set(pick))[:d - len(pick)]
        drop = set(pick)
        for e in events:
            pr = e.get("progress")
            if pr and name in pr:
                pr[name] = [i for i in pr[name] if i not in drop]
        out.append(f"{name} count: the recording starts with {len(rec)}, the live run "
                   f"arrives with {len(got)}; scoring this recording's {name} counts "
                   f"{d} lower (what its own actions add is what it claims)")
    return out


def handover_object_patches(live_obj: bytes, recorded: bytes) -> tuple:
    """At a chain hand-over: where the next recording's STARTING obj_state
    (its first event's obj_base) differs from the live world.  Recordings
    made in separate sessions are not contiguous -- the second-trial session
    of part one ends with the Scumm Bar's kitchen doors closed and the
    third-trial session starts with them open (the player went through the
    kitchen in between, unrecorded), and the coda walks through that open
    door (chain run 10).  Returns ({id: (state, owner)}, notes):
    the recorded bytes to apply so the next chunk starts from the world its
    own recording saw, plus one note per object.  Never patched: slots
    below the object base (script bookkeeping, see actor_id_limit) and
    anything that is inventory on either side (owner 1) -- the checkpoint
    has just verified the inventory, and a difference there is a failure,
    not a gap."""
    patches, notes = {}, []
    if not live_obj or not recorded:
        return patches, notes
    lim = actor_id_limit()
    for i in range(lim, min(len(live_obj), len(recorded)) // 2):
        ls, lo = live_obj[2 * i], live_obj[2 * i + 1]
        rs_, ro = recorded[2 * i], recorded[2 * i + 1]
        if (ls, lo) == (rs_, ro) or lo == 1 or ro == 1:
            continue
        patches[i] = (rs_, ro)
        notes.append(f"obj {obj_name(i)}: live state={ls} owner={lo} -> "
                     f"recorded start state={rs_} owner={ro}")
    if patches:
        notes.insert(0, f"hand-over: the next recording starts with {len(patches)} "
                        f"object(s) in a state the live run does not have (play "
                        f"between the sessions is not recorded); applying its "
                        f"starting state so the chunk begins where it did")
    return patches, notes


def handover_var_ranges() -> list:
    """game.json replay.handover_vars: the globals a chain reconciles at a
    hand-over from the next recording's anchor -- values the GAME draws at
    random and the player then acts on (MI1: the storekeeper's safe
    combination, Var[220..223], drawn when he opens the safe in the
    prep-work session and replayed from memory in the coda; a chain's own
    game drew 1,3,4,4 where the recordings saw 4,4,2,3, chain run 11).
    Each entry: {name, first, count}."""
    out = []
    for r in replay_facts().get("handover_vars", []) or []:
        try:
            out.append({"name": str(r.get("name") or f"Var[{int(r['first'])}..]"),
                        "first": int(r["first"]), "count": int(r.get("count", 1))})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def handover_var_patches(rng: dict, live_vals: list, anchor_vars: bytes) -> tuple:
    """({var: value}, notes) for one handover_var_ranges() entry: the anchor's
    16-bit values where they differ from the live ones."""
    patches, notes = {}, []
    for k in range(rng["count"]):
        v = rng["first"] + k
        if 2 * v + 1 >= len(anchor_vars) or k >= len(live_vals):
            break
        want = anchor_vars[2 * v] | (anchor_vars[2 * v + 1] << 8)
        if want != live_vals[k]:
            patches[v] = want
    if patches:
        notes.append(f"hand-over: {rng['name']} (Var[{rng['first']}..{rng['first'] + rng['count'] - 1}]) "
                     f"live {live_vals} differs from the next recording's anchor "
                     f"{[anchor_vars[2 * (rng['first'] + k)] | (anchor_vars[2 * (rng['first'] + k) + 1] << 8) for k in range(rng['count'])]}: "
                     f"a value the game drew at random and the player acted on; taking the anchor's")
    else:
        notes.append(f"hand-over: {rng['name']} (Var[{rng['first']}..{rng['first'] + rng['count'] - 1}]) "
                     f"live {live_vals} matches the next recording's anchor")
    return patches, notes


def progress_superset(live: Optional[dict], recorded: Optional[dict]) -> bool:
    """Has the live run learned AT LEAST AS MUCH as the recording, per range
    (counts, not identities -- see progress_shortfall)?"""
    if not recorded:
        return True
    if live is None:
        return False
    return not progress_shortfall(recorded, live)


def progress_summary(p: Optional[dict]) -> str:
    if not p:
        return "-"
    return ", ".join(f"{len(v)} {k}s" for k, v in p.items())


DLG_DYN_TEXT_BASE = 0xFE00       # romcall.h DLG_DYN_TEXT_BASE (under the KERNAL: `bank ram`)
DLG_DYN_SLOT_WIDTH = 64
MSG_ID_DYNAMIC = 0xFE


def dyn_text_halted(client, idx: int) -> str:
    """DLG_DYN_TEXT[idx], the text of a state-built menu option (the caller
    holds a `bank ram` halted window: $FE00 is under the KERNAL)."""
    a = DLG_DYN_TEXT_BASE + DLG_DYN_SLOT_WIDTH * idx
    raw = _m(client, a, a + DLG_DYN_SLOT_WIDTH - 1)
    raw = raw.split(b"\0", 1)[0]
    # PETSCII as the renderer wants it: upper-case letters sit at $C1-$DA
    # (dlg_petscii.s), the rest is ASCII.
    return "".join(chr(b - 0x80) if 0xC1 <= b <= 0xDA else
                   (chr(b) if 32 <= b < 127 else "?") for b in raw)


def read_dyn_choice_halted(client, dlg: bytes, idx: int) -> Optional[dict]:
    """For a choice on a STATE-BUILT menu (dlg msg id MSG_ID_DYNAMIC): the
    option's item index (Var[option_item_var + idx]), the insult being
    answered (prompt_var), whose turn it is and the option's text.  None
    when the game declares no dynamic menu or the choice is a static one."""
    dm = replay_facts().get("dynamic_menu")
    if not dm or dlg is None or len(dlg) < 14 or idx >= 6:
        return None
    if dlg[8 + idx] != MSG_ID_DYNAMIC:
        return None
    try:
        item = read_var_halted(client, scumm_var(dm["option_item_base"])
                               + int(dm.get("option_item_offset", 0)) + idx)
        prompt = read_var_halted(client, scumm_var(dm["prompt_var"]))
        turn = read_var_halted(client, scumm_var(dm["turn_var"]))
        ego = read_var_halted(client, scumm_var(dm["ego_var"]))
        opp = read_var_halted(client, scumm_var(dm["opponent_var"]))
        text = dyn_text_halted(client, idx)
    except (KeyError, IOError, ValueError):
        return None
    return {"item": item, "prompt": prompt,
            "turn": "ego" if turn == ego else ("opponent" if turn == opp else turn),
            "dyn_text": text}


_known_ids = None


def known_object_ids() -> Optional[set]:
    """Every id in the game's object directory (dobj.xml: objects AND the
    actor ids below them -- SCUMM shares one id space).  None when the file
    cannot be read."""
    global _known_ids
    if _known_ids is None:
        try:
            import xml.etree.ElementTree as ET
            from game_paths import GamePaths
            root = ET.parse(GamePaths().dobj_xml).getroot()
            _known_ids = {int(e.text) for e in root.iter("id")}
        except Exception:
            _known_ids = False
    return _known_ids or None


def read_var_halted(client, var: int) -> int:
    a = GLOBALS_BASE + 2 * var
    b = _m(client, a, a + 1)
    return b[0] | (b[1] << 8)


def read_vars_halted(client, first: int, count: int) -> list:
    a = GLOBALS_BASE + 2 * first
    b = _m(client, a, a + 2 * count - 1)
    return [b[2 * k] | (b[2 * k + 1] << 8) for k in range(count)]


def obj_delta(prev: Optional[bytes], cur: bytes) -> dict:
    """{id: [state, owner]} for every slot that differs from `prev`."""
    if prev is None:
        return {}
    out = {}
    for i in range(0, min(len(prev), len(cur)) - 1, 2):
        if prev[i] != cur[i] or prev[i + 1] != cur[i + 1]:
            out[str(i // 2)] = [cur[i], cur[i + 1]]
    return out


def apply_delta(base: bytes, delta: dict) -> bytes:
    b = bytearray(base)
    for k, (st, ow) in (delta or {}).items():
        i = 2 * int(k)
        if i + 1 < len(b):
            b[i], b[i + 1] = st, ow
    return bytes(b)


def expected_obj_tables(events: list, base: Optional[bytes] = None) -> list:
    """For each event, the obj_state the recording had when it fired (None
    for recordings made before the state fields existed).  `base` -- the
    anchor's obj_state -- stands in when the first event carries no
    obj_base (a chunk split out of a longer recording)."""
    out, cur = [], base
    for ev in events:
        if ev.get("obj_base"):
            cur = bytes.fromhex(ev["obj_base"])
        if cur is not None and "obj_changes" in ev:
            cur = apply_delta(cur, ev["obj_changes"])
        out.append(cur)
    return out


def build_map_hash() -> Optional[int]:
    """SAVE_MAP_HASH of the build in the tree (generated game_limits.h)."""
    try:
        m = re.search(r"#define\s+SAVE_MAP_HASH\s+(0[xX][0-9a-fA-F]+|\d+)",
                      open(LIMITS_H).read())
    except OSError:
        return None
    return int(m.group(1), 0) & 0xFF if m else None


# ---------- anchor: capture / load / restore --------------------------------


def wait_quiescent(client, halt, resume, timeout: float = 10.0,
                   poll: float = 0.1, walking_addr: Optional[int] = None) -> bool:
    """Poll until no cutscene/override, no message on screen and no dialogue
    menu — the precondition a savegame has too — and, given `walking_addr`
    (game.c `walking`), the ego standing: an anchor holds the ego's position
    but not a walk in flight, so a walk the player started just before the
    recorder attached is lost on replay (MI2 part 1: the walk
    into the cartographer's was under way at the anchor, the recording's
    first click was incidental, and the replay never left room 7).
    Returns False on timeout (the caller may still proceed; the anchor is
    then taken mid-action)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        client.begin_tx()
        try:
            halt(client)
            flags = _m(client, VM_CUTSCENE_ACTIVE, VM_OVERRIDE_ACTIVE)
            msg = _m(client, VAR_HAVE_MSG, VAR_HAVE_MSG)[0]
            dlg = _m(client, DLG_MODE, DLG_MODE)[0]
            cur = _m(client, cursorstate_addr(), cursorstate_addr())[0]
            walk = _m(client, walking_addr, walking_addr)[0] if walking_addr else 0
            resume(client)
        finally:
            client.end_tx()
        if (not flags[0] and not flags[1] and not msg and not dlg and not walk
                and ((cur - 1) & 0xFF) < 127):
            return True
        time.sleep(poll)
    return False


# VM script slots (romcall.h / vm/vm_slot_helpers.s): a 7-byte record per
# slot, state at +2 (0 = inactive); the slot's script id in SCRIPT_ID_TABLE.
# Mirrored here so a restore can stop scripts the way _vm_stop_script does.
VM_SLOT_BASES = (0xCF31, 0xCF38, 0xCF3F, 0xCF46, 0x4060, 0x4067, 0x406E, 0x4075,
                 0x1540, 0x1547, 0x154E, 0x1555, 0x155C, 0x1563, 0x156A, 0x1571)
SCRIPT_ID_TABLE = 0x1688            # romcall.h SCRIPT_ID_TABLE
FREEZE_PROOF_MASK_LO = 0x1DAD       # romcall.h VM_SLOT_FREEZE_PROOF_MASK (slots 0-7)
FREEZE_PROOF_MASK_HI = 0x1698       # VM_SLOT_FREEZE_PROOF_MASK_HI (slots 8-15)
CUTSCENE_PTR_LO = 0x1B00            # vm_slot_helpers.s: per-slot override pointer
CUTSCENE_PTR_HI = 0x1B10


def read_running_scripts_halted(client) -> list:
    """[(slot, script_id), ...] of every active VM slot (machine halted)."""
    ids = _m(client, SCRIPT_ID_TABLE, SCRIPT_ID_TABLE + 15)
    out = []
    for slot, base in enumerate(VM_SLOT_BASES):
        if _m(client, base + 2, base + 2)[0]:
            out.append((slot, ids[slot]))
    return out


def stop_unrecorded_scripts_halted(client, keep: set) -> list:
    """Stop every running slot whose script id is not in `keep`: what a real
    savegame load does (it replaces the whole slot table), which the anchor
    restore otherwise is not.  Without it a script the boot left running
    outlives the restore and carries on in the restored game: MI2's SC_52
    (opening credits) sits between two overrides when the boot first looks
    interactive, then shows the Scabb caption and moves the ego to the
    campfire, room 5, mid-replay.  Same steps as
    vm_slot_helpers.s _vm_stop_script.  Returns the stopped ids."""
    stopped = []
    for slot, sid in read_running_scripts_halted(client):
        if sid in keep:
            continue
        _w(client, VM_SLOT_BASES[slot] + 2, b"\x00")
        _w(client, SCRIPT_ID_TABLE + slot, b"\x00")
        # _vm_slot_release_override: drop the slot's override registration;
        # clear VM_OVERRIDE_ACTIVE when no other slot holds one and no
        # cutscene owns the flag.
        ptr = _m(client, CUTSCENE_PTR_LO + slot, CUTSCENE_PTR_LO + slot)[0] | \
            _m(client, CUTSCENE_PTR_HI + slot, CUTSCENE_PTR_HI + slot)[0]
        if ptr:
            _w(client, CUTSCENE_PTR_LO + slot, b"\x00")
            _w(client, CUTSCENE_PTR_HI + slot, b"\x00")
            lo = _m(client, CUTSCENE_PTR_LO, CUTSCENE_PTR_LO + 15)
            hi = _m(client, CUTSCENE_PTR_HI, CUTSCENE_PTR_HI + 15)
            if not any(lo) and not any(hi) \
                    and not _m(client, VM_CUTSCENE_ACTIVE, VM_CUTSCENE_ACTIVE)[0]:
                _w(client, VM_OVERRIDE_ACTIVE, b"\x00")
        mask = FREEZE_PROOF_MASK_LO if slot < 8 else FREEZE_PROOF_MASK_HI
        m = _m(client, mask, mask)[0] & ~(1 << (slot & 7)) & 0xFF
        _w(client, mask, bytes([m]))
        stopped.append(sid)
    return stopped


def capture_anchor(client, halt, resume, room_addr: int, actor_x_addr: int,
                   actor_y_addr: int, note: str = "") -> dict:
    """progress_snapshot-schema dict of the live story state (one halted
    window), stamped with the build's SAVE_MAP_HASH so a restore onto a
    renumbered object map is refused instead of scrambling ownership."""
    client.begin_tx()
    try:
        halt(client)
        client.cmd_collect("bank ram", prompts=1, timeout=2.0)
        regions = read_regions_halted(client)
        room = _m(client, room_addr, room_addr)[0]
        ax = _m(client, actor_x_addr, actor_x_addr + 1)
        ay = _m(client, actor_y_addr, actor_y_addr)[0]
        scripts = sorted({sid for _, sid in read_running_scripts_halted(client)})
        resume(client)
    finally:
        client.end_tx()
    return {
        "format": FORMAT_VERSION,
        "date": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "git_head": _git_head(),
        "note": note,
        "map_hash": build_map_hash(),
        "room": room,
        "ego_x": ax[0] | (ax[1] << 8),
        "ego_y": ay,
        "regions": regions,
        # Script ids running when the anchor was taken: a restore stops
        # any other (stop_unrecorded_scripts_halted), as a load would.
        "scripts": scripts,
    }


def load_anchor(path: str) -> dict:
    """A .state.json / progress_snapshot .json, or an on-cart .sav."""
    if path.endswith(".sav") or open(path, "rb").read(4) == b"MI64":
        blob = open(path, "rb").read()
        snap = sav_to_snap(blob, source_name=os.path.basename(path))
        # v4+ saves carry the map hash as the 13th header byte; sav_to_snap
        # skips it, so pick it up here for the same refusal a load would get.
        if blob[4] >= 4:
            snap["map_hash"] = blob[12]
        return snap
    return json.load(open(path))


def check_anchor(snap: dict, force: bool = False) -> Optional[str]:
    """None if the anchor is loadable on this build, else the reason."""
    sizes = {name: len(bytes.fromhex(snap["regions"][name]))
             for name, _, _ in REGIONS if name in snap.get("regions", {})}
    bad = [(n, s, sizes[n]) for n, _, s in REGIONS if n in sizes and sizes[n] != s]
    if bad:
        return "region size mismatch: " + ", ".join(
            f"{n} {got}B (engine {want}B)" for n, want, got in bad)
    if "obj_state" not in sizes:
        return "anchor has no obj_state region"
    want, got = build_map_hash(), snap.get("map_hash")
    if want is not None and got is not None and want != got and not force:
        return (f"SAVE_MAP_HASH ${got:02x} (anchor) != ${want:02x} (build): the "
                f"object map was renumbered; re-record, or restamp if the id "
                f"space only GREW (tools/emulator/restamp_save.py), or --force-state")
    return None


def menu_load_zero_vars() -> list:
    """game.json menu_load.zero_vars of the active game ([] when absent)."""
    try:
        from game_paths import GamePaths
        with open(GamePaths().manifest_path) as f:
            return [int(v) for v in json.load(f).get("menu_load", {}).get("zero_vars", [])]
    except (OSError, ValueError, TypeError):
        return []


def restore_anchor_halted(client, snap: dict, inv_reload_addr: Optional[int],
                          room: Optional[int] = None) -> list:
    """Poke the anchor INTO A HALTED MACHINE and queue the room re-entry.
    Mirrors saveload.s do_read's full-load tail exactly: regions, then
    inv_reload_pending, VM_LDROOM_PRESERVE_ACTORS = 0, spawn coords (or
    zeros for the spawn-table fallback), pending room.  The caller owns the
    halted window so it can arm the step-gate in the same one.  An anchor
    that lists its running scripts ("scripts") also stops every other one
    first; returns the ids stopped ([] for an older anchor)."""
    stopped = []
    if snap.get("scripts") is not None:
        stopped = stop_unrecorded_scripts_halted(client, set(snap["scripts"]))
    for name, addr, size in REGIONS:
        if name not in snap["regions"]:
            if name not in REGION_RESET:
                continue
            # An anchor older than the region: write what saveload.s do_read
            # leaves for a pre-region file, not the boot session's leftovers.
            data = bytes([REGION_FILL.get(name, 0)] * size)
        else:
            data = bytes.fromhex(snap["regions"][name])
        _w(client, addr, data)
        back = _m(client, addr, addr + size - 1)
        if back != data:
            bad = next(i for i in range(size) if back[i] != data[i])
            raise RuntimeError(f"verify FAILED in {name} at ${addr + bad:04X}: "
                               f"wrote {data[bad]:02X}, read {back[bad]:02X}")
    # A restore is a load that bypasses the game's own save screen, exactly
    # like SCUMM64's F5 menu: zero what that screen would have left at 0
    # (game.json menu_load.zero_vars; Loom: Var[100], so the room re-entry
    # redraws the distaff -- without it a restored Loom game has no distaff
    # strip).  MI1 declares none.
    for v in menu_load_zero_vars():
        _w(client, GLOBALS_BASE + 2 * v, b"\x00\x00")
    if inv_reload_addr:
        _w(client, inv_reload_addr, b"\x01")
    room = snap.get("room") if room is None else room
    if room is None:
        raise RuntimeError("anchor has no room; cannot queue the re-entry")
    x, y = snap.get("ego_x"), snap.get("ego_y")
    _w(client, VM_LDROOM_PRESERVE_ACTORS, b"\x00")
    if x is not None and y is not None and (x or y):
        _w(client, VM_SPAWN_X_LO, bytes([x & 0xFF, (x >> 8) & 0xFF,
                                         y & 0xFF, (y >> 8) & 0xFF]))
    else:
        _w(client, VM_SPAWN_X_LO, b"\x00\x00\x00\x00")
    _w(client, VM_PENDING_ROOM, bytes([room & 0xFF]))
    return stopped


# ---------- comparison -----------------------------------------------------


class StateDiff:
    """Result of compare_state(): `hard` findings decide pass/fail, `soft`
    ones are reported.  Both are lists of strings."""
    def __init__(self):
        self.hard, self.soft, self.info = [], [], []

    @property
    def ok(self) -> bool:
        return not self.hard

    def lines(self, prefix: str = "[replay]   ") -> list:
        out = [f"{prefix}DIFF {s}" for s in self.hard]
        out += [f"{prefix}warn {s}" for s in self.soft]
        out += [f"{prefix}info {s}" for s in self.info]
        return out


_names = None


def obj_name(cid: int) -> str:
    global _names
    if _names is None:
        _names = _load_obj_names()
    n = _names.get(cid)
    return f"{cid} ({n})" if n else str(cid)


def compare_state(ev: dict, expected_obj: Optional[bytes], live: dict,
                  touched: set, strict_objs: bool = False,
                  checkpoint: bool = False) -> StateDiff:
    """Score the live state against what `ev` was recorded under.

    live = {"room", "inv", "obj" (bytes), "ego", "rng", "cut"}.
    Hard: room; inventory; the state/owner of objects the player CLICKED so
    far (`touched`).  Soft: other objects whose recorded state differs
    (ambient toggles — doors, lights — are timing-driven and may legitimately
    disagree).  Info: ego distance, RNG stream position.
    """
    d = StateDiff()
    if live["room"] != ev["room"]:
        d.hard.append(f"room: live {live['room']}, recorded {ev['room']}")
    if "inv" in ev and live.get("inv") is not None:
        lo = actor_id_limit()        # recordings made before the actor filter
        want = {i for i in ev["inv"] if i >= lo}
        got = {i for i in live["inv"] if i >= lo}
        if want != got:
            miss = ", ".join(obj_name(i) for i in sorted(want - got))
            extra = ", ".join(obj_name(i) for i in sorted(got - want))
            d.hard.append("inventory: " + "; ".join(
                s for s in (f"missing {miss}" if miss else "",
                            f"unexpected {extra}" if extra else "") if s))
    if expected_obj is not None and live.get("obj") is not None:
        for i in range(0, min(len(expected_obj), len(live["obj"])) - 1, 2):
            if expected_obj[i:i + 2] != live["obj"][i:i + 2]:
                cid = i // 2
                s = (f"obj {obj_name(cid)}: live state={live['obj'][i]} "
                     f"owner={live['obj'][i + 1]}, recorded state="
                     f"{expected_obj[i]} owner={expected_obj[i + 1]}")
                (d.hard if (strict_objs or cid in touched) else d.soft).append(s)
    # Game-declared progress bits (game.json "replay.progress_bits").  Hard
    # at a terminal `end`: the fight is random, so mid-fight counts
    # legitimately differ, but by the end of the run the live game must have
    # learned what the player had.  At a chain CHECKPOINT (an `end` with a
    # recording after it) a shortfall is only a warning: the next
    # recording's anchor was taken from a different run, whose random pirate
    # encounters taught a different number of insults/retorts, and its
    # fights are played by policy anyway (part 1's coda -> coda tail seam,
    # 13 vs 14 retorts).  The terminal end still scores it.
    # Elsewhere: information.
    if ev.get("progress") and live.get("progress") is not None:
        short = progress_shortfall(ev["progress"], live["progress"])
        missing, extra = progress_diff(ev["progress"], live["progress"])
        if ev.get("kind") == "end" and not checkpoint:
            d.hard.extend(short)
        elif ev.get("kind") == "end":
            d.soft.extend(f"{s} (chain checkpoint: not scored)" for s in short)
            d.info.extend(f"{s} (identity only; counts are scored)" for s in missing + extra)
        else:
            d.info.extend(f"{s} (not scored here)" for s in short)
    ego = ev.get("ego")
    if ego and live.get("ego") and ego[0] < 0x8000 and live["ego"][0] < 0x8000:
        dx, dy = live["ego"][0] - ego[0], live["ego"][1] - ego[1]
        if abs(dx) > 4 or abs(dy) > 4:
            d.info.append(f"ego: live {tuple(live['ego'])}, recorded {tuple(ego)}")
    if ev.get("rng") is not None and live.get("rng") is not None \
            and ev["rng"] != live["rng"]:
        d.info.append(f"rng: live ${live['rng']:02x}, recorded ${ev['rng']:02x} "
                      f"(not scored)")
    return d
