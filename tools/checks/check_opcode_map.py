#!/usr/bin/env python3
"""check_opcode_map.py — static validator for the MI64 opcode map.

Catches the two collision classes that produced the road-49 "stuck after the
insult-fight dialogue" bug (cursor ops 0x6E/0x76 shadowing the PUTACT/WALKOBJ
var-form encodings) and the 0x53/0x54 near-miss it almost shipped with.

Checks
------
  1. Duplicate OP_ constant values in opcodes.py (two names -> one byte).
  2. Duplicate keys in util.py OPCODE_SIZES — Python silently keeps the LAST
     entry, so `0x6E: 6` (PUTACT var x+y) shadowed by `OP_CURSOR_SOFT_ON: 1`
     made the message-id scanner read 0x6E as 1 byte and desync.  Source-level
     duplicate detection is the only way to see this.
  3. Duplicate `#define OP_x 0xNN` values in vm_rom.c.  The dispatch chain is
     a linear if/else, so two names for one byte means the EARLIER branch wins
     and the later opcode is unreachable — silently.  That is how
     OP_ACTORFROMPOS_V (0x35) was swallowed whole by
     OP_GETINVCOUNT: room 002's LS_203 read the click as an inventory count,
     mis-advanced the PC by 2 instead of 5, and the monkey was unclickable.

  4. Converter/VM disagreement: an OP_ name defined in BOTH opcodes.py and
     vm_rom.c must carry the same value, or the converter emits one byte and
     the VM decodes another.

  5. Var-form reachability: the VM dispatches a base op's variable-argument
     forms with `(CACHED_OP & 0x1F) == base`.  Any *exact-match* opcode
     (`CACHED_OP == X`) whose low-5-bits hit such a var-base — and that the
     var-base handler does NOT explicitly exclude — is claimed by two handlers.
     This is exactly why 0x6E (& 0x1F == 0x0E PUTACT) and 0x76 (& 0x1F == 0x16
     WALKOBJ) mis-decoded SC_111's putActor, and why 0x53/0x54 (-> ACTOROPS /
     PRINT bases) would have re-collided.

Exit status: 0 = clean, 1 = collision(s) found.  Run from the repo root, or
pass --root <dir>.  Wired into src/Makefile as a hard pre-build gate.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import os
import re
import sys

OPCODES_PY = "tools/convert/scumm2mi64/opcodes.py"
UTIL_PY = "tools/convert/scumm2mi64/util.py"
VM_ROM_C = "src/vm/vm_rom.c"


def _read(root, rel):
    with open(os.path.join(root, rel)) as f:
        return f.read()


def parse_op_constants(text):
    """name -> value for every `OP_xxx = 0xNN` / `VERB_xxx = 0xNN` in opcodes.py.

    Returns (name2val, dup_errors).  dup_errors lists names that reuse a value
    already taken by another (non-alias) constant.
    """
    name2val = {}
    val2names = {}
    errors = []
    for m in re.finditer(r'^\s*([A-Z][A-Z0-9_]*)\s*=\s*0x([0-9A-Fa-f]{1,2})\b', text, re.M):
        name, val = m.group(1), int(m.group(2), 16)
        name2val[name] = val
        # Only top-level OP_ opcodes share one dispatch namespace.  VERB_* /
        # WAIT_* are sub-opcodes (dispatched *after* a verbOps/wait opcode) and
        # legitimately reuse top-level values, so they don't go in the dup set.
        if name.startswith("OP_") and not name.endswith("_BASE"):
            val2names.setdefault(val, []).append(name)
    for val, names in val2names.items():
        if len(names) > 1:
            errors.append("duplicate OP_ opcode value 0x%02X shared by: %s"
                          % (val, ", ".join(names)))
    return name2val, errors


def _resolve(token, name2val):
    token = token.strip()
    if re.fullmatch(r'0x[0-9A-Fa-f]{1,2}', token):
        return int(token, 16)
    return name2val.get(token)


def parse_opcode_sizes(text, name2val):
    """Extract the OPCODE_SIZES dict body and return (entries, dup_errors).

    entries: list of (opcode_value, key_token, size).  dup_errors flags any
    opcode value that appears as a key more than once (the silent shadow).
    """
    start = text.index("OPCODE_SIZES")
    brace = text.index("{", start)
    depth, i = 0, brace
    while i < len(text):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                break
        i += 1
    body = text[brace + 1:i]

    entries = []
    for m in re.finditer(r'^\s*(0x[0-9A-Fa-f]{1,2}|[A-Z][A-Z0-9_]*)\s*:\s*\d+', body, re.M):
        key = m.group(1)
        val = _resolve(key, name2val)
        size = int(re.search(r':\s*(\d+)', m.group(0)).group(1))
        if val is not None:
            entries.append((val, key, size))

    seen = {}
    errors = []
    for val, key, size in entries:
        if val in seen:
            pkey, psize = seen[val]
            errors.append(
                "OPCODE_SIZES key 0x%02X defined twice: `%s: %d` then `%s: %d` "
                "(Python keeps the last -> size %d wins, shadowing the other)"
                % (val, pkey, psize, key, size, size))
        else:
            seen[val] = (key, size)
    return entries, errors


def parse_vm_defines(text):
    """name -> value for every `#define OP_xxx 0xNN` in vm_rom.c.

    Returns (name2val, dup_errors).  The dispatch chain is a linear if/else on
    CACHED_OP, so a value claimed by two names is decided by SOURCE ORDER: the
    first `CACHED_OP == <name>` branch wins and the other opcode can never run.
    The error names the winner so the fix is obvious.
    """
    name2val = {}
    val2names = {}
    for m in re.finditer(r'^#define\s+(OP_[A-Z0-9_]+)\s+(0x[0-9A-Fa-f]{1,2})\b',
                         text, re.M):
        name, val = m.group(1), int(m.group(2), 16)
        if name.endswith("_BASE"):
            continue          # var-form bases are matched by mask, not equality
        name2val[name] = val
        val2names.setdefault(val, []).append(name)

    errors = []
    for val, names in sorted(val2names.items()):
        if len(names) < 2:
            continue
        # Which branch does the linear if/else reach first?
        order = []
        for n in names:
            m = re.search(r'CACHED_OP\s*==\s*%s\b' % re.escape(n), text)
            order.append((m.start() if m else len(text), n))
        order.sort()
        winner = order[0][1]
        losers = [n for _, n in order[1:]]
        errors.append(
            "duplicate #define value 0x%02X shared by: %s. The dispatch chain "
            "reaches %s first, so %s can NEVER run. Give the newer opcode a "
            "byte no other handler claims."
            % (val, ", ".join(names), winner, " / ".join(losers)))
    return name2val, errors


def check_value_agreement(conv, vm):
    """Every OP_ name defined in both files must agree on its value."""
    errors = []
    for name, cval in sorted(conv.items()):
        vval = vm.get(name)
        if vval is not None and vval != cval:
            errors.append(
                "%s = 0x%02X in opcodes.py but 0x%02X in vm_rom.c — the "
                "converter emits one byte and the VM decodes another."
                % (name, cval, vval))
    return errors


def parse_vm_dispatch(text, name2val):
    """Return (exact_ops, var_bases).

    exact_ops: {value: 'token'} for every `CACHED_OP == X`.
    var_bases: {base_value: set(excluded_values)} for every
               `(CACHED_OP & 0x1F) == base [&& CACHED_OP != excl]...`.
    """
    exact = {}
    for m in re.finditer(r'CACHED_OP\s*==\s*(0x[0-9A-Fa-f]{1,2}|[A-Z][A-Z0-9_]*)', text):
        v = _resolve(m.group(1), name2val)
        if v is not None:
            exact[v] = m.group(1)

    # var-base handlers: (mask, base, excluded_values).  Different op families
    # use different masks — PUTACT/ACTOROPS/... use & 0x1F (5-bit base, flags
    # 0x80/0x40/0x20), WALKOBJ uses & 0x3F (6-bit base, flags 0x80/0x40).
    var_bases = []
    for m in re.finditer(
            r'\(CACHED_OP\s*&\s*(0x[0-9A-Fa-f]+)\)\s*==\s*(0x[0-9A-Fa-f]{1,2}|[A-Z][A-Z0-9_]*)', text):
        mask = int(m.group(1), 16)
        base = _resolve(m.group(2), name2val)
        if base is None:
            continue
        brace = text.find("{", m.end())
        tail = text[m.end(): brace if brace != -1 else m.end() + 200]
        excl = set()
        for e in re.finditer(r'CACHED_OP\s*!=\s*(0x[0-9A-Fa-f]{1,2}|[A-Z][A-Z0-9_]*)', tail):
            ev = _resolve(e.group(1), name2val)
            if ev is not None:
                excl.add(ev)
        var_bases.append((mask, base, excl))
    return exact, var_bases


# Exact-match opcodes whose low-5-bits overlap a var-base but which are SAFE
# because that base never emits a var-form at this exact slot (verified against
# OPCODE_SIZES — its emitted var-forms live elsewhere).  New overlaps are NOT
# auto-accepted: add here only after confirming the base doesn't emit the slot.
ACCEPTED_VARFORM_OVERLAP = {
    0x5C: "OP_GETDIST — STARTSOUND(0x1C) only emits var-form 0x9C",
    0x69: "OP_VERB_OFF — FACEACTOR(0x09) only emits var-forms 0x49/0x89/0xC9",
    0x71: "OP_WALKSPEED — ANIMCOSTUME(0x11) only emits var-forms 0x51/0x91/0xD1",
}


def check_varform_reachability(exact, var_bases):
    errors = []
    for op, token in sorted(exact.items()):
        if op in ACCEPTED_VARFORM_OVERLAP:
            continue
        for mask, base, excl in var_bases:
            if (op & mask) == base and op != base and op not in excl:
                errors.append(
                    "opcode 0x%02X (%s) is exact-matched, but (0x%02X & 0x%02X)=0x%02X "
                    "is a var-base — the VM's `(CACHED_OP & 0x%02X)==0x%02X` handler "
                    "also claims it. Pick an opcode whose masked base avoids it, "
                    "or add a `&& CACHED_OP != 0x%02X` exclusion to that handler."
                    % (op, token, op, mask, base, mask, base, op))
                break
    return errors


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=".", help="repo root (default: cwd)")
    args = ap.parse_args()
    root = args.root

    op_txt = _read(root, OPCODES_PY)
    util_txt = _read(root, UTIL_PY)
    vm_txt = _read(root, VM_ROM_C)

    name2val, dup_const = parse_op_constants(op_txt)
    _, dup_sizes = parse_opcode_sizes(util_txt, name2val)
    vm_defs, dup_vm = parse_vm_defines(vm_txt)
    mismatch = check_value_agreement(name2val, vm_defs)
    # vm_rom.c's own #defines take precedence when analysing vm_rom.c: without
    # them every VM-only opcode name (OP_GETINVCOUNT, ...) resolved to None and
    # was skipped by the reachability check entirely.
    dispatch_names = dict(name2val)
    dispatch_names.update(vm_defs)
    exact, var_bases = parse_vm_dispatch(vm_txt, dispatch_names)
    reach = check_varform_reachability(exact, var_bases)

    all_errors = []
    for title, errs in (
        ("[1] duplicate OP_ constant values (opcodes.py)", dup_const),
        ("[2] duplicate OPCODE_SIZES keys (util.py)", dup_sizes),
        ("[3] duplicate #define opcode values (vm_rom.c)", dup_vm),
        ("[4] converter/VM opcode value mismatch", mismatch),
        ("[5] var-form reachability collisions (vm_rom.c)", reach),
    ):
        if errs:
            all_errors.extend(errs)
            print("FAIL %s" % title, file=sys.stderr)
            for e in errs:
                print("       - %s" % e, file=sys.stderr)
        else:
            print("ok   %s" % title)

    if all_errors:
        print("\nopcode-map validation FAILED with %d collision(s)." % len(all_errors),
              file=sys.stderr)
        return 1
    print("\nopcode-map validation passed (%d exact ops, %d var-bases checked)."
          % (len(exact), len(var_bases)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
