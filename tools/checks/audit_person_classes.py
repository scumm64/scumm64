#!/usr/bin/env python3
"""Find objects that need the 'person' flag in object_defs.json.

SC_002's GIVE-to-NPC dispatch only fires verb 80 on a target after it
passes a `classOfIs(obj, person)` check. That class bit comes from
build_class_table.py's SYN_PERSON synthesis, which keys off the 'person'
flag in object_defs.json. Any NPC that's missing from object_defs (or
present but without the 'person' flag) silently swallows GIVE clicks —
the prisoner-give-mints regression in May 2026 was exactly this.

Heuristic — flag 'person' when either:
  - obj has a verb-80 handler in any room's scripts.json
    (verb 80 IS the give-fallback handler — defining one means the
     author expects SC_002's person branch to fire), OR
  - obj is the literal target of `set_class(obj, [..., 133, ...])` in
    any IR script (133 = SCUMM polarity-set form of class 5 = person;
    matches the existing --set-class 637:5 escape hatch).

Note: 'talkable' is intentionally NOT detected. The engine never reads
OBJ_TALKABLE — talk-to dispatch is direct (verb 12 → script handler),
no class-of-is gate. Adding 'talkable' would be cosmetic noise that
doesn't affect any runtime behavior. Revisit if the engine ever starts
gating talk on a class.

Modes:
  default        dry-run; prints proposed JSON entries and patch
                 instructions; exits 1 if anything is missing
                 (Makefile-friendly).
  --write        patch data/object_defs.json in place.
  --check        no JSON output, just a one-line summary + exit code.

Caveats:
  - set_class targets that are local/global var refs (not literals) can't
    be statically resolved; we emit a one-line WARN for each so they
    don't get silently skipped.
  - set_class targets in the actor-id range (1..12) are reported but
    flagged — they refer to actor slots, not hotspot objects, and
    usually don't need an object_defs entry.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple


REPO_ROOT = ROOT
from game_paths import GamePaths  # noqa: E402
_GP = GamePaths()
DEFAULT_ROOMS_DIR = _GP.rooms
DEFAULT_IR_DIR = None   # --ir-dir: MI1 descumm IR, for comparison only
DEFAULT_OBJ_DEFS = _GP.object_defs
DEFAULT_ACTOR_OBJ_MAP = _GP.base / 'actor_obj_map.json'

# SCUMM verb number used as detection signal. Verb 80 IS the SC_002
# give-fallback convention — defining a verb-80 handler means the author
# expects classOfIs(obj, person) to be true for that object.
VERB_GIVE_FALLBACK = 80

# SCUMM polarity-set form of class 5 (= person). 5 | 0x80 = 133.
# Bare class 5 (no high bit) = CLEAR person, which we deliberately do
# NOT treat as a person signal.
CLASS_PERSON_SET = 133

ACTOR_ID_MAX = 12  # MI1 EGA has 12 actor slots; ids 1..12 are actors.


def scan_room_scripts(rooms_dir: Path):
    """Walk every room's scripts.json + objects.json.

    Returns a tuple of:
      verbs_by_obj : {obj_id: set[verb_id]}
      name_by_obj  : {obj_id: first non-empty name encountered}
      first_room_by_obj : {obj_id: first room_id that mentions it in
                           object_scripts}
    """
    verbs_by_obj: Dict[int, Set[int]] = {}
    name_by_obj: Dict[int, str] = {}
    first_room_by_obj: Dict[int, int] = {}

    # Only audit room dirs that belong to an enabled cart (game.json
    # carts[]) — the rooms/ tree can hold extra converted dirs (e.g. the
    # cart2 trial set) whose person classes are cart2-era work.
    cart_dirs = {r['dir'] for c in _GP.manifest()['carts'] for r in c['rooms']}

    for scripts_path in sorted(rooms_dir.glob("room_*/scripts.json")):
        room_dir = scripts_path.parent
        if room_dir.name not in cart_dirs:
            continue
        objects_path = room_dir / "objects.json"
        try:
            scripts = json.loads(scripts_path.read_text())
        except Exception as exc:  # pragma: no cover — malformed JSON
            print(f"WARN: skip {scripts_path}: {exc}", file=sys.stderr)
            continue
        objects = []
        if objects_path.exists():
            try:
                objects = json.loads(objects_path.read_text())
            except Exception as exc:  # pragma: no cover
                print(f"WARN: skip {objects_path}: {exc}", file=sys.stderr)

        # room_NNN_<slug>  →  NNN
        try:
            room_id = int(room_dir.name.split("_")[1])
        except (IndexError, ValueError):
            continue

        for entry in scripts.get("object_scripts", []):
            oid = entry.get("obj_id")
            verb = entry.get("verb")
            if oid is None or verb is None:
                continue
            verbs_by_obj.setdefault(oid, set()).add(verb)
            first_room_by_obj.setdefault(oid, room_id)

        for obj in objects:
            oid = obj.get("id")
            name = (obj.get("name") or "").strip()
            if oid is not None and name and oid not in name_by_obj:
                name_by_obj[oid] = name

    return verbs_by_obj, name_by_obj, first_room_by_obj


def _ir_path_to_room(path: Path) -> Optional[int]:
    """Map an IR path like .../rooms/LF_031/LS_203.json → 31.

    Returns None for global scripts or any path that doesn't match the
    LF_NNN convention.
    """
    for part in path.parts:
        if part.startswith("LF_") and len(part) >= 4:
            try:
                return int(part[3:])
            except ValueError:
                return None
    return None


def scan_ir_setclass_persons(ir_dir: Path):
    """Walk every IR script for `set_class(obj, [..., 133, ...])`.

    Returns:
      persons        : {obj_id: [(ir_path, classes, room_id_or_None), ...]}
      var_target_warns : list[(ir_path, classes)] for non-literal obj refs
                         that mention class 133 (so the user knows they
                         exist but can't be resolved statically).
    """
    persons: Dict[int, List[Tuple[str, List[int], Optional[int]]]] = {}
    var_target_warns: List[Tuple[str, List[int]]] = []

    for ir_path in sorted(ir_dir.rglob("*.json")):
        # IR for sounds / sid_downmix isn't bytecode and has no
        # set_class instructions — skip to keep the scan fast.
        s = str(ir_path)
        if "/sounds/" in s or "/sid_downmix/" in s:
            continue
        try:
            doc = json.loads(ir_path.read_text())
        except Exception:
            continue
        if not isinstance(doc, dict):
            continue
        room_id = _ir_path_to_room(ir_path)
        for op in doc.get("instructions", []):
            if not isinstance(op, dict) or op.get("op") != "set_class":
                continue
            classes = op.get("classes") or []
            if CLASS_PERSON_SET not in classes:
                continue
            obj = op.get("obj") or {}
            rel = str(ir_path.relative_to(ir_dir.parent))
            if obj.get("type") == "literal":
                oid = obj.get("value")
                if isinstance(oid, int):
                    persons.setdefault(oid, []).append((rel, classes, room_id))
            else:
                var_target_warns.append((rel, classes))

    return persons, var_target_warns


def scan_reader_setclass_persons(include_oc: bool = False):
    """scan_ir_setclass_persons on the original scripts through the dialect
    reader (every game; MI1 too since plan_vanilla_and_recipes.md M2,
    2026-11-16).  Global and room scripts, the corpus the IR covered;
    `include_oc` adds the object verb scripts the IR never had."""
    from scumm_reader import iter_all_scripts
    persons: Dict[int, List[Tuple[str, List[int], Optional[int]]]] = {}
    var_target_warns: List[Tuple[str, List[int]]] = []
    seen = set()
    for kind, key, insts in iter_all_scripts():
        if kind == 'SC':
            rel, room_id = f"global/SC_{key[0]:03d}", None
        elif kind == 'ROOM':
            rel, room_id = f"rooms/LF_{key[0]:03d}/{key[1]}", key[0]
        elif include_oc:
            rel, room_id = f"objects/LF_{key[0]:03d}/{key[1]}@{key[2]}", key[0]
        else:
            continue
        if rel in seen:                 # the same script on another disk
            continue
        seen.add(rel)
        for ins in insts:
            if ins.get("type") != "set_class":
                continue
            classes = [c.get("value") for c in ins.get("classes") or []
                       if isinstance(c, dict) and c.get("type") == "literal"]
            if CLASS_PERSON_SET not in classes:
                continue
            obj = ins.get("obj") or {}
            if obj.get("type") == "literal" and isinstance(obj.get("value"), int):
                persons.setdefault(obj["value"], []).append((rel, classes, room_id))
            else:
                var_target_warns.append((rel, classes))
    return persons, var_target_warns


def load_obj_defs(path: Path):
    raw = json.loads(path.read_text())
    if not isinstance(raw, list):
        raise SystemExit(f"{path} must be a JSON array")
    by_id: Dict[int, dict] = {}
    for entry in raw:
        if isinstance(entry, dict) and isinstance(entry.get("id"), int):
            by_id[entry["id"]] = entry
    return raw, by_id


def load_actor_person_ids(path: Path) -> set:
    """obj_ids that actor_obj_map.json already flags "person".

    An ACTOR that scripts address by its actor number (room 021's monkey is
    obj_id 2) cannot go in object_defs.json: every entry there with
    id < MAX_OBJECTS feeds compute_save_map_hash, so adding one rejects every
    existing savegame.  Its classes ride on the actor_obj_map row instead and
    build_class_table.py applies them, so those ids are satisfied, not missing.
    """
    if not path.exists():
        return set()
    try:
        rows = json.loads(path.read_text())
    except Exception as exc:                      # noqa: BLE001
        print(f"WARN: skip {path}: {exc}", file=sys.stderr)
        return set()
    out = set()
    for entries in (rows or {}).values():
        for entry in entries or []:
            if isinstance(entry, dict) and "person" in (entry.get("flags") or []):
                if isinstance(entry.get("obj_id"), int):
                    out.add(entry["obj_id"])
    return out


def find_missing(verbs_by_obj, name_by_obj, first_room_by_obj,
                 setclass_persons, defs_by_id, actor_person_ids=frozenset()):
    """Return the additions / flag-fixes implied by the heuristics.

    Each result is a tuple (oid, action, reason, proposed_entry_or_flags).
      action in {"add", "add_flag"}
      reason: short human string explaining why
    """
    proposals = []
    for oid in sorted(set(verbs_by_obj) | set(setclass_persons)):
        verbs = verbs_by_obj.get(oid, set())
        is_person = (
            VERB_GIVE_FALLBACK in verbs or oid in setclass_persons
        )
        if not is_person:
            continue

        # Already satisfied by an actor_obj_map "person" row (see
        # load_actor_person_ids) — the class ships, just not from here.
        if oid in actor_person_ids:
            continue

        wanted_flags = ["person"]

        # Build a reason string distinct enough to triage in the report.
        reasons = []
        if VERB_GIVE_FALLBACK in verbs:
            reasons.append("verb 80 handler")
        if oid in setclass_persons:
            sites = setclass_persons[oid]
            reasons.append(f"set_class(_, 133) in {len(sites)} site(s)")
        reason = "; ".join(reasons)

        existing = defs_by_id.get(oid)
        if existing is None:
            # Hub carts reuse a compact id between objects on different carts,
            # and the converted scripts carry it: find the one in this room.
            room = first_room_by_obj.get(oid)
            same = [d for d in defs_by_id.values()
                    if oid in (d.get("id_by_cart") or {}).values()]
            existing = next((d for d in same if d.get("initial_room") == room),
                            same[0] if same else None)
        if existing is None:
            # Prefer the room recorded in object_scripts; if the obj only
            # appears in IR set_class sites (room not yet converted), fall
            # back to the IR path's LF_NNN room number.
            room = first_room_by_obj.get(oid)
            if room is None:
                for _path, _cls, ir_room in setclass_persons.get(oid, []):
                    if ir_room is not None:
                        room = ir_room
                        break
            entry = {
                "id": oid,
                "name": name_by_obj.get(oid, f"obj_{oid}"),
                "flags": wanted_flags,
                "initial_room": room or 0,
            }
            proposals.append((oid, "add", reason, entry))
        else:
            cur = set(existing.get("flags") or [])
            missing = [f for f in wanted_flags if f not in cur]
            if missing:
                proposals.append((oid, "add_flag", reason, missing))
    return proposals


def insert_in_id_order(defs: list, entry: dict) -> int:
    """Insert `entry` into `defs` keeping the leading id-sorted run.

    Mirrors the logic used to land prisoner / fettucini brothers manually
    so the file stays readable: walk forward until we see an id greater
    than ours, insert there.
    """
    new_id = entry["id"]
    for i, o in enumerate(defs):
        if isinstance(o, dict) and o.get("id", -1) > new_id:
            defs.insert(i, entry)
            return i
    defs.append(entry)
    return len(defs) - 1


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rooms-dir", type=Path, default=DEFAULT_ROOMS_DIR)
    ap.add_argument("--ir-dir", type=Path, default=DEFAULT_IR_DIR,
                    help="scan this descumm IR tree for set_class instead of "
                         "the original scripts (MI1 legacy, for comparison)")
    ap.add_argument("--obj-defs", type=Path, default=DEFAULT_OBJ_DEFS)
    ap.add_argument("--actor-obj-map", type=Path, default=DEFAULT_ACTOR_OBJ_MAP,
                    help="actor_obj_map.json; rows flagged \"person\" there "
                         "satisfy the requirement for that obj_id (used for "
                         "actors addressed by their actor number, which cannot "
                         "go in object_defs.json without changing the save-map "
                         "hash).")
    ap.add_argument("--write", action="store_true",
                    help="patch object_defs.json in place")
    ap.add_argument("--check", action="store_true",
                    help="silent except for one-line summary; exits 1 if "
                         "anything is missing (for Makefile / CI)")
    ap.add_argument("--include-actor-ids", action="store_true",
                    help="by default, --write skips proposals whose id falls "
                         "in the actor-slot range (1..12) since those usually "
                         "represent live actor slots, not click hotspots. "
                         "Pass this flag to include them anyway. Dry-run "
                         "always shows them with a NOTE.")
    args = ap.parse_args()

    if args.write and args.check:
        ap.error("--write and --check are mutually exclusive")

    verbs_by_obj, name_by_obj, first_room_by_obj = scan_room_scripts(args.rooms_dir)
    if args.ir_dir is not None:
        setclass_persons, var_warns = scan_ir_setclass_persons(args.ir_dir)
    else:
        setclass_persons, var_warns = scan_reader_setclass_persons()
    defs_list, defs_by_id = load_obj_defs(args.obj_defs)
    actor_person_ids = load_actor_person_ids(args.actor_obj_map)
    proposals = find_missing(verbs_by_obj, name_by_obj, first_room_by_obj,
                             setclass_persons, defs_by_id, actor_person_ids)

    # Split into adds / flag fixes for nicer reporting.
    adds = [p for p in proposals if p[1] == "add"]
    flag_fixes = [p for p in proposals if p[1] == "add_flag"]

    # The actor-id-range entries are intentionally skipped by --write
    # (they refer to actor slots, not click hotspots) so the gate must
    # not count them either. Dry-run still surfaces them as info.
    def is_actionable(p):
        oid = p[0]
        if p[1] != "add":
            return True
        if (1 <= oid <= ACTOR_ID_MAX) and not args.include_actor_ids:
            return False
        return True

    actionable = [p for p in proposals if is_actionable(p)]
    actionable_adds = [p for p in actionable if p[1] == "add"]
    actionable_fixes = [p for p in actionable if p[1] == "add_flag"]

    if args.check:
        n = len(actionable)
        if n == 0:
            print("audit_person_classes: OK — no missing person flags.")
            return 0
        print(f"audit_person_classes: {len(actionable_adds)} missing entries, "
              f"{len(actionable_fixes)} flag fixes needed. "
              f"Run `python3 tools/checks/audit_person_classes.py` for detail.",
              file=sys.stderr)
        return 1

    # Pretty-print whether we're patching or just dry-running.
    if not args.write:
        print("# Dry run — pass --write to patch object_defs.json in place.")
        print()

    if adds:
        print(f"# {len(adds)} new entr{'y' if len(adds)==1 else 'ies'} to add:")
        for oid, _, reason, entry in adds:
            actor_note = ""
            if 1 <= oid <= ACTOR_ID_MAX:
                actor_note = ("  (NOTE: id is in actor-slot range 1..12 — "
                              "verify this is a real hotspot, not just an actor)")
            print(f"#   id={oid}  via {reason}{actor_note}")
            print(json.dumps(entry, indent=2))
        print()

    if flag_fixes:
        print(f"# {len(flag_fixes)} existing entr"
              f"{'y' if len(flag_fixes)==1 else 'ies'} missing flags:")
        for oid, _, reason, missing in flag_fixes:
            existing = defs_by_id[oid]
            cur = list(existing.get("flags") or [])
            print(f"#   id={oid} ({existing.get('name','?')}): "
                  f"add {missing} (current flags: {cur}; reason: {reason})")
        print()

    if var_warns:
        print(f"# {len(var_warns)} set_class(var-obj, [..., 133, ...]) site(s) "
              f"could not be statically resolved — review manually:")
        for path, classes in var_warns[:10]:
            print(f"#   {path}  classes={classes}")
        if len(var_warns) > 10:
            print(f"#   ... and {len(var_warns) - 10} more")
        print()

    if not adds and not flag_fixes:
        print("# OK — no missing person flags.")
        return 0
    # Dry-run with only actor-id-range proposals → informational, not an error.
    if not args.write and not actionable:
        print("# Above proposals are all actor-id-range only — informational; "
              "the gate would still pass.")
        return 0

    if args.write:
        skipped_actor = 0
        for oid, _, reason, entry in adds:
            if (1 <= oid <= ACTOR_ID_MAX) and not args.include_actor_ids:
                skipped_actor += 1
                continue
            insert_in_id_order(defs_list, entry)
            defs_by_id[oid] = entry
        for oid, _, reason, missing in flag_fixes:
            entry = defs_by_id[oid]
            flags = list(entry.get("flags") or [])
            for f in missing:
                if f not in flags:
                    flags.append(f)
            entry["flags"] = flags
        args.obj_defs.write_text(json.dumps(defs_list, indent=2) + "\n")
        kept = len(adds) - skipped_actor
        msg = (f"# Wrote {args.obj_defs} "
               f"({kept} added, {len(flag_fixes)} amended")
        if skipped_actor:
            msg += (f", {skipped_actor} actor-id-range skipped — "
                    f"pass --include-actor-ids to add them")
        print(msg + ").")
        return 0

    return 1  # dry-run with proposals → non-zero so Makefile catches it


if __name__ == "__main__":
    sys.exit(main())
