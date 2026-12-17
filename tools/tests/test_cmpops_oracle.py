"""Exhaustive oracle test for the shared comparison body (vm/vm_cmpops.s).

Covers the six opcodes 0x20-0x25 (EQ NE LT GT LE GE), which share one asm
routine.  Runs offline: no VICE, no
cart, ~3 s.

WHAT IT PROVES, AND WHAT IT DOES NOT.  `_model()` below is a hand transcription
of the EMITTED 6502 instruction sequence, including the exact flag behaviour of
SBC/CPY/EOR.  The sweep then checks it against an independent Python oracle over
the whole borrow/overflow interaction space.  It does NOT execute the real 6502
bytes, so a transcription error could in principle hide a defect — which is why
`test_emitted_code_unchanged` pins the routine's bytes.  If you edit
vm/vm_cmpops.s, that test fails: re-derive `_model()` from a fresh `da65` dump
and update the fingerprint.  Do not just bump the hash.

This is not theatre: the sweep caught a real bug before it shipped.  An earlier
version shortcut "high difference zero and low difference non-zero => b > a",
which is wrong when the subtraction overflows — b=$8000 (-32768) vs a=$7FFF
(32767) has a zero high difference with V set and the true answer is b < a.
168 of 10,752 cases failed.  See the plan's §6.1.
"""
import hashlib
import os
import pathlib

import pytest

# SCUMM64_SRC points at a built tree (e.g. a scratch worktree's src/), as in
# the sibling binary tests; the source-table check reads it too.
SRC = pathlib.Path(os.environ.get(
    "SCUMM64_SRC", pathlib.Path(__file__).resolve().parents[2] / "src"))

# Three bits per opcode, indexed by CACHED_OP - $20 (see vm/vm_cmpops.s).
#   bit 0 -> result when b < a     bit 1 -> b == a     bit 2 -> b > a
MASKS = {0x20: 0x02, 0x21: 0x05, 0x22: 0x01, 0x23: 0x04, 0x24: 0x03, 0x25: 0x06}
NAMES = {0x20: "EQ", 0x21: "NE", 0x22: "LT", 0x23: "GT", 0x24: "LE", 0x25: "GE"}
ORACLE = {
    0x20: lambda b, a: b == a, 0x21: lambda b, a: b != a,
    0x22: lambda b, a: b < a,  0x23: lambda b, a: b > a,
    0x24: lambda b, a: b <= a, 0x25: lambda b, a: b >= a,
}
# Fingerprint of _vm_cmp_impl + its mask table as emitted into vm_rom.bin,
# position-independent: the routine moves whenever Bank 17 code ahead of it
# grows or shrinks (and differs per game), so the operands of its absolute
# jumps and of `and table,y` are hashed as offsets from the routine's start,
# and the tail JMP's operand (it leaves the routine) as zero.  Only an
# instruction change trips the hash.
CMPOPS_SHA16 = "a47860c4ec455723"
CMPOPS_LEN = 0x51
# Offsets of the absolute operands: (offset, internal?).  The opcode before
# each is asserted, so a moved instruction fails loudly instead of hashing
# garbage.
CMPOPS_ABS = ((0x32, True), (0x37, True), (0x3F, True), (0x4F, False))
CMPOPS_HEAD = "ad30cfc9029047c909b043ce30cfad30"


def _sbc(A, M, C):
    """6502 SBC: A - M - (1-C). Returns (result, C, V, N, Z)."""
    t = A - M - (1 - C)
    res = t & 0xFF
    sA = A - 256 if A & 0x80 else A
    sM = M - 256 if M & 0x80 else M
    st = sA - sM - (1 - C)
    return (res, 1 if t >= 0 else 0, 0 if -128 <= st <= 127 else 1,
            1 if res & 0x80 else 0, 1 if res == 0 else 0)


def _model(blo, bhi, alo, ahi, op):
    """Transcription of the emitted instruction sequence. Returns 0 or 1."""
    C = 1                                             # sec
    A, C, V, N, Z = _sbc(blo, alo, C)                 # lda b_lo ; sbc a_lo
    Y = A                                             # tay (preserves C)
    A, C, V, N, Z = _sbc(bhi, ahi, C)                 # lda b_hi ; sbc a_hi
    if Z:                                             # bne @signed
        if Y == 0:                                    # cpy #$00 ; beq @r_zero
            bit = 0x02
        else:
            A, N = 0x00, 0                            # lda #$00
            if V:                                     # bvc @no_ov
                A ^= 0x80
                N = 1 if A & 0x80 else 0              # eor #$80 sets N
            bit = 0x01 if N else 0x04                 # bmi @r_neg / fall @r_pos
    else:
        if V:
            A ^= 0x80
            N = 1 if A & 0x80 else 0
        bit = 0x01 if N else 0x04
    A = bit & MASKS[op]                               # ldy CACHED_OP; and tbl,y
    return 1 if A >= 1 else 0                         # cmp #1 ; lda #0 ; rol


