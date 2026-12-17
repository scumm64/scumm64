"""ScriptConverter class, message ID adjustment, and variable utilities.

Shared infrastructure used by both convert_oc.py and convert_ls.py.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import json
import re
from pathlib import Path
from typing import List, Dict, Tuple, Optional, Any

from .opcodes import *
from scumm2mi64 import game_config as _game_config
from sid_release import fade_nibble     # game_config puts tools/ on the path

# Non-stateful objects with SCUMM id < MAX_OBJECTS are remapped to POOL ids
# (POOL_BASE + scumm_id) by tools/convert/gen_object_defs_wholegame.py.  Keep this in
# sync with that tool's POOL_BASE.  The comparison handlers (ls.py / oc.py) use
# it to suppress the object-id remap of a comparison RHS that would land in the
# pool: such a value is (empirically, whole-game) never a real object compare —
# it is a verb/key/case/room/timer/counter constant that merely COLLIDES
# numerically with a non-stateful object id.
# Per game (limits.pool_base): MI1's 40000 reads as NEGATIVE in a signed SCUMM
# compare, which MI2's SC_2 `if (Local[1] <= 12)` ("is it an actor?") takes for
# an actor.  Must stay under $4000 + clear of bit 14 (game_change_room.s) or be
# MI1's value.
POOL_BASE = _game_config.pool_base()


class ScriptConverter:
    # Rooms over 255 messages (limits.room_msg_wide): every message opcode gets
    # an OP_MSGHI prefix, hi 0 included, because object handlers are rebased by
    # adjust_message_ids after conversion, when a new prefix would move jumps.
    wide_msg = False
    # {pool id: raw SCUMM id} for the pool objects of the room being converted
    # that its own scripts may hold under either number in a variable
    # (opcodes._emit_obj_match).  Set by convert_scripts.py; empty for
    # global-script units.
    raw_class_ids = {}

    def __init__(self, x_scale: float = 1.0, y_scale: float = 1.0, rooms_dir: Optional[Path] = None,
                 id_map: Optional[Dict[int, int]] = None,
                 script_offsets: Optional[Dict[int, int]] = None,
                 called_scripts: Optional[set] = None,
                 class_bit_map: Optional[Dict[Tuple[int, int], Tuple[int, int]]] = None,
                 global_script_set: Optional[set] = None,
                 known_local_scripts: Optional[set] = None,
                 local_prologue_counts: Optional[Dict[int, int]] = None,
                 script_num_remap: Optional[Dict[int, int]] = None,
                 var_class_candidates: Optional[Dict[int, list]] = None):
        self.x_scale = x_scale
        self.y_scale = y_scale
        self.rooms_dir = rooms_dir  # For object walk position lookups
        self.id_map = id_map or {}  # SCUMM ID -> SCUMM64 ID remapping
        self.script_offsets = script_offsets or {}  # script_num -> bytecode_offset
        self.called_scripts = called_scripts or set()  # set of script nums called via startScript
        self.class_bit_map = class_bit_map or {}  # (obj_id, class_id) -> (global_idx, bit_num)
        self.global_script_set = global_script_set or set()  # set of global script nums available in ROM
        self.known_local_scripts = known_local_scripts or set()  # LS nums that will be converted (for forward refs)
        # Room-local prologue sizes: {ls_num: N} — the callee's prologue
        # copies Global[20..20+N-1] → Local[0..N-1]. Callers use this to
        # zero-fill unpassed arg slots (SCUMM semantics: unpassed args
        # read as 0; a short-staged site would otherwise leak the
        # previous caller's stale Global[2x]). Sized by
        # convert_scripts.py's pre-scan; empty for global-script units.
        self.local_prologue_counts = local_prologue_counts or {}
        # Script-number remap applied to every literal startScript/stopScript
        # target: {old_num: new_num}.  Populated from the per-game patch
        # config's "global_script_adopt" list, which hoists a room-local
        # script (LS_2xx) into the global-script blob under a free global
        # number so the room's bundle fits the 16KB cap.  Because the VM
        # routes purely on the number (>=200 -> room LS table, <200 ->
        # global index), renumbering is all that is needed — no engine
        # change.  Empty for every room that adopts nothing.
        self.script_num_remap = script_num_remap or {}
        # {base_class: [scumm_obj_id, ...]} — the objects THIS ROOM tests with
        # each class (script_scan.scan_room_class_tests).  A setClass whose
        # object is a variable has no single packed-bit slot, so it used to be
        # dropped; these are the only objects such a write can be observed on,
        # so the converter emits one conditional bit write per candidate.  See
        # opcodes.emit_var_class_bit_write.  Empty for global-script units.
        self.var_class_candidates = var_class_candidates or {}
        # Forward reference fixups: (local_bytecode_pos, script_num) — offset word at pos needs patching
        self.startscript_fixups: List[Tuple[int, int]] = []
        self.messages: List[str] = []
        self.bytecode: List[int] = []
        self.labels: Dict[int, int] = {}  # SCUMM offset -> SCUMM64 offset
        self.fixups: List[Tuple[int, int]] = []  # (bytecode_pos, target_scumm_offset)
        self.object_scripts: List[Dict] = []
        self.disasm: List[str] = []  # Human-readable disassembly annotations
        self.current_scumm_offset = 0
        self.colliding_opcode_sizes: Dict[int, int] = {}
        # (removed) actor_positions — a build-time cache of the last literal
        # putActor per actor.  Its only consumer was the old walkActorToActor
        # handler, which resolved the walk target at BUILD time; that now
        # resolves at runtime through OP_WALKOBJ (see ls.py), so the cache was
        # dead and, being a static snapshot of a position scripts move at
        # runtime, misleading to anyone who revived it.
        self.dialogue_jz_positions: List[int] = []  # Used by adjust_jump_offsets
        # Jump operands an emitter back-patched itself (no entry in
        # self.fixups, because the landing site is synthetic and has no
        # SCUMM offset).  adjust_jump_offsets must rebase these too, or a
        # local script appended at a non-zero base jumps into hyperspace.
        self.self_resolved_jumps: List[int] = []
        self._obj_walk_cache: Dict[int, Tuple[int, int]] = {}  # obj_id → (scumm_x, y)
        self.is_called_script = False
        self.is_verb_script = False
        self.fullscreen = False
        # True when this script touches Local[7+]: it starts with OP_LOCALS
        # and the VM holds Local[7..MAX_LOCAL] in a per-slot frame.  Bound per
        # script by the build (scumm2mi64/high_locals.begin_script).
        self.has_frame = False
        self.entry_hint: Optional[int] = None
        self.first_stop_offset: Optional[int] = None
        self.init_states: List[Tuple[int, int]] = []
        self._known_room_ids: Optional[set] = None  # lazy-populated from rooms_dir
        # Script number being converted (global-script num from
        # build_global_scripts.py, or LS num from convert_scripts.py).
        # Used for generic bookkeeping (high-local pool keying, prologue
        # sizing) — NOT for game-specific special-casing; game hacks
        # belong in regenerate_scripts.sh / data/<game>/patches.json.
        # None when unset.
        self.script_num: Optional[int] = None

    def known_room_ids(self) -> set:
        """Set of SCUMM64-converted room IDs, derived from `data/rooms/room_NNN_*/`
        directory names plus any `aliases` declared in each room's `room.json`.
        Used to suppress emission of `load_room(N)` for rooms that don't exist
        in SCUMM64 — in particular SCUMM scratch rooms like room 111 in MI1 whose
        bundle would otherwise be loaded as garbage.

        Aliases enable metaroom support: the original game's `pseudoRoom`
        opcodes declare pseudo-rooms 201..220 -> host room 58 (the forest), so
        `loadRoomWithEgo(..., room=212)` must emit `OP_LDROOM 212` rather than
        being dropped; it resolves at runtime via the room_table entry cloned
        by build_crt.py. The alias ids come from data/pseudorooms.json
        (derived by tools/unpack/extract_pseudorooms.py — see that file) plus any
        manual `aliases` array in a room.json.

        Cached after first call."""
        if self._known_room_ids is not None:
            return self._known_room_ids
        ids: set = set()
        # Derived pseudoRoom aliases (the SCUMM `_resourceMapper` table). These
        # are valid LDROOM targets even though they have no room dir of their
        # own. Independent of rooms_dir so global-script conversion sees them.
        import sys as _sys
        _sys.path.insert(0, str(TOOLS))
        from game_paths import GamePaths as _GamePaths
        pseudorooms = _GamePaths().pseudorooms
        if pseudorooms.exists():
            try:
                with open(pseudorooms) as f:
                    for host, aliases in json.load(f).items():
                        ids.add(int(host))
                        ids.update(int(a) for a in aliases)
            except (json.JSONDecodeError, ValueError, TypeError, OSError):
                pass
        if self.rooms_dir and self.rooms_dir.exists():
            for room_path in self.rooms_dir.iterdir():
                if not room_path.is_dir():
                    continue
                name = room_path.name
                if not name.startswith('room_'):
                    continue
                # Directory names look like `room_NNN_description`.
                parts = name.split('_')
                if len(parts) < 2:
                    continue
                try:
                    ids.add(int(parts[1]))
                except ValueError:
                    continue
                room_json = room_path / 'room.json'
                if room_json.exists():
                    try:
                        with open(room_json) as f:
                            room_meta = json.load(f)
                        for alias in room_meta.get('aliases', []) or []:
                            ids.add(int(alias))
                    except (json.JSONDecodeError, ValueError, TypeError):
                        pass
        self._known_room_ids = ids
        return ids

    def lookup_object_walk_pos(self, obj_id: int) -> Optional[Tuple[int, int]]:
        """Look up an object's walk position from rooms_dir objects.json files.
        Returns (scumm_x, y) or None if not found."""
        if obj_id in self._obj_walk_cache:
            return self._obj_walk_cache[obj_id]
        if not self.rooms_dir:
            return None
        for room_path in sorted(self.rooms_dir.iterdir()):
            obj_file = room_path / 'objects.json'
            if not obj_file.exists():
                continue
            with open(obj_file) as f:
                objects = json.load(f)
            for obj in objects:
                oid = obj.get('id', 0)
                self._obj_walk_cache[oid] = (obj.get('walk_x', 80), obj.get('walk_y', 80))
                if oid == obj_id:
                    return self._obj_walk_cache[oid]
        return None

    def remap_id(self, scumm_id: int) -> int:
        """Remap a SCUMM object ID to SCUMM64 ID if mapping exists."""
        return self.id_map.get(scumm_id, scumm_id)

    def scale_x(self, x: int) -> int:
        """Scale X coordinate for room width conversion.

        SCUMM walk/putActor X is signed 16-bit; a negative target is the
        "walk off the left edge" idiom (e.g. -25 = 65511). Sign-extend before
        scaling, then clamp to >=0: SCUMM64 has no negative room coordinates and
        the walkbox pipeline can't route to a negative X, so "walk off-left"
        becomes "walk to the left edge" (x=0) — same gameplay (loop exits at
        x<threshold and the actor is typically removed right after). Without
        the sign-extend, the negative flips to a large positive and the actor
        walks the wrong way (room-83 Stan end-of-Part-1 hang).
        """
        if isinstance(x, int) and x >= 0x8000:
            x -= 0x10000
        scaled = int(x * self.x_scale)
        return 0 if scaled < 0 else scaled

    def scale_y(self, y: int) -> int:
        """Scale Y coordinate if needed."""
        return int(y * self.y_scale)

    def add_raw_message(self, text: str) -> int:
        """A message stored as-is: no build-time wrap or page widening
        (a template's expanded length is only known at run time, and the
        dynamic print path wraps then).  De-duplicated like add_message."""
        if '{getIntVar(' in text:
            raise ValueError(f"unresolved getInt token in message {text!r} "
                             f"(call util.resolve_getint)")
        flush_int_stores(self)
        for i, msg in enumerate(self.messages):
            if msg == text:
                return i
        self.messages.append(text)
        return len(self.messages) - 1

    def add_print_message(self, text: str) -> int:
        """add_message for a print line: global number escapes are copied
        into int_scratch first (snapshot_print_globals)."""
        return self.add_message(snapshot_print_globals(self, text))

    def add_message(self, text: str) -> int:
        """Add message to table and return its index."""
        if '{getIntVar(' in text:
            raise ValueError(f"unresolved getInt token in message {text!r} "
                             f"(call util.resolve_getint)")
        flush_int_stores(self)
        text = collapse_layout_padding(text)
        cols = _game_config.text_prewrap_column()
        if cols is not None:
            text = wrap_message(text, cols)
        text = widen_overflowing_page(text, _game_config.text_wrap_column())
        # Check if message already exists
        for i, msg in enumerate(self.messages):
            if msg == text:
                return i
        msg_id = len(self.messages)
        self.messages.append(text)
        return msg_id

    def emit(self, *bytes_to_emit):
        """Emit bytes to bytecode."""
        for b in bytes_to_emit:
            if isinstance(b, int):
                if b == OP_STOP and self.first_stop_offset is None:
                    self.first_stop_offset = len(self.bytecode)
                self.bytecode.append(b & 0xFF)
            else:
                self.bytecode.extend(b)

    def emit_word(self, value: int):
        """Emit 16-bit little-endian value."""
        self.emit(value & 0xFF, (value >> 8) & 0xFF)

    def record_label(self, scumm_offset: int):
        """Record SCUMM offset -> SCUMM64 offset mapping."""
        self.labels[scumm_offset] = len(self.bytecode)

    def emit_jump_fixup(self, target_scumm_offset: int):
        """Emit placeholder for jump target, record fixup."""
        self.fixups.append((len(self.bytecode), target_scumm_offset))
        self.emit_word(0)  # Placeholder

    def resolve_fixups(self):
        """Resolve all jump target fixups.
        Uses fuzzy matching: if exact target not found, prefer nearby labels
        before/after target, and clamp out-of-range targets to script bounds.
        This handles SCUMM jumps that may land mid-instruction in disassembly.
        Remaining unresolved targets point to a STOP appended at the end.
        """
        # Append a STOP opcode as safety target for unresolved jumps
        stop_offset = len(self.bytecode)
        self.bytecode.append(OP_STOP)
        label_keys = sorted(self.labels.keys())
        min_label = label_keys[0] if label_keys else None
        max_label = label_keys[-1] if label_keys else None

        for pos, target_scumm in self.fixups:
            if target_scumm in self.labels:
                target_mi64 = self.labels[target_scumm]
            else:
                # First pass: closest label at or just before target (within 10 bytes)
                best_offset = -1
                for s_off in self.labels:
                    if s_off <= target_scumm and s_off > best_offset:
                        if target_scumm - s_off <= 10:
                            best_offset = s_off
                if best_offset >= 0:
                    target_mi64 = self.labels[best_offset]
                else:
                    # Second pass: closest label at or just after target (within 10 bytes)
                    best_after = None
                    for s_off in label_keys:
                        if s_off >= target_scumm and s_off - target_scumm <= 10:
                            best_after = s_off
                            break
                    if best_after is not None:
                        target_mi64 = self.labels[best_after]
                    # Out-of-range high jump: clamp to last instruction label.
                    # This is better than STOP for long SCUMM scripts where
                    # disassembler target decoding may drift in high byte.
                    elif max_label is not None and target_scumm > max_label:
                        print(f"Warning: OOR jump target {target_scumm:04X} → clamp {max_label:04X}")
                        target_mi64 = self.labels[max_label]
                    # Out-of-range low jump: clamp to first label.
                    elif min_label is not None and target_scumm < min_label:
                        print(f"Warning: OOR jump target {target_scumm:04X} → clamp {min_label:04X}")
                        target_mi64 = self.labels[min_label]
                    else:
                        print(f"Warning: Unresolved jump target {target_scumm:04X} → STOP")
                        target_mi64 = stop_offset
            self.bytecode[pos] = target_mi64 & 0xFF
            self.bytecode[pos + 1] = (target_mi64 >> 8) & 0xFF

    def adjust_jump_offsets(self, base_offset: int):
        """Add base_offset to all resolved jump targets.
        Call after resolve_fixups() when appending bytecode at a non-zero position."""
        for pos, _ in self.fixups:
            target = self.bytecode[pos] | (self.bytecode[pos + 1] << 8)
            target += base_offset
            self.bytecode[pos] = target & 0xFF
            self.bytecode[pos + 1] = (target >> 8) & 0xFF
        # Dialogue JZ targets are resolved within local script; adjust them too.
        for pos in list(self.dialogue_jz_positions) + list(self.self_resolved_jumps):
            target = self.bytecode[pos] | (self.bytecode[pos + 1] << 8)
            target += base_offset
            self.bytecode[pos] = target & 0xFF
            self.bytecode[pos + 1] = (target >> 8) & 0xFF


    def annotate(self, mi64_offset: int, text: str):
        """Record a disassembly annotation at the given MI64 bytecode offset."""
        self.disasm.append(f"[{mi64_offset:3d}] {text}")

    def _emit_word_value(self, val: int):
        """Emit LDI with a 16-bit value (handles negatives via two's complement)."""
        val16 = val & 0xFFFF
        self.emit(OP_LDI, val16 & 0xFF, (val16 >> 8) & 0xFF)


# Opcode size table: maps opcode byte → instruction size in bytes.
# Opcodes with variable encoding (SCUMM bit flags in high bits) use
# the same size regardless of flags, so both base and |0x80 are listed.
# Opcodes not in this table fall through to size 1 (single-byte opcodes).
OPCODE_SIZES = {
    # --- Opcodes containing message IDs (handled specially below) ---
    # OP_PRINTEGO_SCUMM (0xD8): 2 bytes, msg at [1]
    # OP_PRINT_BASE (0x14): 3 bytes, msg at [2]
    # OP_DIALOGUE_ADD (0xB1): 3 bytes, msg at [2]
    # OP_SETOBJNAME (0x46): 4 bytes, msg at [3]

    # --- Control flow ---
    OP_JZ: 3,                  # 0x03 off_lo off_hi
    OP_JNZ: 3,                 # 0x04 off_lo off_hi
    OP_JMP: 3,                 # 0x18 off_lo off_hi
    OP_CALL: 4,                # 0x2A off_lo off_hi script_num
    0x63: 4,                   # OP_CALL_BG: same layout as OP_CALL (startScriptQuick/F)
    0xAA: 4,                   # OP_CALL_REC: recursive (no duplicate-kill), same layout
    0xE3: 4,                   # OP_CALL_BG_REC: recursive + freeze-proof, same layout

    # --- Variables ---
    OP_STL: 2,                 # 0x06 local_idx
    OP_LDG: 2,                 # 0x0A var_idx
    OP_LDL: 2,                 # 0x0B local_idx
    OP_LDI: 3,                 # 0x10 val_lo val_hi
    OP_STG: 2,                 # 0x15 var_idx
    OP_RAND: 3,                # 0x16 max_lo max_hi
    0x96: 1,                   # OP_RAND_V — getRandomNumber, max popped from eval stack
                               # (no immediate operand; ScummVM v5 PARAM_1=var form)
    OP_MOD: 1,                 # 0x1F (pop a,b; push b%a)
    OP_XSCALE: 1,              # 0x08 (pop SCUMM x; push SCUMM64 x)
    OP_BAND: 1,                # 0x01 (pop a,b; push a&b bitwise)
    OP_BOR: 1,                 # 0x02 (pop a,b; push a|b bitwise)
    OP_INCG: 2,                # 0x17 var_idx
    OP_DECG: 2,                # 0x19 var_idx
    OP_MSGHI: 2,               # 0x53 hi — msg-id high-byte prefix (SC_056)
    OP_GETACTFACING: 2,        # 0x45 actor_id
    OP_GETACTFACING_V: 3,      # 0xC5 var_lo var_hi (actor via Global[idx])
    OP_WALKDIST: 2,            # 0x47 dist (walkActorToActor prefix to WALKOBJ)

    # --- Object state ---
    OP_SETSTATE: 4,            # 0x07 obj_lo obj_hi state
    OP_DRAW_OBJECT: 6,         # 0x05 obj_lo obj_hi x_lo x_hi y
    OP_GETSTATE: 3,            # 0x0F obj_lo obj_hi
    OP_LDROOM: 6,              # 0x30 room_id spawn_x(2) spawn_y(2)
    OP_SET_EGO_WALKTO: 5,      # 0x2F walk_x(2) walk_y(2)
    OP_GETOWN: 2,              # 0x31 obj_id
    OP_SETOWN: 3,              # 0x32 obj_id owner
    OP_PICKUP: 2,              # 0x33 obj_id

    # --- Actor opcodes (base + |0x80/0x40/0x20 var variants).
    # Var-flagged byte params read 2 bytes (var_idx_lo + ignored high) via
    # vm_fetch_byte_param; word params are always 2 bytes regardless of the
    # var flag. So the ACTOR byte grows 1→2 when bit 7 is set; word params
    # keep size regardless of their var bit. Collisions with DELAY/WAIT/
    # NEG/GETOWN/etc. are excluded by the VM dispatcher's `&& CACHED_OP !=`
    # guards — any opcode masked in that exclusion list is unreachable via
    # this base and omitted here.
    OP_FACEACTOR_BASE: 4,      # 0x09 actor target_lo target_hi
    0x49: 4,                   # FACEACTOR | 0x40 (var target, literal actor)
    0x89: 5,                   # FACEACTOR | 0x80 (var actor): 2-byte actor idx
    0xC9: 5,                   # FACEACTOR | 0xC0 (var actor + var target)

    OP_PUTACT_BASE: 6,         # 0x0E actor(1) x(2) y(2)
    0x4E: 6,                   # PUTACT | 0x40 (var x): literal actor
    0x6E: 6,                   # PUTACT | 0x60 (var x + var y): literal actor
    0x8E: 7,                   # PUTACT | 0x80 (var actor): 2-byte actor idx
    0xCE: 7,                   # PUTACT | 0xC0 (var actor + var x)
    0xEE: 7,                   # PUTACT | 0xE0 (var actor + var x + var y)

    OP_ANIMCOSTUME_BASE: 3,    # 0x11 actor(1) anim(1)
    0x51: 4,                   # ANIMCOSTUME | 0x40 (var anim): actor(1) + anim_var(2)
    0x91: 4,                   # ANIMCOSTUME | 0x80 (var actor): actor_var(2) + anim(1)
    0xD1: 5,                   # ANIMCOSTUME | 0xC0 (var actor + var anim)

    OP_WALKOBJ_BASE: 4,        # 0x36 actor obj_lo obj_hi (word obj param is always 2 bytes)
    0x76: 4,                   # WALKOBJ | 0x40 (var obj): word obj stays 2 bytes
    0xB6: 5,                   # WALKOBJ | 0x80 (var actor): 2-byte actor + 2-byte obj
    0xF6: 5,                   # WALKOBJ | 0xC0 (var actor + var obj): 2+2 = 4 data bytes

    # walkActorTo base (0x1E) is now unambiguous (DIV moved to 0x1A).
    # Reserved collisions: 0x5E = OP_GETACTROOM and 0x7E = OP_STR_GETCHAR
    # are exactly WALKTO|0x40 and WALKTO|0x60, so BOTH literal-actor +
    # var-x encodings are unreachable.  The converter (ls.py walk_actor_to)
    # escapes by promoting the ACTOR to a var instead (-> 0xDE / 0xFE).
    # 0x7E here is therefore STR_GETCHAR (1 byte), NOT a WALKTO variant —
    # sizing it as 6 desynced adjust_message_ids on every STR_GETCHAR.
    OP_WALKTO_BASE: 6,         # 0x1E actor(1) x(2) y(2)
    0x3E: 6,                   # WALKTO | 0x20 (var y only): literal actor
    0x7E: 1,                   # OP_STR_GETCHAR: pop offset, push str29_buf[offset]
    0x9E: 7,                   # WALKTO | 0x80 (var actor): 2-byte actor idx
    0xBE: 7,                   # WALKTO | 0xA0 (var actor + var y)
    0xDE: 7,                   # WALKTO | 0xC0 (var actor + var x)
    0xFE: 7,                   # WALKTO | 0xE0 (var actor + var x + var y)
    # Sound (M2): OP_SUB moved to 0x2C so $1C is unambiguously the sound
    # command. Both sound opcodes are EXACT bytes with a FIXED 4-byte size
    # (subop/flags carries the var-form bit, not the opcode) — the old
    # masked $9C var-form no longer exists.
    OP_SOUND_CMD: 4,           # 0x1C subop id_lo id_hi
    OP_SOUND_QUERY: 4,         # 0x3F flags id_lo id_hi (isSoundRunning)
    OP_SOUND_KLUDGE: 2,        # 0xBB n; pops n args
    OP_STR_COPY: 3,            # 0xBC dst src (string store)
    OP_LOADSTR_MSG: 2,         # 0xBD msg_id (template room message)

    # --- Timing ---
    OP_DELAY: 3,               # 0x2E lo hi

    # --- Cutscene/override ---
    OP_CUTSCENE: 1,            # 0x40 (no args)
    OP_BEGINOVERRIDE: 3,       # 0x58 addr_lo addr_hi

    # --- Camera ---
    OP_PANCAMERA: 3,           # 0x12 x_lo x_hi
    OP_SETCAMERA: 3,           # 0x38 x_lo x_hi
    OP_ROOMSCROLL: 5,          # 0x39 min_lo min_hi max_lo max_hi
    OP_FOLLOWCAM: 2,           # 0x3B actor_id
    OP_SETSCREEN: 3,           # 0x74 top bottom (truncated to u8)

    # --- Actor queries ---
    OP_GETACTX: 2,             # 0x43 actor_id
    OP_GETACTY: 2,             # 0x44 actor_id
    OP_GETACTX_V: 3,           # 0xC3 var_idx_lo var_idx_hi
    OP_GETACTY_V: 3,           # 0xC4 var_idx_lo var_idx_hi

    # --- Other multi-byte ---
    OP_VERBOP: 3,              # 0x3A verb slot
    OP_STARTOBJ: 4,            # 0x37 obj_lo obj_hi entry_lo entry_hi
    OP_STARTOBJ_V: 2,          # 0x6F arg_count (pops verb+obj+args from stack)
    OP_START_GLOBAL: 2,        # 0x2B script_num
    OP_START_SCRIPT_V: 1,      # 0x73 (pops 16-bit script_num from stack)
    OP_IS_SCRIPT_RUNNING_V: 1, # 0x77 (pops 16-bit script_num from stack)

    # --- isScriptRunning ---
    OP_IS_SCRIPT_RUNNING: 2,   # 0x41 script_num

    # --- Variable-ref object ops ---
    OP_SETSTATE_VAR: 2,        # 0x48 state
    OP_DRAW_OBJECT_V: 6,       # 0x54 pad pad x_lo x_hi y (pops obj from stack)
    OP_GETSTATE_VAR: 1,        # 0x4A (pops obj from stack)
    OP_SETOWN_VAR: 2,          # 0x4B owner
    OP_GETOWN_VAR: 1,          # 0x4C (pops obj from stack)
    OP_PICKUP_VAR: 1,          # 0x4D (pops obj from stack)

    # --- Verb dispatch ---
    OP_CHAIN_LOCAL: 3,         # 0x4F offset_lo offset_hi
    OP_CHAIN_GLOBAL: 2,        # 0x5A script_num
    OP_DO_SENTENCE: 1,         # 0x5B (no args, reads from globals)
    OP_DO_SENTENCE_ARGS: 6,    # 0x4E verb objA_lo objA_hi objB_lo objB_hi
    OP_SAVE_VERBS: 5,          # 0x9B sub a b c
    OP_ACTOR_CLASS: 2,         # 0x9C class byte (actor [+ class] popped)
    OP_GET_VERB_ENTRY: 1,      # 0x5D (pops obj+verb from stack)
    OP_GETACTROOM: 2,          # 0x5E actor_id
    OP_GETACTWALKBOX: 2,       # 0x61 actor_id
    OP_GETACTMOVING: 2,        # 0x75 actor_id
    OP_GETACTMOVING_V: 3,      # 0xF5 var_idx_lo var_idx_hi
    OP_GETDIST: 1,             # 0x5C (both args from stack)
    OP_PUTACTINROOM: 3,        # 0x5F actor room
    OP_PUTACTINROOM_V: 4,      # 0xDF var_idx_lo var_idx_hi room (var-actor variant)
    OP_PUTACTINROOM_LV: 4,     # 0x78 actor room_var_lo room_var_hi (var-room variant, lit actor)
    OP_PUTACTINROOM_VV: 5,     # 0x79 actor_var_lo actor_var_hi room_var_lo room_var_hi (var-var)
    # OP_LOADSTR_LIT (0x7B) is variable-size (3 + len); handled below
    # alongside OP_VERB_OPS / OP_WAIT — keep out of this table so the
    # final OPCODE_SIZES.get(op, 1) fallback never picks a wrong size.
    OP_LDBITVAR_V: 3,          # 0x7C bit_base_lo bit_base_hi (pop index)
    OP_STBITVAR_V: 3,          # 0x7D bit_base_lo bit_base_hi (pop index, value)
    OP_DIALOGUE_ADD_DYN: 1,    # 0xB4 (pops choice_id from eval stack;
                               # text taken from STRING_LOAD_BUF)
    OP_PRINT_DYN_VAR: 1,       # 0xB7 (pops actor_id; text from STRING_LOAD_BUF)
    OP_FINDOBJ: 4,             # 0x34 RETIRED (no VM handler; kept so a stale blob still scans)
    OP_FINDOBJ_V: 5,           # 0x72 x_var_idx(2) y_var_idx(2) (var coords)
    OP_ACTORFROMPOS_V: 5,      # 0x3C x_var_idx(2) y_var_idx(2) (var coords)
    OP_GETACTCOSTUME: 2,       # 0x56 actor_id
    OP_GETACTCOSTUME_V: 3,     # 0xD6 var_lo var_hi (actor via Global[idx])
    OP_SETBOXFLAGS: 3,         # 0x60 box_id flags
    OP_STOP_SCRIPT: 2,         # 0x62 script_id
    OP_DELAY_VAR: 1,           # 0x2D (pops delay from stack)

    # --- Indexed variable access ---
    OP_LDG_INDEXED: 2,         # 0x6D base_idx (was 0x63 — moved to avoid CALL_BG collision)
    OP_STG_INDEXED: 2,         # 0x64 base_idx
    OP_LDA_INDEXED: 3,         # 0x65 addr_lo addr_hi
    OP_LDL_INDEXED: 5,         # 0xA4 base ext_lo ext_hi ext_cnt
    OP_LOCALS: 1,              # 0xA7 (claim a Local[7+] frame)
    OP_STL_INDEXED: 5,         # 0xA5 base ext_lo ext_hi ext_cnt
    OP_STA_INDEXED: 3,         # 0x66 addr_lo addr_hi

    # --- Dialogue Phase 3: cursor/verb/text (all 1-byte) ---
    OP_CURSOR_ON: 1,           # 0x67
    OP_CURSOR_OFF: 1,          # 0x68
    OP_CURSOR_SOFT_ON: 1,      # 0x87 (VAR_CURSORSTATE++/VAR_USERPUT++) — moved off 0x6E (PUTACT var-form)
    OP_CURSOR_SOFT_OFF: 1,     # 0x88 (VAR_CURSORSTATE--/VAR_USERPUT--) — moved off 0x76 (WALKOBJ var-form)
    OP_VERB_OFF: 1,            # 0x69 (pops verb_id from stack)
    OP_CLEAR_TEXT: 1,          # 0x6A
    OP_VERB_SETNAME: 3,        # 0x6B verb_id msg_id
    OP_WALKSPEED: 3,           # 0x71 scumm_sx scumm_sy (ego walk speed)
    OP_PRINT_AT: 5,            # 0x42 col row color msg_id (in-bitmap label)
    # OP_VERB_OPS (0x7A) is variable-size by sub-op; handled below like OP_WAIT.
    OP_TEXT_SLOT: 2,           # 0xBA flags (pops [x y]; slot-0 text position)
    OP_GETINVCOUNT: 2,         # 0x35 actor ($FF = pop)
    OP_FINDINV: 3,             # 0x3D actor index ($FF = pop)
}

def verb_ops_size(bytecode, i) -> int:
    """Byte length of the OP_VERB_OPS at i: the sub-op's fixed size, or for
    VERB_TEXT_INLINE (7A 24 label len bytes[len]) 4 + len."""
    sub = bytecode[i + 1]
    if sub == VERB_TEXT_INLINE:
        return 4 + bytecode[i + 3]
    return VERB_OPS_SUB_SIZES.get(sub, 2)


# OP_VERB_OPS sub-op → byte count (including opcode byte and sub-op byte).
# Mirrors the VM dispatcher; the converter must keep this in lockstep
# per the OPCODE_SIZES invariant in CONTRIBUTING.md.
VERB_OPS_SUB_SIZES = {
    VERB_NEW:       2,  # 0x7A 0x09
    VERB_TEXT:      3,  # 0x7A 0x02 msg_id
    VERB_TEXT_NAMEVAR: 3,  # 0x7A 0x22 var
    VERB_COLOR:     3,  # 0x7A 0x03 color
    VERB_HICOLOR:   3,  # 0x7A 0x04 color
    VERB_SETXY:     4,  # 0x7A 0x05 x y
    VERB_SETXY_VAR: 4,  # 0x7A 0x25 x_var y_var
    VERB_ON:        2,  # 0x7A 0x06
    VERB_OFF_SUB:   2,  # 0x7A 0x07
    VERB_DIMCOLOR:  3,  # 0x7A 0x10 color
    VERB_DIM:       2,  # 0x7A 0x11
    VERB_KEY:       3,  # 0x7A 0x12 key
    VERB_CENTER:    2,  # 0x7A 0x13
    VERB_IMAGE:     4,  # 0x7A 0x01 obj_lo obj_hi
    VERB_IMAGE_VAR: 4,  # 0x7A 0x21 gid 0
}


# Message-carrying opcodes deliberately NOT in OPCODE_SIZES (adjust_message_ids
# rewrites their msg byte in dedicated branches); iter_ops needs their sizes.
MSG_OPCODE_SIZES = {
    OP_PRINTEGO_SCUMM: 2,      # 0xD8 msg_id
    OP_PRINT: 2,               # 0x50 msg_id
    OP_PRINT_BASE: 3,          # 0x14 actor msg_id
    OP_PRINT_BASE_VAR: 4,      # 0x94 var_lo var_hi msg_id
    OP_DIALOGUE_ADD: 3,        # 0xB1 choice_id msg_id
    OP_SETOBJNAME: 4,          # 0x46 obj_lo obj_hi msg_id
    OP_LOADSTR_MSG: 2,         # 0xBD msg_id
}


def iter_ops(bytecode, colliding_opcode_sizes=None):
    """Yield (offset, opcode) walking `bytecode` with the SAME advancing rules
    as adjust_message_ids (the OPCODE_SIZES invariant, CONTRIBUTING.md). Used by
    build-time analyses (e.g. tools/build/objimg_hide_mine.py) so there is exactly
    one size table. `colliding_opcode_sizes` maps byte OFFSET -> size (the
    per-room `_collision_sizes` from scripts.json) and, matching
    adjust_message_ids, applies only to opcodes with no dedicated branch."""
    i, n = 0, len(bytecode)
    while i < n:
        op = bytecode[i]
        yield i, op
        if op == OP_WAIT:                      # 0xAE sub_op [data]
            i += 3 if (i + 1 < n and bytecode[i + 1] == 0x00) else 2
        elif op == OP_LOADSTR_LIT:             # 0x7B slot len text[len]
            i += 3 + (bytecode[i + 2] if i + 2 < n else 0)
        elif op == OP_PRINT_GLYPH:             # 0xB8 flags len text[len]
            i += 3 + (bytecode[i + 2] if i + 2 < n else 0)
        elif op == OP_VERB_OPS:                # 0x7A sub_op [data]
            i += verb_ops_size(bytecode, i) if i + 1 < n else 2
        elif op in MSG_OPCODE_SIZES:
            i += MSG_OPCODE_SIZES[op]
        elif colliding_opcode_sizes and i in colliding_opcode_sizes:
            i += colliding_opcode_sizes[i]
        else:
            i += OPCODE_SIZES.get(op, 1)


def adjust_message_ids(bytecode: List[int], msg_base: int, colliding_opcode_sizes: Dict[int, int] = None):
    """Adjust message ID bytes in bytecode by adding msg_base offset.

    This is needed when appending object script bytecode after the entry script,
    because message IDs in the object script reference a per-script message table
    starting at 0, but after merging they need to reference the combined table.

    CRITICAL: Every multi-byte opcode MUST be listed here with its correct size.
    If an opcode is missing, adjust_message_ids desyncs (advances 1 byte instead
    of N), causing it to misidentify subsequent data bytes as opcodes. This
    corrupts message IDs in PRINT/DLG_ADD instructions that follow the desync.
    """
    if msg_base == 0:
        return

    i = 0
    hi_at = None        # the OP_MSGHI operand before this message opcode, if any
    while i < len(bytecode):
        if bytecode[i] == OP_MSGHI:
            hi_at = i + 1
        m = message_byte_offset(bytecode, i)
        if m is not None:
            if hi_at is None:
                bytecode[i + m] += msg_base
            else:       # wide room (ScriptConverter.wide_msg): rebase 16 bits
                v = bytecode[i + m] + (bytecode[hi_at] << 8) + msg_base
                bytecode[i + m], bytecode[hi_at] = v & 0xFF, (v >> 8) & 0xFF
                hi_at = None
        i += instruction_size(bytecode, i, colliding_opcode_sizes)


# OP_DIALOGUE_ADD's "remove this choice" sentinel (input-menu rooms,
# scumm2mi64/ls.py _room_input_menu; game/dlg_cmd.s MSG_REMOVE).
DLG_MSG_REMOVE = 0xF9
# OP_DIALOGUE_ADD with choice 0 marks the menu an INPUT MENU (emitted right
# after OP_DIALOGUE_BEGIN in an input-menu room; vm/vm_rom.c sets dlg_mode 2).
# No real ADD has choice 0.  Its msg byte is this sentinel, never rebased.
DLG_MSG_INPUT_MENU = 0xF8

# Message-id byte offset within the instruction, for the opcodes that carry one.
_MSG_BYTE_OFFSET = {
    OP_PRINTEGO_SCUMM: 1,   # 0xD8 msg_id
    OP_PRINT: 1,            # 0x50 msg_id (narrator/centered text)
    OP_PRINT_BASE: 2,       # 0x14 actor msg_id
    OP_PRINT_BASE_VAR: 3,   # 0x94 var_lo var_hi msg_id
    OP_PRINT_AT: 4,         # 0x42 col row color msg_id
    OP_DIALOGUE_ADD: 2,     # 0xB1 choice_id msg_id (legacy)
    OP_VERB_SETNAME: 2,     # 0x6B verb_id msg_id
    OP_SETOBJNAME: 3,       # 0x46 obj_lo obj_hi msg_id
    OP_LOADSTR_MSG: 1,      # 0xBD msg_id (template)
}
# Their fixed sizes win over OPCODE_SIZES and collision overrides.
_MSG_OPCODE_SIZE = {
    OP_PRINTEGO_SCUMM: 2, OP_PRINT: 2, OP_PRINT_BASE: 3, OP_PRINT_BASE_VAR: 4,
    OP_PRINT_AT: 5, OP_DIALOGUE_ADD: 3, OP_VERB_SETNAME: 3, OP_SETOBJNAME: 4,
    OP_LOADSTR_MSG: 2,
}


def message_byte_offset(bytecode: List[int], i: int) -> Optional[int]:
    """Offset of the message-id byte in the instruction at i, or None."""
    op = bytecode[i]
    if (op == OP_DIALOGUE_ADD and i + 2 < len(bytecode)
            and bytecode[i + 2] in (DLG_MSG_REMOVE, DLG_MSG_INPUT_MENU)):
        return None     # a sentinel, not a message: never rebased
    if op in _MSG_BYTE_OFFSET:
        return _MSG_BYTE_OFFSET[op]
    if (op == OP_VERB_OPS and i + 1 < len(bytecode)
            and bytecode[i + 1] == VERB_TEXT):
        return 2
    return None


def instruction_size(bytecode: List[int], i: int,
                     colliding_opcode_sizes: Dict[int, int] = None) -> int:
    """Byte length of the SCUMM64 instruction at i — THE walk every bytecode
    scanner must share (adjust_message_ids, tests/test_bytecode_validator.py).
    Variable-length forms are decoded from their operands; everything else
    comes from a per-position collision override or OPCODE_SIZES."""
    op = bytecode[i]
    if op in _MSG_OPCODE_SIZE:
        return _MSG_OPCODE_SIZE[op]
    if op == OP_WAIT:  # 0xAE sub_op [data]
        if i + 1 < len(bytecode) and bytecode[i + 1] == 0x00:
            return 3  # WaitForActor: AE 00 actor_id
        return 2      # WaitForMessage/WaitForCamera: AE 01 or AE 02
    if op == OP_LOADSTR_LIT:  # 0x7B slot len text_bytes[len]
        if i + 2 < len(bytecode):
            return 3 + bytecode[i + 2]
        return 3  # malformed; advance conservatively
    if op == OP_PRINT_GLYPH:  # 0xB8 flags len text_bytes[len]
        if i + 2 < len(bytecode):
            return 3 + bytecode[i + 2]
        return 3
    if op == OP_LDTAB:  # 0xA6 n word*n
        if i + 1 < len(bytecode):
            return 2 + 2 * bytecode[i + 1]
        return 2
    if op == OP_VERB_OPS:  # 0x7A sub_op [data]
        if i + 1 < len(bytecode):
            return verb_ops_size(bytecode, i)
        return 2
    if colliding_opcode_sizes and i in colliding_opcode_sizes:
        return colliding_opcode_sizes[i]
    return OPCODE_SIZES.get(op, 1)


LOCAL_ARG_OVERFLOW: Dict[int, Dict[int, int]] = {}


def arg_stage_global(script_id, ai) -> Optional[int]:
    """Global a caller stages arg `ai` of `script_id` in; None = not passable.
    Args past the engine window ride in global_space.arg_overflow: room-local
    callees through LOCAL_ARG_OVERFLOW (convert_scripts.py), global callees
    through high_locals.global_arg_overflow (a whole-game arity scan)."""
    if ai < 5:
        return ARG_BASE + ai
    ov = LOCAL_ARG_OVERFLOW.get(script_id)
    if ov is None and isinstance(script_id, int) and script_id < 200:
        from scumm2mi64.high_locals import global_arg_overflow
        ov = global_arg_overflow().get(script_id, {})
    return (ov or {}).get(ai)


def arg_stage_count(script_id, nargs) -> int:
    """How many leading args of an nargs-arg call to script_id can be staged."""
    n = 0
    while n < nargs and arg_stage_global(script_id, n) is not None:
        n += 1
    return n


def local_ok(conv, lid) -> bool:
    """Local[lid] has storage: Local[0..6] in every slot, Local[7..MAX_LOCAL]
    when the script has a frame (OP_LOCALS; scumm2mi64/high_locals.py)."""
    if lid is None or lid < 0:
        return False
    if lid <= 6:
        return True
    if not getattr(conv, 'has_frame', False):
        return False
    from scumm2mi64.high_locals import max_local
    return lid <= max_local()


def _var_literal(v) -> Optional[int]:
    """Extract literal integer value from a ScummV5Reader variable dict.
    Returns None if it's a variable reference (not a literal)."""
    if isinstance(v, dict):
        if v.get('type') == 'literal':
            return v['value']
    elif isinstance(v, int):
        return v
    return None


# SCUMM v5 class number → SCUMM64 class number, with polarity bit (0x80) preserved.
# SCUMM uses high class numbers (129..) for runtime-set flags that don't fit
# in the 32-bit class table when their bit-7-stripped value collides with a
# DOBJ-static low class. We remap these to free SCUMM64 bit positions 24..29
# (= SCUMM64 classes 25..30). build_class_table.py synthesizes the matching
# bits from object_defs.json — keep the bit assignments in sync.
#
# The table is per-game data (patches.json "synthetic_class_remap",
# {"<scumm class byte>": <SCUMM64 class byte>}): it encodes MI1's sentence model
# (prepositions / pickupable / person on SCUMM classes 1..5).  A game whose
# low classes mean something else (Loom sets and tests 1/3/4 as ordinary
# runtime flags) declares it empty, so its classes stay real classes and
# class_alloc gives the mutable ones storage bits.  MI1's entries and the
# why of each (incl. why class 8 / 136 is NOT remapped) live with the data.
CLASS_REMAP = _game_config.int_keyed('synthetic_class_remap')


def remap_class_byte(b: int) -> int:
    """Map a SCUMM class byte to its SCUMM64 equivalent. Identity for classes
    not in CLASS_REMAP. Polarity bit (0x80) is preserved by the table itself."""
    return CLASS_REMAP.get(b & 0xFF, b & 0xFF)


def _eval_constant_expression(ops) -> Optional[int]:
    """Evaluate a SCUMM expression with all-literal operands at conversion time.
    Returns the integer result, or None if any operand is a variable reference."""
    stack = []
    for entry in ops:
        op = entry.get('op')
        if op == 'load':
            val = entry.get('val', {})
            if not isinstance(val, dict) or val.get('type') != 'literal':
                return None
            stack.append(val['value'])
        elif op == 'add' and len(stack) >= 2:
            b, a = stack.pop(), stack.pop()
            stack.append(a + b)
        elif op == 'sub' and len(stack) >= 2:
            b, a = stack.pop(), stack.pop()
            stack.append(a - b)
        elif op == 'mul' and len(stack) >= 2:
            b, a = stack.pop(), stack.pop()
            stack.append(a * b)
        elif op == 'div' and len(stack) >= 2:
            b, a = stack.pop(), stack.pop()
            stack.append(a // b if b != 0 else 0)
        else:
            return None
    return stack[0] if len(stack) == 1 else None


# Remap table for high global variables (> 255) → low globals.
# SCUMM uses globals 256-354 for game state (conversation progress, quest flags,
# etc.). SCUMM64 VM only supports 256 globals (0-255), so these are remapped to
# unused low globals.
#
# DO NOT remap into Var[134..139] (SCUMM-side inventory window — SC_004 reads
# these on every inventory click; clobbering them silently misroutes USE/GIVE
# on inventory items) or Var[140..175] (SCUMM64 bit-pack storage, see
# opcodes.py _BIT_GLOBAL_BASE). The current targets sit in Var[197, 208..218,
# 220..222] — verified clean against MI1 EGA's full script corpus
# (zero references in src/deprecated/decompiled/) and against SCUMM64's own
# engine reservations (CONV_SCRATCH_1=248, CONV_SCRATCH_2=249, MI64_DLG_SLOT=190).
# Var[219] is intentionally skipped (used by SC_056's haggling loop).
# The remap table itself is per-game data → patches.json "global_remap"
# (loaded below). The commentary above and in git history documents how
# MI1's table was audited; a new game derives its own (or declares {}).
from scumm2mi64 import game_config as _game_config


# Callee-aware startScript ARG typing.  A literal startScript/chainScript
# argument is object-remapped (whole-game compaction) unless the callee reads
# that Local as a ROOM number: putActorInRoom's room, loadRoom /
# loadRoomWithEgo's room, or either side of a VAR_ROOM compare -- the same
# rule ls.py applies to a script's own Locals (room selectors).  Without it,
# rooms 48/61's exits `startScript(118, [866, 85])` had the Melee map's room
# id 85 remapped to 69 (SCUMM object 85, a cabinet, has compact id 69):
# SC_118's loadRoomWithEgo(Local[0], Local[1]) then put the ego in room 69,
# a cart-2 room, the off-cart guard refused the load and the game sat in the
# ghost ship's cabin forever.  Derived from the callee's bytecode through the dialect
# reader for every game (plan_vanilla_and_recipes.md M2).  MI1's
# frozen descumm IR is read only with SCUMM64_CALLEE_ROOM_ARGS_IR=1, for
# comparison.
_callee_room_args_cache: dict = {}

# VAR_ROOM is Var[4] in every v3-v5 dialect (ScummVM scumm.cpp setupScummVars).
_VAR_ROOM = 4


def _sc_reader_insts(script_num):
    """Decoded instructions of SC_<n>.dmp (first copy, source patches
    applied -- what the converter converts), or None."""
    from game_paths import GamePaths as _GP
    hits = sorted(_GP().unpacked.glob(f'DISK*/LE/LF_*/SC_{script_num:03d}.dmp'))
    if not hits:
        return None
    import contextlib as _cl
    import io as _io
    from scumm_reader import make_reader
    from source_patches import dmp_bytes
    data = dmp_bytes(hits[0])
    if len(data) <= 6:
        return None
    with _cl.redirect_stderr(_io.StringIO()):
        return make_reader(data[6:]).disasm_all()


def _callee_room_args_reader(script_num) -> set:
    """callee_room_arg_indices' rule on the decoded bytecode: a Local that is
    the room operand of putActorInRoom / loadRoom / loadRoomWithEgo, or either
    side of an isEqual / isNotEqual against VAR_ROOM."""
    insts = _sc_reader_insts(script_num)
    out: set = set()
    if not insts:
        return out

    def _lid(node):
        if isinstance(node, dict) and node.get('type') == 'local':
            return node.get('id')
        return None

    def _is_var_room(node):
        return (isinstance(node, dict) and node.get('type') == 'global'
                and node.get('id') == _VAR_ROOM)

    for x in insts:
        t = x.get('type')
        if t in ('put_actor_in_room', 'load_room', 'load_room_with_ego'):
            lid = _lid(x.get('room'))
            if lid is not None:
                out.add(lid)
        elif t in ('cond_eq', 'cond_ne'):
            a, b = x.get('var'), x.get('value')
            for p_, q_ in ((a, b), (b, a)):
                if _is_var_room(p_):
                    lid = _lid(q_)
                    if lid is not None:
                        out.add(lid)
    return out


_callee_object_args_cache: dict = {}

# Decoded ops whose 'obj' operand is an object, never a coordinate or a value.
_OBJECT_OPERAND_OPS = ('if_state', 'if_not_state', 'set_state',
                       'class_of_is', 'set_class')


def callee_object_arg_indices(script_num) -> set:
    """Set of arg positions (Local indices) that GLOBAL script `script_num`
    uses as an OBJECT: the operand of a state or class op.  A literal passed
    there is an object reference, so it takes the full id map, pool ids
    included; every other literal keeps _remap_nonpool's rule (a value that
    merely collides with a pool object's id).  Only with game.json
    dialect.callee_object_args: Zak's shared open/close scripts SC_031/SC_032
    (startScript(31,[84])) tested and set the state of slot 84 while the door
    is pool object 40084, so no door with a pool id ever opened."""
    from scumm2mi64 import game_config as _gc
    if (not isinstance(script_num, int) or not 0 < script_num < 200
            or not _gc.dialect_flag('callee_object_args')):
        return set()
    hit = _callee_object_args_cache.get(script_num)
    if hit is None:
        hit = set()
        for x in _sc_reader_insts(script_num) or ():
            obj = x.get('obj')
            if (x.get('type') in _OBJECT_OPERAND_OPS
                    and isinstance(obj, dict) and obj.get('type') == 'local'):
                hit.add(obj.get('id'))
        _callee_object_args_cache[script_num] = hit
    return hit


def callee_room_arg_indices(script_num) -> set:
    """Set of arg positions (Local indices) that GLOBAL script `script_num`
    uses as a room number.  Empty when the callee is room-local (>= 200),
    unknown, or undecodable."""
    if not isinstance(script_num, int) or script_num <= 0 or script_num >= 200:
        return set()
    hit = _callee_room_args_cache.get(script_num)
    if hit is not None:
        return hit
    import os as _os
    if _os.environ.get('SCUMM64_CALLEE_ROOM_ARGS_IR', _os.environ.get('MI64_CALLEE_ROOM_ARGS_IR')) != '1':
        out = _callee_room_args_reader(script_num)
        _callee_room_args_cache[script_num] = out
        return out
    out: set = set()
    try:
        from game_paths import GamePaths as _GP
        ir = json.load(open(_GP().ir_dir / 'global' / f'SC_{script_num:03d}.json'))
        insts = ir.get('instructions', []) if isinstance(ir, dict) else []
    except Exception:
        insts = []

    def _lid(node):
        if isinstance(node, dict) and node.get('type') == 'local':
            return node.get('id')
        return None

    import re as _re
    for x in insts:
        if not isinstance(x, dict):
            continue
        op = x.get('op')
        if op in ('put_actor_room', 'load_room', 'load_room_with_ego'):
            lid = _lid(x.get('room'))
            if lid is not None:
                out.add(lid)
        elif op == 'generic' and x.get('scumm_op') == 'loadRoomWithEgo':
            m = _re.match(r'loadRoomWithEgo\([^,]*,\s*Local\[(\d+)\]', x.get('raw', ''))
            if m:
                out.add(int(m.group(1)))
        elif op == 'jump_unless':
            c = x.get('cond') or {}
            if c.get('type') == 'expr' and c.get('op') in ('eq', 'ne'):
                l, r = c.get('left') or {}, c.get('right') or {}
                for a, b in ((l, r), (r, l)):
                    if isinstance(a, dict) and a.get('type') == 'global' \
                            and a.get('name') == 'VAR_ROOM':
                        lid = _lid(b)
                        if lid is not None:
                            out.add(lid)
    _callee_room_args_cache[script_num] = out
    return out
_global_remap = _game_config.int_keyed('global_remap')
# Unmapped SCUMM globals > 255 whose value is a known constant (patches.json
# "global_constants", {gid: value}): READS emit the constant instead of being
# dropped (a dropped read drops the guard around it, so its body ran
# unconditionally); writes stay dropped.  Interim policy for globals with no
# free low slot — docs/plans/plan_high_global_overflow_page.md.
_global_constants = _game_config.int_keyed('global_constants')
_HISTORICAL_MI1_REMAP_NOTES = """
    256: 128,  258: 129,  263: 130,  264: 131,  265: 132,
    268: 133,
    # Was 134..139 (inventory window collision — fish + last-slot bug):
    269: 197,  270: 208,  271: 209,  272: 210,  273: 211,  276: 212,
    # Was 143..153 (bit-pack range collision):
    278: 213,  284: 214,  287: 215,  288: 216,  289: 217,
    290: 218,
    # SAFE-PUZZLE COLLISION FIX.  These seven were remapped onto
    # SCUMM64 Var[220..226], but room-30's safe-combination puzzle OWNS SCUMM
    # (== SCUMM64) globals Var[220..227] natively: LS_205 randomizes the combo
    # into the indexed array Var[220 + i] (i=0..3), LS_202 walks it with
    # Var[224]=current handle sprite, Var[225]=step, Var[226]=run-count,
    # Var[227]=last dir.  The remap-target audit grepped for literal Var[220]
    # and missed the indexed-array form Var[220 + i], so it declared 220..222
    # "clean".  The collider Var[354] ("actor being looked at") is written =0
    # on essentially every room exit, so it ALWAYS corrupts the stored combo
    # → the correct push/pull sequence never opens the safe.  Re-homed to the
    # clean scratch block Var[55..61] (verified free by script_scan: no game
    # direct/range/indexed use, not a class-bit/bit-pack/engine slot).  See
    # check_remap_vs_game() in global_registry.py for the build-time guard.
    293: 55,   294: 56,   354: 57,
    # SCUMM MI1 directly uses globals in Var[140..175]
    # (set_var_range, expressions, direct moves) — exactly the range SCUMM64
    # uses for its `Bit[N]` packing (Var[140 + N//16], bit N%16).  The
    # basic-EN extractor was silently dropping these writes/reads, masking
    # the conflict; the --full-entry default flip (today) exposed it.
    # Symptom: passing through r034 fires r034 EN's two `set_var_range`s
    # over Var[163..174], blasting SCUMM Bits[368..559] with arbitrary
    # patterns — game state shows phantom progress (drugged poodles,
    # mints already given, etc.) and read-paths through these bits flip.
    # The 20 SCUMM gids below are every gid in 140..175 referenced by any
    # MI1 .dmp (audit via tools/convert/re/scumm_disasm.py); targets are SCUMM64
    # slots verified unused by every MI1 SCUMM script and not directly
    # touched by engine code (grep'd src/{game,vm,rom}).
    140: 250,  141: 251,  142: 252,  144: 253,  145: 254,  146: 255,
    150: 235,
    163: 183,  164: 184,
    # SCUMM Var[165..170] holds the dialog-verb→insult-pool-index lookup
    # built by SC_72.  SC_72 emits `Var[165 + Var[164]] = Var[309 + Local[0]]`
    # inside a loop; Var[164] is supposed to reset to 1 between rounds, but
    # in practice it can accumulate across page-nav / round restarts.  The
    # original remap targeted SCUMM64 Var[185..190] — fine for the in-bounds
    # case but DEVASTATING on overflow: Var[185 + 8] lands on Var[193]
    # (SCUMM click-channel / dispatch), and Var[185 + 9..14] hits the
    # mouse / cutscene-flag globals at Var[194..199].  Insult-fight Stage 2
    # exposed this: one runaway SC_72 iteration would clobber Var[193] with
    # an insult ID, causing SC_77 to dispatch on garbage and SC_79 (pirate
    # reply) to never run.  Move the block to Var[208..213], inside the
    # 11-slot clear run Var[208..218] (audited vs every MI1
    # SCUMM script + engine grep).  The 5 trailing slots act as overflow
    # padding — Var[164] would have to run to ~16 before hitting any
    # remapped/SCUMM-used neighbor.
    165: 208,  166: 209,  167: 210,  168: 211,  169: 212,  170: 213,
    171: 177,  172: 115,  173: 117,  174: 119,  175: 233,
    # Note: 115/117/119 are gaps in the 96-127 range that no MI1 SCUMM
    # script references and engine-grep finds clean.  If a future v5 game
    # uses them, re-pick from 250-255 (currently exhausted) or consolidate.
    # VAR_VIRT_MOUSE_X (gid=20) and VAR_VIRT_MOUSE_Y (gid=21)
    # remapped because Var[20]/Var[21] are SCUMM64's startScript arg slots
    # (Global[20..24] is the engine's calling convention — see
    # build_global_scripts.py prologue and ls.py's `OP_STG, 20+ai` in the
    # startScript handler).  Engine writes Var[198]/Var[199] per tick in
    # handle_input (cursor room coords, full-res SCUMM-style X with
    # scroll_x*2 offset applied; Y is same as MOUSE_Y).
    #
    # NOTE on MI1 EGA's var IDs: MI1 EGA is SCUMM v4 and uses the v3/v4 var
    # table, NOT the v5 table that `tools/convert/re/scumm_disasm.py`'s VAR_NAMES
    # uses.  Evidence from `.dmp` files (e.g. SC_023.dmp first ops):
    # VIRT_MOUSE_X=20, VIRT_MOUSE_Y=21, MOUSE_X=44, MOUSE_Y=45,
    # CURSORSTATE=52, CUTSCENEEXIT_KEY=24.  scumm_disasm.py lists v5 IDs
    # (19/20, 42/43, 60, 23 respectively) — those labels are wrong for MI1
    # EGA's bytecode.  Phase 4 POKEs in game.c that target the v5 IDs are
    # inert against MI1 EGA scripts; a fix-up audit is filed as follow-up.
    20:  198,  21:  199,
    # MSG_BUFFER ($CE20-$CEC3) overlaps SCUMM Var[256..337]
    # storage ($CC20 + N*2).  Most Var[256..354] used by MI1 are already
    # remapped above, but the insult sword-fight (SC_72) reads/writes:
    #   Var[267] = pirate sword skill
    #   Var[307] = insult-pool size (size of INDEXED_ARRAY_309)
    #   Var[350] = pirate level
    #   Var[359] = random pirate id
    # All four sit inside MSG_BUFFER and were silently corrupted by every
    # speech render — Var[307] flipped to 10094 (bytes "'n" from a line of
    # dialogue) after the first uttered insult, after which SC_72's
    # `for (i=0; i<Var[307]; i++)` read garbage from past the array end.
    # Stage 2 (dynamic dialog) made this fatal.  Other Var[256..337]
    # unmapped slots remain a latent issue.
    267: 58,   307: 59,   350: 60,   359: 61,  # safe-puzzle fix (see above)
    # Round 2: SC_71 (end-of-duel) increments four win/loss
    # counters per duel-end call.  All four live inside MSG_BUFFER
    # ($CE20-$CEC3 = SCUMM Var[256..337] storage zone) and were silently
    # stomped by every actor speech.  Symptom: SC_71's path-1 fall-through
    # into the path-2 threshold check at $0161 reads a corrupted
    # `Var[281]`, the `cond_le Var[281] <= 3` test misjudges, and path 2
    # prints "Wow! You're good enough to fight the Sword Master" on top
    # of path 1's "Where did my sword go?" — the "win+lose simultaneously"
    # symptom the user reported.  Var[282] is also written in the path-2
    # body so it has to move too.
    #
    # Targets 230-236 are SCUMM64 globals outside MSG_BUFFER (addresses
    # $CDEC-$CDF8), audited against every MI1 SCUMM script and engine
    # code (grep'd src/{game,vm,rom}).  Skips 228/229 (engine-reserved),
    # 233 (Var[175] remap), 235 (Var[150] remap), 237 (page index), 239
    # (chosen insult), 240 (pirate reply), 248/249 (CONV_SCRATCH).
    261: 230,  262: 231,  280: 232,  281: 234,  282: 236,
"""  # end _HISTORICAL_MI1_REMAP_NOTES


def _var_global_id(v) -> Optional[int]:
    """Extract global variable index from a ScummV5Reader variable dict.
    Returns None if it's not a global variable reference.
    Applies global remap for any gid present in _global_remap (covers both
    the high-gid > 255 case and the bit-pack-range collision in 140..175)."""
    if isinstance(v, dict) and v.get('type') == 'global':
        gid = v['id']
        if gid in _global_remap:
            return _global_remap[gid]
        return gid
    return None


# getInt(Local[n]) numbers waiting for their store: {local n: scratch
# global}.  resolve_getint fills it while the text is parsed; the next message
# emission (Converter.add_message / add_raw_message, ls._emit_template) runs
# flush_int_stores, which emits `Var[slot] = Local[n]` ahead of the print's own
# bytes.  The instruction loops (ls.py, oc.py) drop_int_stores at the start
# of every instruction, so a parse that emitted nothing cannot leak a store
# into a later one.
PENDING_INT_STORES: Dict[int, int] = {}


def flush_int_stores(conv):
    for n, slot in PENDING_INT_STORES.items():
        if local_ok(conv, n):
            conv.emit(OP_LDL, n)
        else:                       # no storage for it: show 0, as the VM would
            print(f"    WARNING: getInt(Local[{n}]): no local storage, prints 0")
            conv.emit(OP_LDI, 0, 0)
        conv.emit(OP_STG, slot)
    PENDING_INT_STORES.clear()


def snapshot_print_globals(conv, text: str) -> str:
    """Number escapes of GLOBALS in a print line -> int_scratch copies taken
    now.  bmptext expands an escape when it draws the line, which is after
    every other script of the tick has run (vm_msg_tick.s picks the pending
    message up after the VM tick), and SCUMM formats it at the print.  A temp
    another script also writes reads wrong by then: MI2's SC_064 prints the
    Mad Monkey's latitude from Var[100], which the hover script SC_023 sets
    to 0/1 every pass ("sank at 0N, 90W").  So each global gets
    `Var[slot] = Var[g]` emitted right here, ahead of the print's bytes, and
    the escape names the slot.  Only for prints (a print replaces the pending
    message, so two never share the slots): dialogue choices, verb labels and
    object names render later and keep reading the live global.  Escapes the
    slots run out for stay live (a local's flush_int_stores slot is taken
    first)."""
    from .global_space import PRINT_CAPTURE, INT_SCRATCH
    if '\x01' not in text or not INT_SCRATCH:
        return text
    free = [g for g in INT_SCRATCH if g not in PENDING_INT_STORES.values()]
    taken: Dict[int, int] = {}
    out = []
    i = 0
    while i < len(text):
        if text[i] == '\x01' and i + 1 < len(text):
            g = ord(text[i + 1])
            if g not in INT_SCRATCH and g != PRINT_CAPTURE:
                if g not in taken and free:
                    taken[g] = free.pop(0)
                    conv.emit(OP_LDG, g)
                    conv.emit(OP_STG, taken[g])
                g = taken.get(g, g)
            out.append('\x01' + chr(g))
            i += 2
            continue
        out.append(text[i])
        i += 1
    return ''.join(out)


def drop_int_stores(where: str = ''):
    if PENDING_INT_STORES:
        print(f"    WARNING: getInt locals {sorted(PENDING_INT_STORES)} "
              f"{where}: parsed but no message emitted; store dropped")
        PENDING_INT_STORES.clear()


_GETINT_TOKEN = re.compile(r'\{getIntVar\((global|local):(\d+)\)\}')


def resolve_getint(text: str, where: str = '') -> str:
    """The reader's getInt tokens (tools/convert/re/scumm_disasm.py read_string code
    4) -> SCUMM64's number escape $01 <SCUMM64 global>, mapped like every other
    global reference (_var_global_id).  bmptext expands the escape at draw
    time from the 256 SCUMM64 globals (gfx/bmptext_font.s var_to_digits), so a
    local cannot be read there: it names the print-time snapshot (below)."""
    if not text or '{getIntVar(' not in text:
        return text

    def sub(m):
        kind, n = m.group(1), int(m.group(2))
        if kind == 'global':
            gid = _var_global_id({'type': 'global', 'id': n})
            if gid in (0x0A, 0x0D, 0x20, 0xFF):
                # wrap_message breaks at a space, $FF is the page marker: the
                # operand would not survive as a byte ('^' does: the message
                # builders skip operands, wait_markers below)
                raise ValueError(f"getInt(Var[{n}]) {where}: SCUMM64 Var[{gid}] "
                                 f"is a text control byte as an operand")
            if gid is not None and 0 < gid <= 255 and gid != 0xFE:
                return chr(0x01) + chr(gid)
            print(f"    WARNING: getInt(Var[{n}]) {where}: no SCUMM64 global "
                  f"(-> {gid}), number dropped")
            return ''
        # A local is not readable at draw time.  With global_space
        # int_scratch, the converter copies it into a scratch global just
        # before the print (flush_int_stores) and the text names that slot.
        from .global_space import PRINT_CAPTURE, INT_SCRATCH
        if INT_SCRATCH:
            slot = PENDING_INT_STORES.get(n)
            if slot is None:
                free = [g for g in INT_SCRATCH
                        if g not in PENDING_INT_STORES.values()]
                if not free:
                    raise ValueError(
                        f"getInt(Local[{n}]) {where}: more locals in one "
                        f"print than global_space.int_scratch slots "
                        f"{list(INT_SCRATCH)}")
                slot = PENDING_INT_STORES[n] = free[0]
            return chr(0x01) + chr(slot)
        # Without it, name the PRINT handlers' snapshot of the last written
        # value (global_space.print_capture), which is what every getInt
        # printed until 2026-11-19 — right when the script stores the local
        # just before a plain PRINT (MI1).  A snapshot slot that is a text
        # control byte (Var[255]) cannot ride as the operand: dropped.
        if PRINT_CAPTURE in (0x00, 0x0A, 0x0D, 0x20, 0xFE, 0xFF):
            print(f"    WARNING: getInt(Local[{n}]) {where}: locals are not "
                  f"readable at draw time; number dropped")
            return ''
        print(f"    WARNING: getInt(Local[{n}]) {where}: locals are not "
              f"readable at draw time; prints the print-time snapshot "
              f"Var[{PRINT_CAPTURE}]")
        return chr(0x01) + chr(PRINT_CAPTURE)
    return _GETINT_TOKEN.sub(sub, text)


def wait_markers(msg: str) -> str:
    """'^' -> $FF (SCUMM's page break, SCUMM64's wait marker) everywhere but in
    the operand of a $01 number escape (resolve_getint), which is a SCUMM64
    global index: Var[94] is '^'."""
    return re.sub(r'(\x01.)|\^', lambda m: m.group(1) or '\xff', msg,
                  flags=re.S)


def is_scumm_scale_x_ref(v) -> bool:
    """True when this IR variable reference names an engine global that the
    ENGINE fills with a SCUMM-scale X (opcodes.SCUMM_SCALE_X_GIDS).

    Such a value only exists at run time, so it cannot be halved at build
    time the way a literal is — the emitter has to spend a runtime OP_XSCALE
    on it.  Checked against the RAW gid, before _global_remap.
    """
    return (isinstance(v, dict) and v.get('type') == 'global'
            and v.get('id') in SCUMM_SCALE_X_GIDS)


def emit_userput(conv, sub: int) -> None:
    """cursorCommand userput sub-ops (3 On, 4 Off, 7 SoftOn, 8 SoftOff) ->
    plain global ops on the engine's user-input refcount (game.json
    global_space.userput; MI1 VAR_USERPUT Var[53]).  Same arithmetic as
    ScummVM's o5_cursorCommand on _userPut: On/Off set 1/0, Soft inc/dec.
    handle_input accepts a cutscene click only while it is > 0, which is how
    SC_100's navigator-head close-up (UserputSoftOn with the cursor left
    hidden) takes the click that returns the player.  Separate from the
    cursor refcount on purpose: SC_018/SC_019 issue a cursor AND a userput
    variant, and folding them into one counter double-counts it.
    No VM opcode: INCG/DECG/LDI+STG already exist (2/2/5 bytes)."""
    from scumm2mi64.global_space import USERPUT
    if sub == 7:
        conv.emit(OP_INCG, USERPUT)
    elif sub == 8:
        conv.emit(OP_DECG, USERPUT)
    else:
        conv.emit(OP_LDI)
        conv.emit_word(1 if sub == 3 else 0)
        conv.emit(OP_STG, USERPUT)


def emit_scumm_x_to_mi64(conv, v, scratch_global):
    """Emit `load v; XSCALE; STG scratch` and return the ('gvar', scratch)
    operand to use in place of `v`.

    For an opcode whose X operand is a plain global INDEX (walkActorTo,
    putActor): the VM reads that global verbatim, so a SCUMM-scale one has to
    be converted into a scratch global first.  Returns (None, None) if the
    load could not be emitted, which the caller treats like any other
    unresolvable operand.
    """
    if not _emit_var_load(conv, v):
        return (None, None)
    conv.emit(OP_XSCALE)
    conv.emit(OP_STG, scratch_global)
    return ('gvar', scratch_global)


def copied_from_scumm_scale_x(insts, at, v) -> bool:
    """True when the nearest earlier write to variable v (straight-line scan
    back from insts[at]) is a plain `move v = <engine SCUMM-scale x global>`.
    Room 25's LS_202 freezes the camera with `Var[100] = Var[2];
    setCameraAt(Var[100])`: the copy is still SCUMM scale and needs XSCALE
    just like Var[2] itself would."""
    key = (v.get('type'), v.get('id')) if isinstance(v, dict) else None
    if key is None:
        return False
    for i in reversed(insts[:at]):
        r = i.get('result')
        if isinstance(r, dict) and (r.get('type'), r.get('id')) == key:
            return (i.get('type') == 'move'
                    and is_scumm_scale_x_ref(i.get('value')))
    return False


def emit_camera_x_var(conv, opcode, v, scumm_units=False) -> bool:
    """panCameraTo / setCameraAt with a VARIABLE x: `load v; [XSCALE];
    opcode $FFFF`.  x_hi $FF tells the VM to pop x from the eval stack
    (vm_rom.c cam_x_operand), so the opcode stays 3 bytes.  XSCALE when the
    value is in SCUMM units (an engine x global, or a scumm_unit_x_scripts
    script); otherwise it is already SCUMM64 scale (startscript_coord_args
    halves literal args at the call site).  False if v cannot be loaded."""
    if not _emit_var_load(conv, v, as_value=True):
        return False
    if scumm_units or is_scumm_scale_x_ref(v):
        conv.emit(OP_XSCALE)
    conv.emit(opcode)
    conv.emit_word(CAM_X_FROM_STACK)
    return True


def _var_local_id(v) -> Optional[int]:
    """Extract local variable index from a ScummV5Reader variable dict."""
    if isinstance(v, dict) and v.get('type') == 'local':
        return v['id']
    return None


def _var_bit_id(v) -> Optional[int]:
    """Extract bit variable index from a ScummV5Reader variable dict."""
    if isinstance(v, dict) and v.get('type') == 'bit':
        return map_bit(v['id'])
    return None


def _cmp_operand_as_value(ref, other) -> bool:
    """`as_value` for one operand of a cond_eq/ne/lt/gt/le/ge comparison.

    emit_bit_read pushes the packed MASK (0 or 1<<bit_pos), so comparing a
    Bit against any non-zero value compares the mask, not 0/1.  LS_204 in
    room 70 (the navigator head's "Bye!") gates the whole end-of-part-3
    scene on `Var[27 Bit 9] == 1`, which lowered to `(Var[167] & 512) == 1`
    — never true, so the scene fell through to interactive mode.  Against a
    literal 0 the mask form is already correct, so skip the 4-byte `LDI 0;
    NE` there."""
    return _var_bit_id(ref) is not None and _var_literal(other) != 0


def _stage_local_as_global_scratch(conv, local_id: int, scratch_global: int = 0) -> bool:
    """Copy Local[local_id] -> Global[scratch_global] so the next opcode can
    reference it via a global-variable index (SCUMM64 var-actor/var-arg encoding
    only reads globals, not locals).

    Returns True on success, False if local_id is out of range (SCUMM64 has
    7 locals per slot, indices 0..6) so the caller can bail cleanly.

    IMPORTANT: the caller MUST emit the consuming opcode IMMEDIATELY after
    this call. Global[0] (VAR_RESULT) is a shared scratch slot — any
    intervening opcode that writes Global[0] (getRandomNr, findObject, all
    wait-for-result ops) will stomp the staged value. Keep stage + consume
    adjacent.
    """
    if not local_ok(conv, local_id):
        return False
    conv.emit(OP_LDL, local_id)
    conv.emit(OP_STG, scratch_global)
    return True


def _emit_var_load(conv, v, as_value=False):
    """Emit bytecode to push a variable/literal value onto the stack.

    `as_value=True` marks an ARITHMETIC context (an expression operand):
    SCUMM `Bit[N]` evaluates to 0 or 1 there, but emit_bit_read pushes the
    packed MASK (0 or 1<<bit_pos), which is only right for a truth test.
    Summing masks is not counting: room 14's cooking pot computes
    `Var[259] = Bit[427] + Bit[428] + ... + Bit[434]` and compares it to 8,
    but each mask-form term contributes 1<<bit_pos (2048, 4096, ... 32768),
    so one ingredient already overshoots 8 and eight of them never equal it.
    So normalise to 0/1 with a trailing `LDI 0; NE` (4 bytes) here, and
    leave the cheap mask read alone in every truth-test context."""
    # Constant propagation: if a previous stub (e.g., getActorMoving) set a
    # constant value for this variable, emit LDI instead of LDG.
    const_key = getattr(conv, '_constant_var', None)
    if const_key is not None:
        vkey = (v.get('type'), v.get('id')) if isinstance(v, dict) else None
        if vkey == const_key[0]:
            conv.emit(OP_LDI, const_key[1] & 0xFF, (const_key[1] >> 8) & 0xFF)
            conv._constant_var = None
            return True
        # Clear stale constant if a different variable is loaded first
        conv._constant_var = None
    lit = _var_literal(v)
    if lit is not None:
        conv._emit_word_value(lit)
        return True
    gid = _var_global_id(v)
    if gid is not None:
        if gid > 255:
            if gid in _global_constants:   # known constant (see its note)
                conv._emit_word_value(_global_constants[gid])
                return True
            return False
        conv.emit(OP_LDG, gid)
        return True
    lid = _var_local_id(v)
    if lid is not None:
        if not local_ok(conv, lid):
            return False
        conv.emit(OP_LDL, lid)
        return True
    bid = _var_bit_id(v)
    if bid is not None:
        var_idx, bit_num = bit_to_var_and_bit(bid)
        if var_idx > 255:
            return False
        emit_bit_read(conv, var_idx, bit_num)
        if as_value:
            # mask -> 0/1 (see the as_value note in the docstring)
            conv.emit(OP_LDI, 0, 0)
            conv.emit(OP_NE)
        return True
    # Indexed variable: Var[base + index]
    # Resolution order (matters — some SCUMM bit-array bases like 32773 and
    # 33152 are >= 0x8000 but are aliased to RAM arrays by _INDEXED_ARRAY_MAP):
    #   1. _INDEXED_ARRAY_MAP entry      → OP_LDA_INDEXED <ram_addr>
    #   2. base >= 0x8000 (SCUMM bit ref)→ OP_LDBITVAR_V <bit_base>
    #   3. base < 256                    → OP_LDG_INDEXED <base> (globals array)
    #   4. base >= 256, unmapped         → fail (return False)
    if isinstance(v, dict) and v.get('type') == 'indexed':
        base = v.get('base', 0)
        index_ref = v.get('index', {})
        # 1. Explicit RAM-array mapping (covers bases that LOOK like bit refs
        # but are actually aliased to RAM arrays — e.g. 32773 actor walk state).
        if base in _INDEXED_ARRAY_MAP:
            arr_addr = _INDEXED_ARRAY_MAP[base]
            if not _emit_var_load(conv, index_ref):
                return False
            conv.emit(OP_LDA_INDEXED, arr_addr & 0xFF, (arr_addr >> 8) & 0xFF)
            return True
        # 1b. SCUMM local array Local[n + i] (base 0x4000|n).
        if _is_local_array_base(base):
            return _emit_local_array_op(conv, OP_LDL_INDEXED, base, index_ref)
        # 2. SCUMM bit-array read (base 0x8000-0xFFFF, not in RAM-array map).
        if base >= 0x8000:
            bit_base = map_bit(base - 0x8000)
            if bit_base > 0xFFFF:
                return False
            if not _emit_var_load(conv, index_ref):
                return False
            conv.emit(OP_LDBITVAR_V, bit_base & 0xFF, (bit_base >> 8) & 0xFF)
            return True
        # 3 & 4. Low base / unmapped high base — defer to _indexed_array_addr.
        arr_addr = _indexed_array_addr(base)
        if arr_addr == -1:
            return False
        if not _emit_var_load(conv, index_ref):
            return False
        if arr_addr is not None:
            conv.emit(OP_LDA_INDEXED, arr_addr & 0xFF, (arr_addr >> 8) & 0xFF)
        else:
            # Apply global remap to the indexed base so reads/writes of
            # Var[base+N] land in SCUMM64's allocated remap target range
            # (not the Bit[N] packing zone Var[140..175]).  Safe because
            # MI64_DLG_SLOT was relocated 2026-05-18 from Var[190] to
            # Var[196], clear of the SCUMM 165..170 → SCUMM64 185..190
            # remap window.
            remapped_base = _global_remap.get(base, base)
            conv.emit(OP_LDG_INDEXED, remapped_base & 0xFF)
        return True
    return False


def _emit_obj_load(conv, v, remap):
    """Push an OBJECT-ID operand onto the stack, remapping a LITERAL SCUMM obj
    id → SCUMM64 compact id via `remap`.  Use for stack-based opcodes that consume
    an obj id (OP_STARTOBJ_V, OP_GET_VERB_ENTRY): the plain _emit_var_load pushes
    literals RAW, so a `startObject(323, VAR_verb)` / `getVerbEntryPoint(323,
    VAR_verb)` (literal obj + *variable* verb → the "variable" emit path) left
    the raw SCUMM id 323 on the stack, which never matches the compact obj id
    (114) the object scripts are registered under — the SCUMM-bar kitchen door
    that "walks over but never opens" (LS_203).  Variable operands load normally
    (they resolve at runtime to already-compact ids)."""
    lit = _var_literal(v)
    if lit is not None:
        conv._emit_word_value(remap(lit))
        return True
    return _emit_var_load(conv, v)


# ===========================================================================
# Corroding-mug dynamic object classes
# ===========================================================================
# The grog/corrosion puzzle mutates class 12 ("intact tankard") and class 18
# ("holds grog") on a mug held in a *local variable* (scripts 65/66/67/215 and
# the mug OCs). SCUMM64's two class mechanisms can't express that: the static ROM
# class table is immutable, and class_bit_map only keys *literal* (obj,class)
# pairs. So we store these two bits per mug in a tiny RAM array, indexed by the
# runtime mug id, read/written with the existing OP_LDA_INDEXED/OP_STA_INDEXED
# opcodes — no new engine opcode, ~5 bytes RAM, no global-collision risk.
#
# Encoding: each per-mug byte stores "class DIFFERS from the fresh-mug default"
# (class 12 default SET → bit0 = "corroded"; class 18 default CLEAR → bit1 =
# "has grog").  So an all-zero array (boot state) reads as a fresh mug — no
# per-object seed table needed, only a one-time boot zero of the 5 bytes.
#
# IMPORTANT: OP_LDA_INDEXED/OP_STA_INDEXED are WORD-indexed (addr = base +
# index*2, 16-bit elements — see vm_fetch.s), so the 5 mugs occupy base+0,2,4,6,8
# = a 10-byte span.  Only each element's low byte matters (the class bits); the
# high byte is masked out on read (BAND 0x0001/0x0002) and preserved on write.
#
# Location: $1DF7 overlays the UNUSED low entries of obj_state (obj_state[1..4],
# SCUMM64 object ids 1-4, which no object ever uses — the lowest real id is 20).
# This is pinned BSS in the OBJ_CORE segment ($1DF4): it persists across rooms
# (same table that holds inventory) and is NOT a render/sprite/save buffer.
# The previous home ($CB7A) was doubly unsafe: (a) inside the live per-actor
# sprite save buffer SAVE_BUFFER_3 ($CB58-$CC1F, used for a 4th on-screen actor),
# and (b) the word-indexed span reached $CB80/$CB82 = live actor state + walkbox
# walker for mugs 27/28.  So the grog state was clobbered outside the near-empty
# kitchen.
# Constants now per-game data → patches.json "dynamic_classes" (MI1: mugs
# 24..28 at $1DF7, class 12 bit0 default1 / class 18 bit1 default0). The
# MECHANISM (per-object dynamic class bits in a RAM array) stays here.
_dyn_cfg = _game_config.section('dynamic_classes')
MUG_DYN_BASE = _game_config.parse_int(_dyn_cfg['ram_base'])


def _dyn_objects(cfg):
    """(first SCUMM64 id, count) of the dynamic-class objects.  "objects" names
    them by SCUMM id and resolves them through object_defs.json, asserting
    they hold CONSECUTIVE SCUMM64 ids in order -- the runtime indexes the array
    with (id - base), for variable objects too
    (plan_vanilla_and_recipes.md M3: no SCUMM64 id hardcoded in game data).
    The legacy "obj_base"/"obj_count" pair is still read for games that
    declare none."""
    sids = cfg.get('objects')
    if not sids:
        return cfg.get('obj_base', 0), cfg.get('obj_count', 0)
    import os
    from game_paths import load_object_defs
    by_sid = {e.get('scumm_id', e['id']): e['id']
              for e in load_object_defs(cart=os.environ.get('SCUMM64_CART', os.environ.get('MI64_CART')) or None)}
    ids = [by_sid.get(s) for s in sids]
    if None in ids or ids != list(range(ids[0], ids[0] + len(ids))):
        raise SystemExit(f"patches.json dynamic_classes.objects {sids} resolve to SCUMM64 ids "
                         f"{ids}: they must be consecutive in order (pin them in object_ids.json)")
    return ids[0], len(ids)


MUG_DYN_OBJ_BASE, _MUG_DYN_COUNT = _dyn_objects(_dyn_cfg)
MUG_SET = frozenset(range(MUG_DYN_OBJ_BASE, MUG_DYN_OBJ_BASE + _MUG_DYN_COUNT))
# base_class -> (bit position within the per-mug byte, fresh-mug default 0/1)
DYN_CLASS_BITS = {int(k): tuple(v) for k, v in _dyn_cfg['class_bits'].items()
                  if not k.startswith('_')}


def is_dyn_mug_class(base_class: int, obj_mi64: Optional[int], is_var: bool) -> bool:
    """Route this (obj, class) to the mug dynamic-class array?

    Only classes 12/18, and only on a mug: a literal mug id (24..28), or a
    variable object (in MI1 every variable class-12/18 op is on a mug — see the
    bug doc; revisit this assumption for other games)."""
    if base_class not in DYN_CLASS_BITS:
        return False
    return is_var or (obj_mi64 in MUG_SET)


# startObject(obj, verb) pairs the converter must inline instead of emitting
# a start-object op (per-game data → patches.json "startobject_inline"; MI1:
# the obj-497/verb-250 pieces-of-eight money handler). Each rule names an
# emitter 'kind' implemented here — game facts in config, mechanism in code.
_STARTOBJ_INLINE = {
    (r['obj'], r['verb']): r
    for r in _game_config.section('startobject_inline')
}


def try_inline_startobject(conv, obj_val, verb_val, inst, remapped,
                           var_literal) -> bool:
    """If (obj, verb) matches an inline rule, emit its body and return True.

    Kind 'add_sub_global_setown': Global[g] += arg0 - arg1 (elided when both
    args are 0), then setOwner(obj, VAR_EGO) if Global[g] != 0, else
    setOwner(obj, rule['empty_owner']).  The owner test is the original
    handler's (MI1 OC 497/250: balance < 1 -> owner 14), and it is what keeps
    a broke ego's inventory empty: room 38's entry script calls the handler
    with [0,0] on every visit."""
    rule = _STARTOBJ_INLINE.get((obj_val, verb_val))
    if rule is None:
        return False
    from scumm2mi64.opcodes import (OP_LDG, OP_LDI, OP_ADD, OP_SUB, OP_STG,
                                    OP_SETOWN, OP_JZ, OP_JMP, VAR_EGO)
    if rule['kind'] != 'add_sub_global_setown':
        raise SystemExit(
            f"startobject_inline: unknown kind {rule['kind']!r} for "
            f"(obj {obj_val}, verb {verb_val})")
    g = rule['global']
    args = inst.get('args', [])
    arg0 = var_literal(args[0]) if len(args) > 0 else 0
    arg1 = var_literal(args[1]) if len(args) > 1 else 0
    if arg0 is None:
        arg0 = 0
    if arg1 is None:
        arg1 = 0
    if arg0 != 0 or arg1 != 0:
        conv.emit(OP_LDG, g)
        if arg0 != 0:
            conv.emit(OP_LDI, arg0 & 0xFF, (arg0 >> 8) & 0xFF)
            conv.emit(OP_ADD)
        if arg1 != 0:
            conv.emit(OP_LDI, arg1 & 0xFF, (arg1 >> 8) & 0xFF)
            conv.emit(OP_SUB)
        conv.emit(OP_STG, g)
    # if (Global[g]) setOwner(obj, ego) else setOwner(obj, empty_owner)
    conv.emit(OP_LDG, g)
    conv.emit(OP_JZ)
    jz_pos = len(conv.bytecode)
    conv.emit_word(0)                  # back-patched below
    conv.emit(OP_SETOWN, remapped & 0xFF, VAR_EGO)
    conv.emit(OP_JMP)
    jmp_pos = len(conv.bytecode)
    conv.emit_word(0)                  # back-patched below
    land = len(conv.bytecode)
    conv.bytecode[jz_pos] = land & 0xFF
    conv.bytecode[jz_pos + 1] = (land >> 8) & 0xFF
    conv.emit(OP_SETOWN, remapped & 0xFF, rule['empty_owner'])
    land = len(conv.bytecode)
    conv.bytecode[jmp_pos] = land & 0xFF
    conv.bytecode[jmp_pos + 1] = (land >> 8) & 0xFF
    conv.self_resolved_jumps.extend((jz_pos, jmp_pos))
    print(f"    startObject({obj_val}, {verb_val}, [{arg0},{arg1}]) → "
          f"inlined: Global[{g}] += {arg0}-{arg1}, setOwner({remapped}, "
          f"Global[{g}] ? ego : {rule['empty_owner']})")
    return True


# --- Classes one object holds at a time (patches.json single_holder_classes) ---
# MI2 room 60 marks the hole holding the oar and the one holding the reinforced
# oar with classes 22 and 23, through a variable object.  Only one of each item
# exists, so one global naming the holder is the whole state: saved with the
# table, no candidate list, and any id reads as "no" unless it is the holder.
def single_holder_slot(base_class: int) -> Optional[int]:
    return (_game_config.section_opt('single_holder_classes') or {}).get(str(base_class))


def emit_single_holder_read(conv, push_obj, slot: int) -> None:
    """Push 1 if the object is the holder.  push_obj pushes the object id."""
    push_obj()
    conv.emit(OP_LDG, slot)
    conv.emit(OP_EQ)


def emit_single_holder_write(conv, push_obj, slot: int, set_val: int) -> None:
    """Set: holder = obj.  Clear: holder = holder * (holder != obj)."""
    if set_val:
        push_obj()
    else:
        conv.emit(OP_LDG, slot)
        conv.emit(OP_LDG, slot)
        push_obj()
        conv.emit(OP_NE)
        conv.emit(OP_MUL)
    conv.emit(OP_STG, slot)


def _emit_dyn_index(conv, obj_ref, obj_mi64: Optional[int], is_var: bool) -> bool:
    """Push (mug_id - MUG_DYN_OBJ_BASE) as the array index (0..4)."""
    if is_var:
        if not _emit_var_load(conv, obj_ref):
            return False
        conv._emit_word_value(MUG_DYN_OBJ_BASE)   # b=obj, a=base -> OP_SUB = b-a
        conv.emit(OP_SUB)
    else:
        conv._emit_word_value((obj_mi64 - MUG_DYN_OBJ_BASE) & 0xFFFF)
    return True


def emit_dyn_class_read(conv, obj_ref, obj_mi64, is_var, base_class) -> None:
    """Push the array bit (0 or mask) for (mug, class). Caller branches with
    OP_JZ/OP_JNZ per dyn_class_branch_is_jz()."""
    bitpos, _default = DYN_CLASS_BITS[base_class]
    _emit_dyn_index(conv, obj_ref, obj_mi64, is_var)
    conv.emit(OP_LDA_INDEXED, MUG_DYN_BASE & 0xFF, (MUG_DYN_BASE >> 8) & 0xFF)
    mask = 1 << bitpos
    conv.emit(OP_LDI, mask & 0xFF, (mask >> 8) & 0xFF)
    conv.emit(OP_BAND)


def dyn_class_branch_is_jz(base_class: int, class_byte: int) -> bool:
    """classOfIs skip-body branch: body runs when array_bit == (want XOR
    default); m = want XOR default; m==1 -> JZ (skip when bit clear), else JNZ.
    (want = class byte bit 7: set means "IS class N".)"""
    _bit, default = DYN_CLASS_BITS[base_class]
    want = 1 if (class_byte & 0x80) else 0
    return (want ^ default) == 1


def emit_dyn_class_write(conv, obj_ref, obj_mi64, is_var, base_class, class_byte) -> None:
    """setClass(mug, class_byte): array_bit = want XOR default (want = bit 7)."""
    bitpos, default = DYN_CLASS_BITS[base_class]
    want = 1 if (class_byte & 0x80) else 0
    new_bit = want ^ default
    mask = 1 << bitpos
    # read-modify: arr[idx] |= mask  (set)  or  arr[idx] &= ~mask  (clear)
    _emit_dyn_index(conv, obj_ref, obj_mi64, is_var)
    conv.emit(OP_LDA_INDEXED, MUG_DYN_BASE & 0xFF, (MUG_DYN_BASE >> 8) & 0xFF)
    if new_bit:
        conv.emit(OP_LDI, mask & 0xFF, (mask >> 8) & 0xFF)
        conv.emit(OP_BOR)
    else:
        inv = (~mask) & 0xFFFF
        conv.emit(OP_LDI, inv & 0xFF, (inv >> 8) & 0xFF)
        conv.emit(OP_BAND)
    # write back: value is on the stack; push index again; STA pops index,val
    _emit_dyn_index(conv, obj_ref, obj_mi64, is_var)
    conv.emit(OP_STA_INDEXED, MUG_DYN_BASE & 0xFF, (MUG_DYN_BASE >> 8) & 0xFF)


# --- Sentence-preposition class tier (SCUMM classes 1..4) -------------------
# SC_022 defines these four as VERBS — VerbOps(129,"in") (130,"with")
# (131,"on") (132,"to") — and SC_008 walks them over objA so SC_004 can decide
# whether "Use <obj>" commits immediately or waits for a second object.  The
# static answer is baked into class_table.bin (build_class_table promotes the
# real DOBJ bits 1..4 onto SCUMM64 classes 25..28), but eight MI1 objects have the
# tier GRANTED OR CLEARED at runtime and ROM cannot hold that.
#
# scumm2mi64.prep_overlay assigns each of them a slot; the live value is a
# 4-bit DELTA, XORed against the static bits by the engine's eval_classofis.
# The inverted encoding (same trick as MUG_DYN_CLASS above) means all-zero
# storage = "exactly the static tier", so nothing needs seeding at boot and a
# savegame written before the overlay existed keeps today's behaviour.
#
# The READ side needs no converter support at all: classOfIs already lowers to
# OP_CLASSOFIS for both shapes the game uses (SC_008's variable object, the
# galley OCs' VAR_ME), and the engine applies the delta there.  Only the WRITE
# side lives here.
# Loaded lazily: scumm2mi64/__init__ imports THIS module, so an import-time
# `import scumm2mi64.prep_overlay` here would put the module in sys.modules
# before `python3 -m scumm2mi64.prep_overlay` runs it as __main__ (runpy
# RuntimeWarning, and two live copies of its state).
_PREP_MAP = None


def classofis_bit_override(conv, obj_ref, obj_val, scumm_cls_vals,
                           class_bit_map, remap, label='LS') -> int:
    """Patch a just-emitted runtime OP_CLASSOFIS with the packed class bits.

    Call this immediately after emitting OP_CLASSOFIS for a VARIABLE object.
    The opcode reads class_table.bin out of cart ROM, which only ever holds
    the BOOT value of each class; every class scumm2mi64.class_alloc gave a
    runtime bit is mutated in a Var[] bit the engine's eval_classofis cannot
    see.  With a literal object the reader resolves to that bit directly
    (emit_bit_read); with a variable it used to keep the stale ROM answer.

    Returns the number of override candidates emitted (0 = nothing emitted,
    the static answer stands).

    Declined, with the static answer left alone, when:
      * the object is a literal (the caller already resolved the bit), or
      * there is not exactly one class byte (the AND of several conditions
        has no single bit to substitute), or
      * no object has a runtime bit for this base class, or
      * the object variable IS one of the scratch globals the override uses.
    """
    if obj_val is not None:
        return 0
    if len(scumm_cls_vals) != 1 or scumm_cls_vals[0] is None:
        return 0
    class_val = scumm_cls_vals[0]
    cands = var_class_read_candidates(class_bit_map, class_val, remap)
    if not cands:
        return 0
    # The override re-runs the object load once per candidate and uses
    # CONV_SCRATCH_1/2 as its own storage — an object variable living in one
    # of those would read back its own scratch. No converted script does this
    # (the scratch globals are converter-private), but fail safe, loudly.
    # _var_global_id already applies _global_remap, so this is the gid the
    # emitted LDG will actually carry.
    gid = _var_global_id(obj_ref)
    if gid in (CONV_SCRATCH_1, CONV_SCRATCH_2):
        print(f"    WARNING: {label} classOfIs(var-obj {obj_ref}, "
              f"[{class_val}]) runtime class-bit override SKIPPED — the "
              f"object variable aliases a converter scratch global; the "
              f"static ROM answer will be stale for {len(cands)} object(s)")
        return 0
    emit_var_class_bit_read_override(
        conv, lambda: _emit_var_load(conv, obj_ref), cands, class_val)
    return len(cands)


def _prep_map():
    global _PREP_MAP
    if _PREP_MAP is None:
        from scumm2mi64 import prep_overlay as _prep
        from game_paths import GamePaths as _PrepGamePaths
        _PREP_MAP = _prep.load_map(_PrepGamePaths().prep_overlay)
    return _PREP_MAP


def is_prep_class(base_class: int, obj_scumm: Optional[int]) -> bool:
    """Route this (obj, class) to the preposition overlay?  Only a LITERAL
    object that prep_overlay gave a slot — a variable object has no slot (the
    same limit the class-bit tier has) and keeps its DROPPED warning."""
    from scumm2mi64 import prep_overlay as _prep
    return (_prep.is_prep_class(base_class)
            and obj_scumm is not None
            and obj_scumm in _prep_map()['by_scumm'])


def prep_class_site(obj_scumm: int, base_class: int, set_val: int):
    """(gid, bit_pos, delta_bit) for one setClass on the tier.

    delta_bit = want XOR static: the stored nibble records how the live tier
    DIFFERS from class_table.bin, so clearing a class the object never had
    statically writes 0 (a no-op that still costs nothing to express)."""
    from scumm2mi64 import prep_overlay as _prep
    entry = _prep_map()['by_scumm'][obj_scumm]
    slot = entry['slot']
    static_bit = (entry['static_mask'] >> (base_class - 1)) & 1
    gid = _prep.global_index(_prep_map()['globals'], slot)
    return gid, _prep.bit_position(slot, base_class), set_val ^ static_bit


def emit_prep_class_write(conv, obj_scumm: int, base_class: int,
                          set_val: int) -> int:
    """setClass(obj, 1..4) → one packed-bit RMW on the overlay global.
    Returns the slot, for the build log."""
    from scumm2mi64.opcodes import OP_LDG, OP_LDI, OP_BOR, OP_BAND, OP_STG
    gid, bit_pos, delta_bit = prep_class_site(obj_scumm, base_class, set_val)
    mask = 1 << bit_pos
    conv.emit(OP_LDG, gid)
    if delta_bit:
        conv.emit(OP_LDI, mask & 0xFF, (mask >> 8) & 0xFF)
        conv.emit(OP_BOR)
    else:
        inv = (~mask) & 0xFFFF
        conv.emit(OP_LDI, inv & 0xFF, (inv >> 8) & 0xFF)
        conv.emit(OP_BAND)
    conv.emit(OP_STG, gid)
    return _prep_map()['by_scumm'][obj_scumm]['slot']


# Mapping of SCUMM indexed bases to RAM array addresses.
# Bases listed here use OP_LDA_INDEXED / OP_STA_INDEXED with a fixed RAM array.
# Bases NOT listed here (and < 256) use OP_LDG_INDEXED / OP_STG_INDEXED
# directly into vm_globals[], provided base + max_index < 256.
#
# An earlier nest-stack change mistakenly dropped 33152
# and 32773 here — the IR grep that "verified" them unused only sees
# the IR `type: "indexed", base: ...` form, which most converted scripts
# don't carry; the binary converter resolves the base→address inline so
# the LDA_INDEXED instructions in the bytecode reference $1DD0 / $1DC0
# directly (verified by greppping global_scripts.bin: 17 hits across
# SC_002, SC_004, SC_014, SC_061, SC_089, SC_090 and 11 others).
# Removing the mappings broke verb dispatch (SC_002 read a clobbered actor
# walk state, skipped the walk and printed "I can't reach it").
#
# 32820 ($1DE0) is the lone genuinely-unused base. The nest-stack
# region was relocated to occupy that 16-byte slot only.
# Table now per-game data → patches.json "indexed_array_map" (base gid ->
# SCUMM64 RAM address). MI1's entries, for the record:
#     249:   0x1DB0  # Verb slot mapping — base+8=257 overflows globals
#     33152: 0x1DC0  # Dialogue choice tracking
#     32773: 0x1DD0  # Actor walk state — read by SC_002, the sentence script
    # MI1's insult-fight active-pool table.  SC_157/SC_158 write
    # `Var[309 + Local[1]] = insult_id` while scanning learned-insult
    # bits; SC_72 (insult dialog) and SC_86 (response dialog) then read
    # `Var[309 + Local[0]]` to pick which insult to load.  Without this
    # mapping, the `startScript(82, [Var[309+i]])` arg was silently
    # dropped (indexed base 309 unsupported → _emit_var_load returned
    # False → the start_script handler's elif-continue swallowed the
    # arg), so SC_82 always received Local[0]=0 and only the script's
    # `loadString(24, "")` init ran.  32-byte / 16-entry array; MI1's
    # realistic worst case is ~12 learned insults.
#     309:   0x170A  # Insult-fight active pool (16 entries x 2 B)
_INDEXED_ARRAY_MAP = {
    k: _game_config.parse_int(v)
    for k, v in _game_config.int_keyed('indexed_array_map').items()
}

# --- SCUMM local arrays: Local[n + Var[i]] (reader base 0x4000|n) ----------
# Plan_loom_ega_v3.md M2.9b.  OP_LDL_INDEXED / OP_STL_INDEXED (body in Bank 18
# ROMH, src/vm/conv_local_indexed.s) resolve Local[0..6] in the VM slot and
# Local[7..] in the slot's Local[7+] frame (ext_hi = 0, plan_vm_high_locals).


# --- Literal access to a RAM array's member (global_map.json) ----------------
# A global that lives in a RAM array has no table slot, so a literal Var[g] must
# reach the same storage as Var[base + i].  Rewriting the IR is the one place
# that covers every opcode: an indexed operand is already a shape all of them
# take.  set_var_range keeps its global `result`, it unrolls per element.
_ARRAY_MEMBERS = _game_config.array_members()


def array_member_ref(gid: int):
    """The indexed operand for a RAM array member, or None."""
    base = _ARRAY_MEMBERS.get(gid)
    if base is None:
        return None
    return {'type': 'indexed', 'base': base, 'from_literal': True,
            'index': {'type': 'literal', 'value': gid - base}}


def _lower_ref(o):
    if isinstance(o, dict):
        if o.get('type') == 'global' and o.get('id') in _ARRAY_MEMBERS:
            return array_member_ref(o['id'])
        return {k: _lower_ref(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_lower_ref(v) for v in o]
    return o


def lower_array_literals(insts):
    """insts with every literal global that lives in a RAM array rewritten."""
    if not _ARRAY_MEMBERS:
        return insts
    out = []
    for ins in insts:
        new = _lower_ref(ins)
        if ins.get('type') == 'set_var_range':
            new['result'] = ins.get('result')
        out.append(new)
    return out


def _is_local_array_base(base) -> bool:
    return isinstance(base, int) and 0x4000 <= base < 0x8000


def _local_array_ext(conv):
    """(ext_addr, ext_cnt) operands for Local[7..]: ext 0 = the slot's frame
    (ext_hi 0 is the VM's frame marker), cnt = the frame's local count; a
    script without a frame passes cnt 0 (elements >= 7 then read 0)."""
    if getattr(conv, 'has_frame', False):
        from scumm2mi64.high_locals import max_local, MAX_NATIVE_LOCAL
        return 0, max_local() - MAX_NATIVE_LOCAL
    return 0, 0


def _emit_local_array_op(conv, op, base, index_ref) -> bool:
    const = getattr(conv, 'const_local_arrays', None) or {}
    if base - 0x4000 in const:
        # Constant array (scumm2mi64/local_arrays.py): an inline table, no
        # storage.  Only reads reach here — a store disqualifies the array.
        assert op == OP_LDL_INDEXED, 'store into a constant local array'
        if not _emit_var_load(conv, index_ref):
            return False
        vals = const[base - 0x4000][1]
        conv.emit(OP_LDTAB, len(vals))
        # Table words are DATA: append raw so a $A0 byte is not mistaken for
        # OP_STOP by emit()'s first_stop_offset tracking.
        for v in vals:
            conv.bytecode.extend((v & 0xFF, (v >> 8) & 0xFF))
        return True
    if not _emit_var_load(conv, index_ref):
        return False
    ext, cnt = _local_array_ext(conv)
    conv.emit(op, (base - 0x4000) & 0xFF, ext & 0xFF, (ext >> 8) & 0xFF, cnt)
    return True


def _indexed_array_addr(base: int) -> Optional[int]:
    """Return the RAM array address for an indexed base, or None if it
    should use the globals array (OP_LDG_INDEXED).
    Returns -1 for unsupported/unknown high bases (caller should skip)."""
    if base in _INDEXED_ARRAY_MAP:
        return _INDEXED_ARRAY_MAP[base]
    if base >= 256 and _global_remap.get(base, base) <= 255:
        return None     # re-homed by global_remap: OP_LDG_INDEXED, remapped base
    if base >= 256:
        # Unknown high base — not allocated, can't convert
        return -1
    # Low base — check if it could overflow globals (base + 8 > 255)
    if base + 8 > 255:
        import sys
        print(f"WARNING: indexed base {base} may overflow globals (base+8={base+8})", file=sys.stderr)
    return None


def _indexed_supported(v) -> bool:
    """Check if an indexed variable can be converted as a STORE target.
    Same resolution chain as _emit_var_store / _emit_var_load:
    _INDEXED_ARRAY_MAP > bit-array (>= 0x8000) > globals via _indexed_array_addr."""
    if not isinstance(v, dict) or v.get('type') != 'indexed':
        return False
    base = v.get('base', 0)
    if base in _INDEXED_ARRAY_MAP:
        return True
    if base >= 0x8000:
        return True  # OP_STBITVAR_V handles this
    if _is_local_array_base(base):
        return True  # OP_STL_INDEXED
    addr = _indexed_array_addr(base)
    return addr != -1


def _emit_var_store_check(conv, v):
    """Check if a var store would succeed (dry-run, no emit).
    MUST stay in sync with _emit_var_store's caps (currently 7 locals / 256
    globals after the Phase 3 pre-req expansion)."""
    gid = _var_global_id(v)
    if gid is not None:
        return gid <= 255
    lid = _var_local_id(v)
    if lid is not None:
        return local_ok(conv, lid)
    if _indexed_supported(v):
        return True
    return False


# iMUSE commands that answer in VAR_SOUNDRESULT: get_sound_status, get_param,
# query_queue (ScummVM IMuseInternal::doCommand).
SOUND_KLUDGE_QUERIES = frozenset({13, 256, 279})


# Commands the Format C player runs when a marker fires (src/snd/fmtc_core.s).
_RELAY_QUEUED = frozenset({8, 9, 262, 263, 264, 268, 269})


def _relay_inner(args):
    """A command the player can run from its queue, with the cart's sound id, or None.
    Only jump hooks, and only fades to nothing, their time made a release nibble: the SID
    has no per-voice volume, so a song faded to another level plays on as it was."""
    cmd = _var_literal(args[0])
    if cmd not in _RELAY_QUEUED or len(args) < 2:
        return None
    if cmd == 269:
        target = _var_literal(args[2]) if len(args) == 4 else None
        time = _var_literal(args[3]) if len(args) == 4 else None
        if target != 0 or time is None:
            return None
        return [args[0], _sound_id_arg(args[1]), fade_nibble(time)]
    if cmd == 264:                  # a scan lands where a jump does, if the build knows where
        if len(args) != 5 or None in [_var_literal(a) for a in args[2:]]:
            return None
        return [263, _sound_id_arg(args[1])] + list(args[2:])
    if cmd == 268 and (len(args) != 4 or _var_literal(args[2]) != 0):
        return None
    return [args[0], _sound_id_arg(args[1])] + list(args[2:])


def _sound_id_arg(v):
    lit = _var_literal(v)
    return v if lit is None else _game_config.sound_id(lit)


def _relay_args(args):
    """soundKludge args for "relay" mode, ids remapped; None drops the call."""
    cmd = _var_literal(args[0])
    if cmd in SOUND_KLUDGE_QUERIES:
        if cmd == 13:
            return [args[0], _sound_id_arg(args[1])]
        if cmd == 256:              # the beat and the jump hook need the song and the param
            return [args[0], _sound_id_arg(args[1]), args[2]] if len(args) > 2 else None
        return args[:1]
    if cmd == 11:                   # stop all
        return args[:1]
    if cmd in _RELAY_QUEUED:
        return _relay_inner(args)
    if cmd == 270:
        return [args[0], _sound_id_arg(args[1])] + list(args[2:])
    if cmd == 272:
        return args[:1]
    if cmd == 271:
        if _var_literal(args[1]) in (-1, 0xFFFF):   # the reader's words are unsigned
            return args[:2]
        inner = _relay_inner(list(args[1:]))
        return None if inner is None else [args[0]] + inner
    return None                     # part toggles, volumes, loops: ignored


def _emit_sound_kludge_direct(conv, args):
    """[8, id] and [9, id]: the same OP_SOUND_CMD as startSound and stopSound."""
    cmd = SND_CMD_START if _var_literal(args[0]) == 8 else SND_CMD_STOP
    lit = _var_literal(args[1])
    if lit is not None:
        conv.emit(OP_SOUND_CMD, cmd, lit & 0xFF, (lit >> 8) & 0xFF)
        return True
    gid = _var_global_id(args[1])
    if gid is not None and gid <= 255:
        conv.emit(OP_SOUND_CMD, 0x80 | cmd, gid & 0xFF, 0)
        return True
    return False


def _sound_kludge_start_id(args):
    """The song operand of [8, id] or of [271, 8, id] (start, queued for a
    marker), else None."""
    cmd = _var_literal(args[0])
    if cmd == 8 and len(args) == 2:
        return args[1]
    if cmd == 271 and len(args) == 3 and _var_literal(args[1]) == 8:
        return args[2]
    return None


def _emit_sound_kludge_start(conv, song):
    """Start a song now: the same OP_SOUND_CMD as startSound.  Only literals and
    plain globals, like the OC startSound path; anything else is dropped, as
    every other command in this mode is."""
    lit = _var_literal(song)
    if lit is not None:
        sid = _game_config.sound_id(lit)
        conv.emit(OP_SOUND_CMD, SND_CMD_START, sid & 0xFF, (sid >> 8) & 0xFF)
        return True
    gid = _var_global_id(song)
    if gid is not None and gid <= 255:
        conv.emit(OP_SOUND_CMD, 0x80 | SND_CMD_START, gid & 0xFF, 0)
        return True
    return False


def emit_sound_kludge(conv, inst):
    """soundKludge(args) -> [args] OP_SOUND_KLUDGE n, per game.json
    dialect.sound_kludge.  queries_only keeps just the commands that answer in
    VAR_SOUNDRESULT: the stub stores the answer at once, so their [-1] flush
    has nothing left to do, and only status reads an operand (get_param and
    query_queue answer 0, whatever they ask about: MI2's SC_147 asks about a
    song in Var[594], which has no slot on part1).  Returns True if anything
    was emitted."""
    args = inst.get('args') or []
    if not args:
        return False
    mode = _game_config.sound_kludge_mode()
    if mode == 'relay':
        args = _relay_args(args)
        if args is None:
            return False
        if _var_literal(args[0]) == 11:
            conv.emit(OP_SOUND_CMD, SND_CMD_STOPALL, 0, 0)
            return True
        if _var_literal(args[0]) in (8, 9):
            return _emit_sound_kludge_direct(conv, args)
    if mode in ('queries_only', 'queries_and_starts'):
        cmd = _var_literal(args[0])
        if mode == 'queries_and_starts':
            start = _sound_kludge_start_id(args)
            if start is not None:
                return _emit_sound_kludge_start(conv, start)
        if cmd not in SOUND_KLUDGE_QUERIES:
            return False
        args = args[:2] if cmd == 13 else args[:1]
        if cmd == 13:
            song = _var_literal(args[1]) if len(args) > 1 else None
            if song is not None:
                args = [args[0], _game_config.sound_id(song)]
    if len(args) > 8:
        raise ValueError(f"soundKludge with {len(args)} args: the eval stack "
                         "holds 8")
    if not all(_emit_var_load_check(conv, a) for a in args):
        import sys
        print(f"    Warning: soundKludge args unresolvable ({args}); dropped",
              file=sys.stderr)
        return False
    for a in args:
        _emit_var_load(conv, a)
    conv.emit(OP_SOUND_KLUDGE, len(args))
    return True


def _emit_var_load_check(conv, v):
    """Check if a var load would succeed (dry-run, no emit).

    Mirrors _emit_var_load's success conditions exactly.  Used as preflight
    by handlers that emit a sequence of loads/stores so that a later failure
    cannot leave a half-emitted operand on the eval stack with no consumer.
    """
    # Constant propagation always succeeds (LDI is unconditional)
    const_key = getattr(conv, '_constant_var', None)
    if const_key is not None:
        vkey = (v.get('type'), v.get('id')) if isinstance(v, dict) else None
        if vkey == const_key[0]:
            return True
    # Literal: always succeeds (_emit_word_value is unconditional)
    if _var_literal(v) is not None:
        return True
    gid = _var_global_id(v)
    if gid is not None:
        return gid <= 255 or gid in _global_constants
    lid = _var_local_id(v)
    if lid is not None:
        return local_ok(conv, lid)
    bid = _var_bit_id(v)
    if bid is not None:
        var_idx, _ = bit_to_var_and_bit(bid)
        return var_idx <= 255
    # Indexed: see _emit_var_load for resolution order.  Same priority chain:
    #   _INDEXED_ARRAY_MAP > bit-array base >= 0x8000 > _indexed_array_addr
    if isinstance(v, dict) and v.get('type') == 'indexed':
        base = v.get('base', 0)
        if base in _INDEXED_ARRAY_MAP:
            return _emit_var_load_check(conv, v.get('index', {}))
        if base >= 0x8000 or _is_local_array_base(base):
            return _emit_var_load_check(conv, v.get('index', {}))
        if _indexed_array_addr(base) == -1:
            return False
        return _emit_var_load_check(conv, v.get('index', {}))
    return False


# ---------------------------------------------------------------------------
# Actor classes (docs/architecture.md, "Actor placement snap and the
# IgnoreBoxes class").  SCUMM keeps classes 20
# NeverClip / 21 AlwaysClip / 22 IgnoreBoxes in _classData like any other,
# but the ENGINE reads them, and a v3/v4 setClass of 21/22 also sets the
# actor's _forceClip / _ignoreBoxes (ScummVM putClass -> classChanged; class
# 0 resets both).  OP_ACTOR_CLASS keeps all of it in the per-actor
# VM_ACTOR_CLASS byte, with the actor taken off the eval stack, so a literal,
# global or local target is one path.  The VM's masks are the v3/v4 shape;
# a v5 game gets only NeverClip (its 21/22 are plain class bits).
# ---------------------------------------------------------------------------
ACTOR_CLASS_BASES = (20, 21, 22)
ACTOR_CLASS_VAR = 0x7F      # class byte popped from the eval stack
ACTOR_CLASS_QUERY = 0x40    # | base: classOfIs, pushes 0/1


def _actor_class_side_effect() -> bool:
    return _game_config.scumm_version() <= 4


def is_actor_class_byte(c: int) -> bool:
    """setClass class byte that OP_ACTOR_CLASS carries: 0 or +-20..22."""
    if not _actor_class_side_effect():
        return (c & 0x7F) == 20
    return c == 0 or (c & 0x7F) in ACTOR_CLASS_BASES


def is_actor_target(obj_ref) -> bool:
    """A literal actor id, or a variable (the VM ignores ids >= 16)."""
    lit = _var_literal(obj_ref)
    return lit is None or 0 <= lit < _game_config.num_actors()


# Dynamic ego (game.json "ego".dynamic; docs/plans/plan_zak_fmtowns_v3.md section 2):
# the literal-only actor/owner operands (WAIT_ACTOR, GETACTROOM,
# GETACTWALKBOX, FOLLOWCAM, SETOWN_VAR) take EGO_OPERAND_POP = "pop it from the
# eval stack", like GETINVCOUNT's INV_OPERAND_POP.  The VM knows the form only
# in a GAME_EGO_DYNAMIC build.
EGO_OPERAND_POP = 0xFF


def is_fixed_ego(ref) -> bool:
    """ref is Var[1] (VAR_EGO) in a game whose ego is always actor 1."""
    return _var_global_id(ref) == 1 and not _game_config.ego_dynamic()


def emit_sentence_push(conv, verb_ref, obj_a_ref, obj_b_ref, remap) -> bool:
    """dialect "sentence_stack": doSentence with variable operands.  Pushes
    verb, objA, objB and emits OP_DO_SENTENCE_ARGS with verb $FF = "operands
    on the eval stack".  False (nothing emitted) in any other game or when an
    operand cannot be loaded."""
    if not _game_config.dialect_flag('sentence_stack'):
        return False
    from scumm2mi64.opcodes import OP_DO_SENTENCE_ARGS
    if not all(_emit_var_load_check(conv, r)
               for r in (verb_ref, obj_a_ref, obj_b_ref)):
        return False
    _emit_var_load(conv, verb_ref)
    _emit_obj_load(conv, obj_a_ref, remap)
    _emit_obj_load(conv, obj_b_ref, remap)
    conv.emit(OP_DO_SENTENCE_ARGS, 0xFF, 0, 0, 0, 0)
    return True


# ScummVM Actor::initActor _width, for getActorWidth (dialect
# "actor_width_default": the game has no actorOps Width).
ACTOR_WIDTH_DEFAULT = 24


def emit_popped_actor(conv, ref, *op, opt_in: bool = False) -> bool:
    """Dynamic ego: load a variable actor and emit `op` with the POP operand.
    False (nothing emitted) in any other game, for a literal, or for an
    operand that cannot be loaded.  `opt_in`: the caller's script is listed
    in patches.json get_actor_room_pop, so a game without a dynamic ego
    takes the POP form there too (the VM compiles it in for that game:
    GAME_GETACTOR_POP)."""
    if (not (opt_in or _game_config.ego_dynamic())
            or _var_literal(ref) is not None):
        return False
    if not _emit_var_load_check(conv, ref) or not _emit_var_load(conv, ref):
        return False
    conv.emit(*op, EGO_OPERAND_POP)
    return True


def emit_actor_class(conv, obj_ref, cls) -> bool:
    """setClass(obj_ref, [cls]) on an actor: push the actor, OP_ACTOR_CLASS.

    `cls` is a literal class byte, or a variable ref (the class is pushed
    too, VAR form; v3/v4 only).  Returns False (nothing emitted) when an
    operand cannot be loaded."""
    var_cls = not isinstance(cls, int)
    if var_cls and not _actor_class_side_effect():
        return False
    if not _emit_var_load_check(conv, obj_ref):
        return False
    if var_cls and not _emit_var_load_check(conv, cls):
        return False
    _emit_var_load(conv, obj_ref)
    if var_cls:
        _emit_var_load(conv, cls)
        conv.emit(OP_ACTOR_CLASS, ACTOR_CLASS_VAR)
    else:
        conv.emit(OP_ACTOR_CLASS, cls & 0xFF)
    return True


def emit_actor_class_query(conv, obj_val: int, cls_val: int) -> bool:
    """classOfIs(actor, [cls]) for a literal actor and an actor class: push
    the actor and OP_ACTOR_CLASS's query form, which pushes the class bit
    (non-zero = set, the emit_bit_read convention).  False = not applicable,
    nothing emitted."""
    if (cls_val == 0 or not is_actor_class_byte(cls_val)
            or not 0 <= obj_val < _game_config.num_actors()):
        return False
    conv._emit_word_value(obj_val)
    conv.emit(OP_ACTOR_CLASS, ACTOR_CLASS_QUERY | (cls_val & 0x1F))
    return True


def _unemittable_reason(conv, v):
    """Return a human-readable reason a var ref cannot be emitted, or None.

    Every caller of _emit_var_load / _emit_var_store treats a False return as
    "silently skip this instruction".  That is how the room-14 cooking pot lost
    BOTH of its Var[259] guards (unmapped SCUMM global > 255): the handler kept
    its body but dropped the branch that gated it, so "use X with pot" always
    printed the pot-is-full refusal.  Dropping a construct is sometimes the only
    option, but it must never be invisible — call this and print the reason.
    """
    if not isinstance(v, dict):
        return None
    gid = _var_global_id(v)
    if gid is not None and gid > 255 and gid not in _global_constants:
        return (f"SCUMM Global[{v.get('id')}] -> SCUMM64 Var[{gid}] > 255 "
                f"(add a slot to patches.json global_remap; the clean low "
                f"slots are nearly exhausted — see "
                f"docs/plans/plan_high_global_overflow_page.md)")
    lid = _var_local_id(v)
    if lid is not None and not local_ok(conv, lid):
        return (f"Local[{lid}] past this script's storage (Local[0..6], or "
                f"Local[0..max_local] once high_locals gives it a frame)")
    bid = _var_bit_id(v)
    if bid is not None:
        var_idx, _ = bit_to_var_and_bit(bid)
        if var_idx > 255:
            return f"Bit[{bid}] packs into SCUMM64 Var[{var_idx}] > 255"
    if v.get('type') == 'indexed':
        base = v.get('base', 0)
        if (base not in _INDEXED_ARRAY_MAP and base < 0x8000
                and not _is_local_array_base(base)
                and _indexed_array_addr(base) == -1):
            return (f"indexed Var[{base} + i]: base has no SCUMM64 home "
                    f"(patches.json indexed_array_map / global_remap)")
        return _unemittable_reason(conv, v.get('index', {}))
    return None


def warn_dropped(where, off, itype, conv, *refs):
    """Print one WARNING naming the construct dropped and why.  `where` is a
    script label (e.g. "obj 176 verb 8"), `off` the SCUMM bytecode offset."""
    reasons = [r for r in (_unemittable_reason(conv, v) for v in refs) if r]
    if not reasons:
        reasons = ['operand not representable in MI64 bytecode']
    print(f"    WARNING: DROPPED {itype} at {where} offset {off}: "
          + "; ".join(dict.fromkeys(reasons)))


def emit_lights(conv, inst, where) -> None:
    """lights(a, b, c) for a game declaring game.json "lights"
    (docs/archive/plan_lights.md §4.1).  c == 0 is ScummVM o5_lights'
    VAR(VAR_CURRENT_LIGHTS) = a, literal or variable a; the engine's lights
    watcher notices the change and redraws (ScummVM's _fullRedraw).  The
    c == 1 flashlight-size form is used by no supported game: dropped with a
    WARNING.  Var[9] is never global-remapped (gen_game_limits checks)."""
    a, c = inst.get('a', {}), inst.get('c', 0)
    if c != 0:
        print(f"    WARNING: DROPPED lights size form at {where} offset "
              f"{inst.get('offset')}: lights({a}, {inst.get('b')}, {c}) "
              f"(flashlight resize, unsupported)")
        return
    if not _emit_var_load_check(conv, a):
        warn_dropped(where, inst.get('offset'), 'lights', conv, a)
        return
    _emit_var_load(conv, a)
    conv.emit(OP_STG, _game_config.var_current_lights())


def find_setboxflags_loop_unrolls(insts):
    """Detect canonical counted setBoxFlags loops in `insts`.

    Canonical SCUMM v4/v5 shape:
        move <var>, <A>                 ; <var> = Local[N] or Global[N], A literal
        set_box_flags(<var>, <F>)       ; <- LOOP TOP, F literal
        increment <var>
        cond_lt <var>, <B> -> LOOP_TOP  ; SCUMM isLess: jumps when <var> <= B

    The body of the loop executes for `<var>` taking values A, A+1, ..., B
    (count = B - A + 1).  ScummVM o5_isLess: `jumpRelative(b < a)`; ScummVM
    jumpRelative jumps when the cond is FALSE — so isLess(var, B) jumps when
    `B < var` is false, i.e. when `var <= B`.

    Returns (unroll_emits, skip_offsets) where:
      unroll_emits: Dict[int, List[Tuple[int, int]]]
          offset of the set_box_flags loop-top -> list of (box, flag) literal
          pairs to emit unrolled.
      skip_offsets: Set[int]
          instruction offsets of {move, set_box_flags, increment, cond_lt}
          that should be suppressed from normal emit (because the unroll
          replaces them).

    Constraints (defensive):
      - box and flag must be 0..255
      - 1 <= iteration count <= 32 (prevents pathological unroll explosion)
      - the set_box_flags offset must not be the target of any jump other
        than the back-edge cond_lt
    """
    unroll_emits = {}
    skip_offsets = set()
    if not insts:
        return unroll_emits, skip_offsets

    sbf_offsets_at = {}  # offset -> index, for the loop-top check
    other_targets = {}   # offset -> count of jumps to it (any direction)
    for i, inst in enumerate(insts):
        if inst.get('type') == 'set_box_flags':
            sbf_offsets_at[inst['offset']] = i

    for j, inst in enumerate(insts):
        for key in ('target', 'jump_target'):
            t = inst.get(key)
            if t is None:
                continue
            other_targets[t] = other_targets.get(t, 0) + 1

    for i, sbf in enumerate(insts):
        if sbf.get('type') != 'set_box_flags':
            continue
        box = sbf.get('box', {})
        val = sbf.get('val', {})
        if not isinstance(box, dict) or box.get('type') not in ('local', 'global'):
            continue
        if not isinstance(val, dict) or val.get('type') != 'literal':
            continue
        flag_value = val.get('value')
        if flag_value is None or not (0 <= flag_value <= 255):
            continue
        if i < 1 or i + 2 >= len(insts):
            continue
        mv = insts[i - 1]
        inc = insts[i + 1]
        cnd = insts[i + 2]
        if mv.get('type') != 'move':
            continue
        mvres = mv.get('result', {})
        mvval = mv.get('value', {})
        if (mvres.get('type') != box['type']
                or mvres.get('id') != box['id']):
            continue
        if mvval.get('type') != 'literal':
            continue
        start = mvval.get('value')
        if inc.get('type') != 'increment':
            continue
        incv = inc.get('var', {})
        if (incv.get('type') != box['type']
                or incv.get('id') != box['id']):
            continue
        if cnd.get('type') != 'cond_lt':
            continue
        cndv = cnd.get('var', {})
        cndval = cnd.get('value', {})
        if (cndv.get('type') != box['type']
                or cndv.get('id') != box['id']):
            continue
        if cndval.get('type') != 'literal':
            continue
        bound = cndval.get('value')
        if cnd.get('target') != sbf['offset']:
            continue
        if start is None or bound is None:
            continue
        if not (0 <= start <= 255) or not (0 <= bound <= 255):
            continue
        count = bound - start + 1
        if count < 1 or count > 32:
            continue
        # Only the back-edge cond_lt should target the SBF offset; bail out
        # if any other instruction also targets it.
        if other_targets.get(sbf['offset'], 0) > 1:
            continue

        unroll_emits[sbf['offset']] = [
            (b & 0xFF, flag_value & 0xFF) for b in range(start, bound + 1)
        ]
        skip_offsets.add(mv['offset'])
        skip_offsets.add(sbf['offset'])
        skip_offsets.add(inc['offset'])
        skip_offsets.add(cnd['offset'])

    return unroll_emits, skip_offsets


# An ownership walk is a 2-iteration pickup loop, not a frame family.  Keep the
# cap small and deliberate: every id an unroll produces has to be granted a
# COMPACT id by gen_object_defs_wholegame.py, and compact ids are scarce (11
# free as of 2026-09-12).  Raising this silently raises the pressure there.
OWNERSHIP_WALK_MAX_ITERS = 4


CLASS_PROBE_LOOP_MAX_ITERS = 8


def find_class_probe_loop_unrolls(insts):
    """Detect counted loops that probe a RANGE OF CLASSES over one object.

    MI1's SC_008 — the oracle SC_004 consults to decide whether "Use <obj>" is
    a complete sentence or needs a second object — is the whole family:

        move        Var[105], 0
        move        Local[1], 129           ; <- seed
        classOfIs(Local[0], [Local[1]])     ; <- LOOP TOP, VARIABLE class
        move        Var[105], Local[1]      ; body: remember which one matched
        increment   Local[1]
        unless (Local[1] > 132) goto TOP    ; o5_isLess back edge => cursor <= B

    SCUMM classes 1..4 are the sentence PREPOSITION tier and SC_022 defines
    them as verbs — VerbOps(129,"in") (130,"with") (131,"on") (132,"to") — so
    the value this loop leaves in Var[105] is the preposition's verb id, and 0
    means "no second object needed".

    SCUMM64's classOfIs takes LITERAL class bytes, so the class operand cannot be
    a variable.  _resolve_class_byte used to paper over that by constant-folding
    the cursor to its first-iteration value, justified by "subsequent iterations
    check the same SCUMM64 bit".  That is false: CLASS_REMAP sends 129/130/131/132
    to four DIFFERENT SCUMM64 bits (25/26/27/28), so the loop probed class 1 four
    times and never looked at 2, 3 or 4.  Unrolling is the honest fix — each
    iteration gets its own literal class, and the value stored on a match is the
    same preposition id the original would have left behind.

    Returns (unroll_emits, skip_offsets), same contract as the two unrollers
    above:
      unroll_emits: Dict[int, dict]  SEED offset -> {
          'obj':     the object ref, verbatim (literal or variable)
          'dst':     the ref the matching class value is stored into
          'classes': [A, A+1, ..., B]   raw SCUMM class bytes, caller remaps
      }
      skip_offsets: Set[int]  offsets of the five instructions replaced.

    Constraints (defensive — anything unrecognised is left alone):
      - the body is EXACTLY one `move <dst>, <cursor>`
      - the classOfIs skip target is the increment, and the back edge lands on
        the classOfIs, so the loop really is "probe, maybe record, next"
      - the loop top is the target of nothing but that back edge
      - 2..CLASS_PROBE_LOOP_MAX_ITERS iterations
      - the cursor is not read after the loop (an unroll leaves no exit value)
    """
    unroll_emits = {}
    skip_offsets = set()
    if len(insts) < 5:
        return unroll_emits, skip_offsets

    jump_target_counts = {}
    for inst in insts:
        for key in ('target', 'jump_target'):
            t = inst.get(key)
            if t is not None:
                jump_target_counts[t] = jump_target_counts.get(t, 0) + 1

    def _is_local(ref, lid):
        return (isinstance(ref, dict) and ref.get('type') == 'local'
                and ref.get('id') == lid)

    def _mentions_local(node, lid):
        if isinstance(node, dict):
            if node.get('type') == 'local' and node.get('id') == lid:
                return True
            return any(_mentions_local(v, lid) for v in node.values())
        if isinstance(node, list):
            return any(_mentions_local(v, lid) for v in node)
        return False

    for k in range(len(insts) - 4):
        seed, cof, body, inc, cmp_ = insts[k:k + 5]
        if seed.get('type') != 'move' or cof.get('type') != 'class_of_is':
            continue
        cursor = seed.get('result')
        if not (isinstance(cursor, dict) and cursor.get('type') == 'local'):
            continue
        lid = cursor.get('id')
        first = _var_literal(seed.get('value'))
        if first is None:
            continue
        classes = cof.get('classes') or []
        if len(classes) != 1 or not _is_local(classes[0], lid):
            continue
        if body.get('type') != 'move' or not _is_local(body.get('value'), lid):
            continue
        dst = body.get('result')
        if not (isinstance(dst, dict) and dst.get('type') in ('global', 'local')):
            continue
        if inc.get('type') != 'increment' or not _is_local(inc.get('var'), lid):
            continue
        if cmp_.get('type') != 'cond_lt' or not _is_local(cmp_.get('var'), lid):
            continue
        last = _var_literal(cmp_.get('value'))
        if last is None:
            continue
        # Shape: the probe skips the body, the back edge closes on the probe.
        if cof.get('target') != inc.get('offset'):
            continue
        if cmp_.get('target') != cof.get('offset'):
            continue
        if jump_target_counts.get(cof.get('offset'), 0) != 1:
            continue
        n_iter = last - first + 1
        if not (2 <= n_iter <= CLASS_PROBE_LOOP_MAX_ITERS):
            continue
        if any(_mentions_local(later, lid) for later in insts[k + 5:]):
            continue
        unroll_emits[seed['offset']] = {
            'obj': cof.get('obj'),
            'dst': dst,
            'classes': list(range(first, last + 1)),
        }
        for j in range(k, k + 5):
            skip_offsets.add(insts[j]['offset'])
    return unroll_emits, skip_offsets


def find_ownership_walk_unrolls(insts):
    """Detect counted object-id walks that take OWNERSHIP of their cursor.

    Canonical SCUMM v4/v5 shape (MI1's two banana piles, rooms 020 and 025):

        move Local[0], A                    ; A literal
        pickupObject(Local[0])              ; <- LOOP TOP
        setState(Local[0], S)               ; optional, S literal
        increment Local[0]
        unless (Local[0] > B) goto LOOP_TOP

    Ordinary object-id walks are ANIMATION FRAME FAMILIES — `drawObject(cursor)`
    over a stack of frames — and the id-space affinity rule
    rightly keeps every member OUT of the
    compact space, so that `++` still lands on the next frame after remapping.

    A walk that PICKS UP its cursor is the opposite case.  Each id has to be
    carryable, and only a compact id can be: obj_state[] stops at MAX_OBJECTS
    and `inventory[]` is a u8 array, so an identity-space id has nowhere to
    store an owner at all.  So the object must have a compact id to be carried
    and must not have one to be walked — the two rules collide.

    Unrolling dissolves the collision.  The `++` disappears, so affinity no
    longer constrains anything and each literal is remapped on its own; every
    downstream consumer (obj_state, the u8 inventory, the name lookup, the
    `Local[0] == n` tests in the room-021 feed handler) then works unchanged.
    Both loops are 2 iterations, so the unrolled bytecode is also smaller than
    the loop it replaces.

    gen_object_defs_wholegame.py recognises the SAME shape (over descumm text
    rather than parsed instructions) and exempts those ids from the id-walk
    eviction.  The two MUST stay in step: if the generator exempts a walk the
    converter does not unroll, the cursor `++` walks out of its family; if the
    converter unrolls one the generator still evicts, the pickups land on ids
    with no state slot.

    Returns (unroll_emits, skip_offsets), same contract as
    find_setboxflags_loop_unrolls:
      unroll_emits: Dict[int, dict]  loop-top offset -> {
          'ids':   [A, A+1, ..., B]      raw SCUMM ids, caller remaps
          'state': S or None             literal setState value, if present
      }
      skip_offsets: Set[int]  offsets of the instructions the unroll replaces.

    Constraints (defensive):
      - 2 <= iteration count <= OWNERSHIP_WALK_MAX_ITERS
      - the loop body is EXACTLY the pickup, optionally followed by one
        setState of the same cursor with a literal value — anything else and
        we do not understand the loop well enough to unroll it
      - the loop top must not be the target of any jump but the back edge
      - the cursor must not be read after the loop (its exit value is B+1,
        which an unroll does not leave behind)
    """
    unroll_emits = {}
    skip_offsets = set()
    if not insts:
        return unroll_emits, skip_offsets

    jump_target_counts = {}
    for inst in insts:
        for key in ('target', 'jump_target'):
            t = inst.get(key)
            if t is not None:
                jump_target_counts[t] = jump_target_counts.get(t, 0) + 1

    def _is_cursor(ref, cur):
        return (isinstance(ref, dict) and ref.get('type') == cur[0]
                and ref.get('id') == cur[1])

    def _reads_cursor(node, cur):
        if isinstance(node, dict):
            if node.get('type') == cur[0] and node.get('id') == cur[1]:
                return True
            return any(_reads_cursor(v, cur) for v in node.values())
        if isinstance(node, (list, tuple)):
            return any(_reads_cursor(v, cur) for v in node)
        return False

    for i, top in enumerate(insts):
        # --- loop top: pickupObject(<cursor>) / setOwnerOf(<cursor>, ...) ----
        if top.get('type') not in ('pickup_object', 'pickup_object2',
                                   'set_owner'):
            continue
        obj = top.get('obj', {})
        if not (isinstance(obj, dict) and obj.get('type') in ('local', 'global')
                and obj.get('id') is not None):
            continue
        cur = (obj['type'], obj['id'])
        # setOwnerOf's owner operand must be a literal — an unroll repeats it.
        if top.get('type') == 'set_owner':
            own = top.get('owner', {})
            if not (isinstance(own, dict) and own.get('type') == 'literal'):
                continue

        # --- seed: the immediately preceding `move <cursor>, A` -------------
        if i < 1:
            continue
        mv = insts[i - 1]
        if mv.get('type') != 'move' or not _is_cursor(mv.get('result'), cur):
            continue
        mvval = mv.get('value', {})
        if not (isinstance(mvval, dict) and mvval.get('type') == 'literal'):
            continue
        start = mvval.get('value')
        if start is None or start < 1:
            continue

        # --- body: optional setState(<cursor>, <literal>) -------------------
        j = i + 1
        state = None
        if j < len(insts) and insts[j].get('type') == 'set_state':
            ss = insts[j]
            if not _is_cursor(ss.get('obj'), cur):
                continue
            sv = ss.get('state', {})
            if not (isinstance(sv, dict) and sv.get('type') == 'literal'):
                continue
            state = sv.get('value')
            j += 1
        body = insts[i:j]

        # --- back edge: increment + cond_lt -> loop top ----------------------
        if j + 1 >= len(insts):
            continue
        inc, cnd = insts[j], insts[j + 1]
        if inc.get('type') != 'increment' or not _is_cursor(inc.get('var'), cur):
            continue
        if cnd.get('type') != 'cond_lt' or not _is_cursor(cnd.get('var'), cur):
            continue
        cndval = cnd.get('value', {})
        if not (isinstance(cndval, dict) and cndval.get('type') == 'literal'):
            continue
        bound = cndval.get('value')
        if bound is None or cnd.get('target') != top['offset']:
            continue

        count = bound - start + 1
        if count < 2 or count > OWNERSHIP_WALK_MAX_ITERS:
            continue
        if jump_target_counts.get(top['offset'], 0) > 1:
            continue

        # --- the cursor must be dead after the loop -------------------------
        # An unroll leaves no B+1 behind.  A later reassignment is fine (it
        # kills the value first); a later READ is not.
        dead = True
        for later in insts[j + 2:]:
            res = later.get('result')
            if _is_cursor(res, cur) and not _reads_cursor(
                    {k: v for k, v in later.items() if k != 'result'}, cur):
                break                       # reassigned before any read
            if _reads_cursor(later, cur):
                dead = False
                break
        if not dead:
            continue

        unroll_emits[top['offset']] = {
            'ids': list(range(start, bound + 1)),
            'state': state,
            'kind': top['type'],
            'owner': (top.get('owner', {}) or {}).get('value'),
        }
        skip_offsets.add(mv['offset'])
        for b in body:
            skip_offsets.add(b['offset'])
        skip_offsets.add(inc['offset'])
        skip_offsets.add(cnd['offset'])

    return unroll_emits, skip_offsets


def emit_ownership_walk_unroll(conv, info, remap, where=""):
    """Emit the literal burst that replaces one detected ownership walk.

    Shared by ls.py and oc.py so the two converters cannot drift (this file is
    littered with bugs that were "fixed in one converter only").

    Every unrolled id MUST land in the compact space — that is the entire point
    of the unroll, and gen_object_defs_wholegame.py is supposed to have left
    these ids eligible by recognising the same loop shape.  If one did not, the
    generator and the converter have drifted: raise, rather than emit a pickup
    onto an id with no obj_state slot.  That failure mode is invisible at build
    time and shows up as an item you can "take" but never carry.
    """
    from .game_config import max_objects
    max_obj = max_objects()
    for sid in info['ids']:
        mid = remap(sid)
        if not (0 < mid < max_obj):
            raise SystemExit(
                f"ownership-walk unroll {where}: scumm {sid} remaps to {mid}, "
                f"which is outside the compact space [1,{max_obj}) and so has "
                f"no obj_state slot to own.  gen_object_defs_wholegame.py must "
                f"give every id in an ownership walk a compact id — re-run it, "
                f"and check that its _CUR_OWN scan sees this loop.")
        if info['kind'] == 'set_owner':
            conv.emit(OP_SETOWN)
            conv.emit(mid & 0xFF)
            conv.emit(info['owner'] & 0xFF)
        else:
            conv.emit(OP_PICKUP)
            conv.emit(mid & 0xFF)
        if info['state'] is not None:
            conv.emit(OP_SETSTATE, mid & 0xFF, (mid >> 8) & 0xFF,
                      info['state'] & 0xFF)
    ids = info['ids']
    mapped = ','.join(str(remap(i)) for i in ids)
    tail = '' if info['state'] is None else f", setState {info['state']}"
    print(f"    ownership walk unrolled ({len(ids)} iter, scumm "
          f"{ids[0]}..{ids[-1]} -> {mapped}{tail})")


def emit_var_step(conv, v, op) -> bool:
    """`v++` / `v--` (op = OP_ADD / OP_SUB) for a variable OP_INCG/OP_DECG and
    the local form cannot name: a global the global map keeps in a RAM array
    or remaps above 255, a bit.  Load, +-1, store through the generic paths.
    Both increment handlers used to drop these SILENTLY, so MI2 room 8's
    LS_212 never advanced Var[317] (Wally's complaint counter, in a RAM
    array) and its yield-free retry loop spun forever after the first line.
    Returns False (emits nothing) when the variable has no storage."""
    if not (_emit_var_load_check(conv, v) and _emit_var_store_check(conv, v)):
        return False
    _emit_var_load(conv, v)
    conv._emit_word_value(1)
    conv.emit(op)
    _emit_var_store(conv, v)
    return True


def _emit_var_store(conv, v):
    """Emit bytecode to pop stack top into a variable.
    For indexed vars: stack has [..., VALUE].  We push INDEX on top,
    then emit OP_STG_INDEXED / OP_STA_INDEXED (which pops index, then value)."""
    gid = _var_global_id(v)
    if gid is not None:
        if gid > 255:
            return False
        conv.emit(OP_STG, gid)
        return True
    lid = _var_local_id(v)
    if lid is not None:
        if not local_ok(conv, lid):
            return False
        conv.emit(OP_STL, lid)
        return True
    # Indexed variable store: push index on top of value, then emit store opcode.
    # Resolution mirrors _emit_var_load:
    #   _INDEXED_ARRAY_MAP > bit-array (>= 0x8000) > globals < 256 > fail
    if isinstance(v, dict) and v.get('type') == 'indexed':
        base = v.get('base', 0)
        index_ref = v.get('index', {})
        if base in _INDEXED_ARRAY_MAP:
            arr_addr = _INDEXED_ARRAY_MAP[base]
            if not _emit_var_load(conv, index_ref):
                return False
            conv.emit(OP_STA_INDEXED, arr_addr & 0xFF, (arr_addr >> 8) & 0xFF)
            return True
        if _is_local_array_base(base):
            return _emit_local_array_op(conv, OP_STL_INDEXED, base, index_ref)
        if base >= 0x8000:
            bit_base = map_bit(base - 0x8000)
            if bit_base > 0xFFFF:
                return False
            if not _emit_var_load(conv, index_ref):
                return False
            conv.emit(OP_STBITVAR_V, bit_base & 0xFF, (bit_base >> 8) & 0xFF)
            return True
        arr_addr = _indexed_array_addr(base)
        if arr_addr == -1:
            return False
        if not _emit_var_load(conv, index_ref):
            return False
        if arr_addr is not None:
            conv.emit(OP_STA_INDEXED, arr_addr & 0xFF, (arr_addr >> 8) & 0xFF)
        else:
            # Apply global remap so indexed writes land in SCUMM64's
            # allocated remap target zone, not the Bit[N] packing range
            # Var[140..175].  MI64_DLG_SLOT was moved to Var[196] so the
            # contiguous remap of SCUMM 165..170 → SCUMM64 185..190 doesn't
            # collide.
            remapped_base = _global_remap.get(base, base)
            conv.emit(OP_STG_INDEXED, remapped_base & 0xFF)
        return True
    return False


_LAYOUT_PADDING = re.compile('(?<=[^ \x01' + chr(NEWLINE_MARKER) +
                             chr(WAIT_MARKER) + ']) {3,}(?=[^ ])')


def collapse_layout_padding(text: str) -> str:
    """Collapse a run of 3+ spaces INSIDE a line to one space.

    The original games pad some lines (MI1 dialogue choices: "...man on the
    <6 spaces>opposite corner?") so their own proportional-font wrap breaks
    at a chosen word.  SCUMM64 re-wraps in fixed 8 px cells, so the padding
    lands mid-line as a visible gap, both in printed text and in the
    dialogue picker.  Only interior runs go: indentation at the start of a
    line (MI1's Keelhaul definition, Stan's "-Stan" signature) is kept, as
    are the double spaces after a full stop.  A space that is a var
    escape's index byte (0x01 + index) never starts a run.
    """
    return _LAYOUT_PADDING.sub(' ', text)


# Rows in one message page: romcall.h MSG_MAX_ROWS / bmptext.h MAX_MSG_ROWS
# (the background save window).  A longer message is split into pages.
TEXT_PAGE_ROWS = 5
# Widest line widen_overflowing_page lays out (the screen is 40 cells).
WIDE_TEXT_COLS = 38


def runtime_wrap_rows(text: str, wrap_col: int) -> int:
    """Rows rom_bmptext_segment draws for `text` (no wait markers): each line
    between NEWLINE_MARKERs breaks at its first space at or past `wrap_col`
    that is followed by a non-space."""
    rows = 0
    for line in text.split(chr(NEWLINE_MARKER)):
        rows += 1
        i = 0
        while i < len(line):
            if (line[i] == ' ' and i >= wrap_col and i + 1 < len(line)
                    and line[i + 1] != ' '):
                rows += 1
                line = line[i + 1:]
                i = 0
            else:
                i += 1
    return rows


def widen_overflowing_page(text: str, wrap_col: int) -> str:
    """Lay out a message that would spill onto a second page in wide lines.

    The runtime wraps at the first space past `wrap_col` (MI1: 25) and pages
    every TEXT_PAGE_ROWS rows, so a long caption ends as five rows plus a
    second page with a stray word: MI1's SC_118 "Having just returned from
    Melee..." paragraph showed "anchor." on its own, briefly.  The original
    shows it as one block of full-width lines.  Such a message is broken here
    at the narrowest width (<= WIDE_TEXT_COLS) that still fits one page, and
    marked WIDE_TEXT_MARKER so the runtime leaves those lines alone.  Every
    message that fits one page is untouched.  Messages with wait markers or
    var escapes (whose width is only known at run time) are left as they are.
    """
    if (chr(WAIT_MARKER) in text or '\x01' in text
            or runtime_wrap_rows(text, wrap_col) <= TEXT_PAGE_ROWS):
        return text
    for cols in range(wrap_col + 1, WIDE_TEXT_COLS + 1):
        wide = wrap_message(text, cols)
        if wide.count(chr(NEWLINE_MARKER)) + 1 <= TEXT_PAGE_ROWS:
            return chr(WIDE_TEXT_MARKER) + wide
    return text


def wrap_message(text: str, cols: int) -> str:
    """Break every line of a message that is longer than `cols` cells at its
    last space that fits (plan_loom_ega_v3.md M5.9).

    SCUMM v3 has no automatic word wrap: the game breaks its lines itself
    and ScummVM only clamps at the screen edge.  SCUMM64's font is a fixed 8 px
    cell, so 41 of Loom's 1640 lines (41-44 characters, sized for a
    proportional font) would lose their tails at column 40.  A line that
    fits is left exactly as the game wrote it.  A line is a run between
    NEWLINE_MARKER / WAIT_MARKER; a var escape (ESCAPE_MARKER + var index)
    counts as its two bytes.
    """
    out = []
    line = ''
    for ch in text + chr(0):
        if ch in (chr(NEWLINE_MARKER), chr(WAIT_MARKER), chr(0)):
            while len(line) > cols:
                cut = line.rfind(' ', 0, cols + 1)
                if cut <= 0:
                    break           # one word wider than the screen: clamp
                out.append(line[:cut] + chr(NEWLINE_MARKER))
                line = line[cut + 1:]
            out.append(line)
            if ch != chr(0):
                out.append(ch)
            line = ''
        else:
            line += ch
    return ''.join(out)