def _s16(v):
    return v - 0x10000 if v & 0x8000 else v


def test_emitted_code_unchanged():
    """Pin the emitted bytes so the model above cannot go stale silently."""
    lbl = (SRC / "vm_rom.lbl")
    binf = (SRC / "vm_rom.bin")
    if not (lbl.exists() and binf.exists()):
        pytest.skip("vm_rom.bin/.lbl not built")
    addr = None
    for line in lbl.read_text().splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[2] == "._vm_cmp_impl":
            addr = int(parts[1], 16)
    assert addr is not None, "_vm_cmp_impl not found in vm_rom.lbl"
    body = bytearray(binf.read_bytes()[addr - 0x8000: addr - 0x8000 + CMPOPS_LEN])
    for off, internal in CMPOPS_ABS:
        assert body[off - 1] in (0x4C, 0x39), (
            "vm/vm_cmpops.s changed — re-derive _model() from a fresh da65 "
            "dump before updating this fingerprint")
        word = body[off] | body[off + 1] << 8
        rel = (word - addr) & 0xFFFF if internal else 0
        body[off], body[off + 1] = rel & 0xFF, rel >> 8
    assert body[:16].hex() == CMPOPS_HEAD, (
        "vm/vm_cmpops.s changed — re-derive _model() from a fresh da65 dump "
        "before updating this fingerprint")
    assert hashlib.sha256(body).hexdigest()[:16] == CMPOPS_SHA16, (
        "vm/vm_cmpops.s changed — re-derive _model() from a fresh da65 dump "
        "before updating this fingerprint")


def test_mask_table_matches_source():
    """The table is ABI between the asm and this model."""
    txt = (SRC / "vm" / "vm_cmpops.s").read_text()
    line = [l for l in txt.splitlines() if l.strip().startswith(".byte")][-1]
    vals = [int(x.strip().lstrip("$"), 16) for x in
            line.split(".byte")[1].split(",")]
    assert vals == [MASKS[0x20 + i] for i in range(6)]


@pytest.mark.parametrize("op", sorted(MASKS), ids=lambda o: NAMES[o])
def test_all_high_byte_pairs(op):
    """256x256 high-byte pairs x 7 low-byte combos: the full borrow/overflow space."""
    los = [(0, 0), (0, 1), (1, 0), (0xFF, 0), (0, 0xFF), (0x80, 0x7F), (0xFF, 0xFF)]
    bad = []
    for bhi in range(256):
        for ahi in range(256):
            for blo, alo in los:
                got = _model(blo, bhi, alo, ahi, op)
                want = 1 if ORACLE[op](_s16((bhi << 8) | blo),
                                       _s16((ahi << 8) | alo)) else 0
                if got != want:
                    bad.append((bhi, blo, ahi, alo, got, want))
                    if len(bad) > 4:
                        break
    assert not bad, f"{NAMES[op]} mismatches: {bad[:5]}"


def test_signed_boundaries_explicit():
    """The corner an earlier version got wrong, called out by name."""
    # b = -32768, a = 32767: high difference is ZERO with V set.
    assert _model(0x00, 0x80, 0xFF, 0x7F, 0x22) == 1, "LT(-32768, 32767)"
    assert _model(0x00, 0x80, 0xFF, 0x7F, 0x23) == 0, "GT(-32768, 32767)"
    assert _model(0x00, 0x80, 0xFF, 0x7F, 0x24) == 1, "LE(-32768, 32767)"
    assert _model(0x00, 0x80, 0xFF, 0x7F, 0x25) == 0, "GE(-32768, 32767)"
    # the SCUMM case the signed/unsigned split exists for: $FFFE < $0000
    assert _model(0xFE, 0xFF, 0x00, 0x00, 0x22) == 1, "LT(-2, 0)"
    # high byte zero WITH a borrow out: b=0, a=-255 -> b > a
    assert _model(0x00, 0x00, 0x01, 0xFF, 0x23) == 1, "GT(0, -255)"
