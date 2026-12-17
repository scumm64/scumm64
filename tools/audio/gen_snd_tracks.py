#!/usr/bin/env python3
"""Convert + pack the game's SID sounds and emit the sound table (M2/M3).

MUSIC IS FORMAT B (docs/music.md): a manifest
track entry is just {"id": <sound id>}.  The track is built from the
game's own AdLib resource through tools/audio/music_curation.py (the
saved curation in data/<game>/music_curation.json, else the curator's
starting entry), encoded by tools/audio/formatb.py, and placed WHOLE in one
region (Format B is position independent: every pointer is an offset
from the track start, so no JUMP records and no relocation).  The text
below about PSID capture, splitting and JUMP chaining describes the
retired Format A music path; SFX minis are still Format A and packed as
described.

Replaces gen_snd_track.py (single dev-embedded track).  Driven by a manifest
(data/<game>/sid/tracks.json): for every listed track THIS CART carries
(--cart; a track belongs to the carts that pack its home room, or to the
"carts" it names; a sound id whose AdLib resource is byte-identical to a
listed track -- MI1's part cards -- maps to that track's slot), run sid2stream's py65 capture
on the PSID (sidecar <sid>.json supplies song/frames/loop/timer_rate/
steal_voice), then pack all stream bodies into the manifest's cart regions.

M3: the manifest's optional "sfx_manifest" key names the SFX manifest
render_sfx_stream.py --emit-all wrote; every listed mini-stream is packed
(contiguously — minis are tiny, never split/JUMP-chained) after the music
and indexed in the same 128-byte id table.  Index value partition:
1..MAX_SLOTS = music slot+1, SFX_IDX_BASE+ = SFX slot (an id is one or the
other, never both).  SFX headers are 5 B/slot: priority, bank, addr_lo,
addr_hi, flags (bit0 = loop).

Packing:
  - Regions are consumed first-fit in manifest order.
  - A track that outgrows its region is split at a Format-A record boundary
    and chained with a 3-byte JUMP record ($80 target_bank target_page —
    consumed by snd_irq.s snd_fetch_record_ram).  JUMP targets are page-
    aligned, so every continuation chunk starts on a page boundary; a
    track's FIRST chunk can start anywhere (its address rides the table).
  - The loop point may land in any chunk: the sound table stores an
    absolute (bank, addr) loop pointer.

Outputs (all under --out-dir, tracked in git like the streams they replace):
  snd_parts.json   [{bank, addr, size, file}] — placed into the cart by
                   tools/build/build_crt.py, which asserts each range free and
                   withdraws it from the objimg pool
  parts/part_*.bin one file per placed chunk (jump record included)
  snd_mod.inc      SND_MOD = 1 when a track uses modulation (fmtb_core.s)
  snd_table.inc    ca65 data for snd_rom.s: snd_table_idx (128 B,
                   sound id -> slot+1, 0 = absent) + snd_track_hdrs
                   (9 B/slot: flags, bank, addr_lo, addr_hi, loop_bank,
                   loop_lo, loop_hi, rate_frac, rate_int)

Header flags: bit0 = loop, bits 4-5 = preferred SFX-steal voice (M3).
timer_rate is 8.8 fixed-point VAR_MUSIC_TIMER increments per frame (§6.6).

Usage: gen_snd_tracks.py ../data/sid/tracks.json --out-dir snd
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import os
import sys

HERE = str(TOOLS)
sys.path.insert(0, HERE)

from sid2stream import (Capture, TuneError, dedup_frames, parse_psid,
                        serialize)

PAGE = 256
JUMP_LEN = 3            # $80 target_bank target_page
MIN_CHUNK = 512         # don't bother starting a chunk in a smaller hole
MAX_SLOTS = 16          # snd_start_id's (slot-1)*9 math assumes <= 16
HDR_LEN = 9
SFX_IDX_BASE = 32       # snd_table_idx values >= this are SFX slot+BASE
MAX_SFX_SLOTS = 48      # snd_sfx_start's slot*5 8-bit math caps at 48


def record_boundaries(body):
    """Yield the byte offset of every Format-A record in a flat body.

    Grammar (sid2stream serialize): $00-$18 = write record (1 + 2n bytes),
    $81-$FE = idle RLE (1 byte), $FF = end (1 byte).  $80 never appears in
    flat output — it is the cart-only jump marker this tool inserts.
    """
    i = 0
    n = len(body)
    while i < n:
        yield i
        b = body[i]
        if b == 0xFF or 0x81 <= b <= 0xFE:
            i += 1
        elif b <= 0x18:
            i += 1 + 2 * b
        else:
            raise ValueError(f"bad record byte ${b:02x} at offset {i}")


class Region:
    def __init__(self, bank, addr, size):
        self.bank = bank
        self.start = addr
        self.end = addr + size
        self.cursor = addr

    @property
    def remaining(self):
        return self.end - self.cursor

    def aligned_cursor(self):
        return (self.cursor + PAGE - 1) & ~(PAGE - 1)


def convert_track(sid_path):
    """PSID + sidecar -> (body bytes, loop_offset or None, sidecar dict)."""
    with open(sid_path + ".json") as f:
        sc = json.load(f)
    with open(sid_path, "rb") as f:
        raw = f.read()
    psid = parse_psid(raw)
    cap = Capture(psid, song=sc.get("song"))
    per_frame = cap.run(sc["frames"])
    deduped, entry_states, _spill = dedup_frames(per_frame)
    body, loop_offset = serialize(deduped, entry_states, sc.get("loop_frame"))
    if sc.get("loop_frame") is None:
        loop_offset = None
    return bytes(body), loop_offset, sc


def pack_track(body, regions):
    """Place one track.  Returns chunks: (region, addr, body_start, body_end,
    jump_target) — jump_target is (bank, page) or None for the last chunk."""
    bounds = list(record_boundaries(body))
    chunks = []
    # first chunk: first region with a usable hole, unaligned start
    ri = 0
    while ri < len(regions) and regions[ri].remaining < min(MIN_CHUNK,
                                                            len(body)):
        ri += 1
    if ri >= len(regions):
        raise SystemExit("gen_snd_tracks: out of region space (first chunk)")
    pos = 0
    while pos < len(body):
        r = regions[ri]
        start = r.cursor
        space = r.end - start
        rest = len(body) - pos
        if rest <= space:
            chunks.append((r, start, pos, len(body), None))
            r.cursor = start + rest
            break
        # split: find the continuation region first (jump operands need it)
        rj = None
        for j, cand in enumerate(regions):
            if j == ri:
                continue
            if cand.end - cand.aligned_cursor() >= min(MIN_CHUNK, rest):
                rj = j
                break
        if rj is None:
            raise SystemExit(
                f"gen_snd_tracks: out of region space ({rest} B left)")
        split = None
        for off in bounds:
            if off <= pos:
                continue
            if off - pos + JUMP_LEN > space:
                break
            split = off
        if split is None:
            raise SystemExit(
                f"gen_snd_tracks: region bank {r.bank} hole too small for "
                f"one record at body offset {pos}")
        cont = regions[rj]
        target = cont.aligned_cursor()
        assert target % PAGE == 0
        chunks.append((r, start, pos, split, (cont.bank, target >> 8)))
        r.cursor = start + (split - pos) + JUMP_LEN
        cont.cursor = target
        ri = rj
        pos = split
    return chunks


def map_loop(chunks, loop_offset):
    """Flat-body loop offset -> absolute (bank, addr)."""
    for r, addr, b0, b1, _tgt in chunks:
        if b0 <= loop_offset < b1:
            return r.bank, addr + (loop_offset - b0)
    raise SystemExit(f"gen_snd_tracks: loop offset {loop_offset} not inside "
                     "any placed chunk")


def place_blob(regions, size):
    """First-fit a contiguous blob (SFX mini — never split)."""
    for r in regions:
        if r.remaining >= size:
            addr = r.cursor
            r.cursor += size
            return r, addr
    raise SystemExit(f"gen_snd_tracks: out of region space "
                     f"({size} B SFX mini)")


def fmtb_track(base_dir, sound_id):
    """-> (Format B bytes, side dict, source label) for one music id."""
    import music_curation as mc
    tracks = {t["id"]: t for t in mc.list_tracks(base_dir)}
    if sound_id not in tracks:
        raise SystemExit(f"gen_snd_tracks: no AdLib music resource SO_{sound_id:03d}")
    t = tracks[sound_id]
    ir = mc.load_ir(t)
    cur = mc.load_curation(base_dir)["tracks"].get(str(sound_id))
    dm = mc.downmix_path(base_dir)
    dcfg = json.loads(dm.read_text()).get(str(sound_id)) if dm.exists() else None
    entry = cur or mc.default_entry(ir, dcfg)
    tl = mc.timeline(ir, entry, t["ir"])
    data = mc.encode_fmtb(tl, ir)
    return data, mc.fmtb_side(ir), "curated" if cur else "auto"


MOD_DRIVER_END = 0x8A00         # first stream byte behind a SND_MOD driver (sndrom.cfg)


def track_uses_mod(data):
    """Does any instrument of this Format B track set a modulation bit?"""
    import formatb
    return any(data[formatb.HEADER_FIXED + formatb.INST_BYTES * i] & formatb.MOD_BITS
               for i in range(data[3]))


def fmtc_track(base_dir, t):
    """-> (Format C bytes, side dict, source label) for a manifest entry.  The entry
    names the jumps scripts can make ("jumps", checked against the scripts by
    tools/tests/test_mi2_songs.py) and the voices the old song keeps ("tail");
    the saved curation can override with switch.tail_voices."""
    import formatc
    import music_curation as mc
    sid = t["id"]
    tracks = {x["id"]: x for x in mc.list_tracks(base_dir, every=True)}
    if sid not in tracks:
        raise SystemExit(f"gen_snd_tracks: no iMUSE song SO_{sid:03d}")
    cur = mc.load_curation(base_dir)["tracks"].get(str(sid))
    entry = mc.normalize(cur) if cur else mc.default_entry(mc.song_ir(tracks[sid]), None)
    tail = (cur or {}).get("switch", {}).get("tail_voices", t.get("tail", []))
    data, info = formatc.compile_song(
        tracks, sid, entry, [tuple(j) for j in t.get("jumps", [])],
        tail=[("V1", "V2", "V3").index(v) for v in tail], beats=t.get("beats", False))
    return data, {"frames": 0, "loop_frame": 0, "timer_rate": 0, "steal_voice": 2}, \
        ("curated" if cur else "auto") + f", {info['labels']} labels"


def cart_is_imuse(base_dir, cart_id):
    gj = base_dir / "game.json"
    carts = json.loads(gj.read_text()).get("carts") if gj.exists() else None
    if not carts:
        return False
    cart = carts[0] if cart_id is None else next((c for c in carts if c["id"] == cart_id), {})
    return cart.get("audio") == "imuse"


def select_cart_tracks(base_dir, tracks, cart_id):
    """-> (tracks this cart carries, SFX on?).

    A SCUMM sound is a room resource, so a track belongs to every cart that
    packs its home room (game.json carts[].rooms); a manifest entry may
    name the carts explicitly with "carts": [...] instead.  A cart with
    "audio": false gets no tracks and no SFX (build_crt.py also zeroes the
    driver's id table on such a cart).  Without carts[] (or no game.json)
    every track is kept, which was the whole behaviour before 2026-10-18.
    """
    gj = base_dir / "game.json"
    carts = json.loads(gj.read_text()).get("carts") if gj.exists() else None
    if not carts:
        return tracks, True
    cart = None
    if cart_id is None:
        cart = carts[0]
    else:
        cart = next((c for c in carts if c["id"] == cart_id), None)
        if cart is None:
            sys.exit(f"gen_snd_tracks: no cart {cart_id!r} in {gj}")
    if not cart.get("audio", True):
        print(f"gen_snd_tracks: cart {cart['id']}: \"audio\": false -- "
              "no tracks, no SFX")
        return [], False
    rooms = {r["scumm_id"] for r in cart.get("rooms", [])}
    home = {}
    if any("carts" not in t for t in tracks):
        import music_curation as mc
        # every room that holds this music: the listed id's room plus the
        # rooms of its byte-identical copies (MI1's part cards: 104 in
        # room 96 == 105/106/107 in rooms 97/98/95)
        home = {t["id"]: {t["room"]} | set(t["dup_rooms"].values())
                for t in mc.list_tracks(base_dir)}
    kept, dropped = [], []
    for t in tracks:
        if "carts" in t:
            on = cart["id"] in t["carts"]
        else:
            if t["id"] not in home:
                sys.exit(f"gen_snd_tracks: no AdLib music resource "
                         f"SO_{t['id']:03d}")
            on = bool(home[t["id"]] & rooms)
        (kept if on else dropped).append(t["id"])
    print(f"gen_snd_tracks: cart {cart['id']}: tracks {kept}"
          + (f", not on this cart {dropped}" if dropped else ""))
    return [t for t in tracks if t["id"] in kept], True


def track_aliases(base_dir, tracks):
    """id -> [ids whose AdLib resource is byte-identical]: those ids play
    the listed track's slot (a script starts the copy its own room holds)."""
    import music_curation as mc
    dups = {t["id"]: t["dups"] for t in mc.list_tracks(base_dir, every=True)}
    return {t["id"]: dups.get(t["id"], []) for t in tracks}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("manifest")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--cart", default=None,
                    help="cart id from data/<game>/game.json carts[] "
                         "(default: the first cart, like build_crt.py)")
    args = ap.parse_args()

    with open(args.manifest) as f:
        mf = json.load(f)
    mdir = os.path.dirname(os.path.abspath(args.manifest))
    regions = [Region(r["bank"], int(str(r["addr"]), 0), r["size"])
               for r in mf["regions"]]
    from pathlib import Path
    base_dir = Path(mdir).parent          # data/<game>/
    tracks, sfx_on = select_cart_tracks(base_dir, mf["tracks"], args.cart)
    # 0 tracks = a silent game/cart (Loom before M8): every sound id maps to
    # "absent" in the table below, which the driver already ignores.
    imuse = cart_is_imuse(base_dir, args.cart)
    # An iMUSE cart's table is a list of the ids it holds, so any id up to 255 fits and
    # one held in a script's variable needs nothing done to it.
    if not imuse and not 0 <= len(tracks) <= MAX_SLOTS:
        sys.exit(f"gen_snd_tracks: {len(tracks)} tracks (0..{MAX_SLOTS})")
    # A song above the table's 127 goes under the id the converter gave its
    # literal references (game.json dialect.sound_id_remap).
    gj = base_dir / "game.json"
    remap = (json.loads(gj.read_text()).get("dialect", {})
             .get("sound_id_remap", {}) if gj.exists() else {})
    table_id = {t["id"]: remap.get(str(t["id"]), t["id"]) for t in tracks}
    ids = list(table_id.values())
    if len(set(ids)) != len(ids) or any(not 1 <= i <= (255 if imuse else 127) for i in ids):
        sys.exit("gen_snd_tracks: track ids must be unique and fit the table")

    parts_dir = os.path.join(args.out_dir, "parts")
    os.makedirs(parts_dir, exist_ok=True)
    # The output is per cart (the Makefile reruns this on a cart switch via
    # CART_STAMP); drop the previous cart's part files so only the ones
    # snd_parts.json names are on disk.
    for old in os.listdir(parts_dir):
        if old.startswith("part_") and old.endswith(".bin"):
            os.remove(os.path.join(parts_dir, old))

    # A track whose instruments use modulation needs the larger driver
    # (fmtb_core.s SND_MOD): its page comes off the start of the bank-3 region.
    built = {} if imuse else {t["id"]: fmtb_track(base_dir, t["id"])
                              for t in tracks if "sid" not in t}
    mod = any(track_uses_mod(d) for d, _sc, _src in built.values())
    if mod:
        for r in regions:
            if r.bank == 3 and r.start < MOD_DRIVER_END:
                r.start = r.cursor = MOD_DRIVER_END
    table_idx = [0] * 128
    hdr_rows = []
    parts = []
    total = 0
    aliases = track_aliases(base_dir, tracks) if tracks else {}
    for slot0, t in enumerate(tracks):
        if "sid" in t:
            sys.exit(f"gen_snd_tracks: track {t['id']}: Format A music "
                     "(\"sid\") is retired; list {\"id\": N} for Format B")
        data, sc, src = (fmtc_track(base_dir, t) if imuse
                         else built[t["id"]])
        r, addr = place_blob(regions, len(data))
        if (addr & 0xE000) != ((addr + len(data) - 1) & 0xE000):
            sys.exit(f"gen_snd_tracks: track {t['id']} crosses a chip half")
        fname = f"parts/part_{t['id']:03d}_0.bin"
        with open(os.path.join(args.out_dir, fname), "wb") as f:
            f.write(data)
        parts.append({"bank": r.bank, "addr": addr, "size": len(data),
                      "file": fname})
        looping = sc["loop_frame"] is not None
        rate_fx = round(sc["timer_rate"] * 256)
        if not 0 <= rate_fx <= 0xFFFF:     # 0: an iMUSE song keeps no music timer
            sys.exit(f"gen_snd_tracks: id {t['id']}: timer_rate out of 8.8 range")
        steal = sc.get("steal_voice", 2) & 3
        flags = (1 if looping else 0) | (steal << 4)
        hdr_rows.append({
            "id": t["id"], "flags": flags, "bank": r.bank, "addr": addr,
            "loop_bank": 0, "loop_addr": 0,
            "rate_frac": rate_fx & 0xFF, "rate_int": rate_fx >> 8,
            "bytes": len(data), "chunks": 1, "frames": sc["frames"],
        })
        if imuse:
            hdr_rows[-1]["aliases"] = aliases.get(t["id"], [])
        else:
            table_idx[table_id[t["id"]]] = slot0 + 1
        for alias in aliases.get(t["id"], []) if not imuse else []:
            if table_idx[alias]:
                sys.exit(f"gen_snd_tracks: id {alias} (same music as "
                         f"{t['id']}) is already a track")
            table_idx[alias] = slot0 + 1
        total += len(data)
        print(f"gen_snd_tracks: id {t['id']:3d}  {len(data):6d} B  Format B  "
              f"{'loop' if looping else 'one-shot'}  {src}"
              + (f"  (also ids {aliases[t['id']]})" if aliases.get(t["id"]) else ""))

    # ---- SFX mini-streams (M3) -------------------------------------------
    sfx_rows = []
    if mf.get("sfx_manifest") and sfx_on:
        with open(os.path.join(mdir, mf["sfx_manifest"])) as f:
            sfx_mf = json.load(f)
        sdir = os.path.dirname(os.path.join(mdir, mf["sfx_manifest"]))
        entries = sfx_mf["sfx"]
        if len(entries) > MAX_SFX_SLOTS:
            sys.exit(f"gen_snd_tracks: {len(entries)} SFX slots "
                     f"(max {MAX_SFX_SLOTS})")
        for slot, e in enumerate(entries):
            with open(os.path.join(sdir, e["file"]), "rb") as f:
                body = f.read()
            r, addr = place_blob(regions, len(body))
            fname = f"parts/part_sfx_{min(e['ids']):03d}.bin"
            with open(os.path.join(args.out_dir, fname), "wb") as f:
                f.write(body)
            parts.append({"bank": r.bank, "addr": addr, "size": len(body),
                          "file": fname})
            sfx_rows.append({
                "ids": e["ids"], "prio": e["priority"],
                "bank": r.bank, "addr": addr,
                "flags": 1 if e["loop"] else 0, "bytes": len(body),
            })
            for sid_ in e["ids"]:
                if not 1 <= sid_ <= 127:
                    sys.exit(f"gen_snd_tracks: SFX id {sid_} out of 1..127")
                if table_idx[sid_]:
                    sys.exit(f"gen_snd_tracks: id {sid_} is both a music "
                             "track and an SFX")
                table_idx[sid_] = SFX_IDX_BASE + slot
            total += len(body)
        print(f"gen_snd_tracks: {len(entries)} SFX minis, "
              f"{sum(r['bytes'] for r in sfx_rows)} B")

    with open(os.path.join(args.out_dir, "snd_parts.json"), "w") as f:
        json.dump(parts, f, indent=1)

    with open(os.path.join(args.out_dir, "snd_mod.inc"), "w") as f:
        f.write("; auto-generated by tools/audio/gen_snd_tracks.py — do not edit\n"
                + ("SND_MOD = 1\n" if mod else "; no track uses modulation\n"))
    inc_path = os.path.join(args.out_dir, "snd_table.inc")
    with open(inc_path, "w") as f:
        f.write("; auto-generated by tools/audio/gen_snd_tracks.py — do not edit\n")
        f.write(f"; source manifest: {os.path.relpath(args.manifest, HERE)}\n")
        f.write(";\n; sound table: id->slot+1 "
                "index + 9 B/slot\n; headers.  Data only — game knowledge "
                "stays out of the driver code.\n")
        if imuse:
            rows = [(i, h) for h in hdr_rows for i in [h["id"], *h["aliases"]]]
            f.write(f"FC_SONGS = {len(rows)}\n")
            f.write("fc_song_ids:  .byte " + ",".join(str(i) for i, _h in rows) + "\n")
            f.write("fc_song_bank: .byte " + ",".join(str(h["bank"]) for _i, h in rows) + "\n")
            f.write("fc_song_lo:   .byte "
                    + ",".join(f"${h['addr'] & 0xFF:02X}" for _i, h in rows) + "\n")
            f.write("fc_song_hi:   .byte "
                    + ",".join(f"${h['addr'] >> 8:02X}" for _i, h in rows) + "\n")
            hdr_rows = []
        f.write(f"SND_TABLE_SLOTS = {len(hdr_rows)}\n")
        f.write(f"SND_SFX_SLOTS = {len(sfx_rows)}\n")
        f.write(f"SND_SFX_IDX_BASE = {SFX_IDX_BASE}"
                "   ; idx >= BASE -> SFX slot (idx - BASE)\n\n")
        f.write("snd_table_idx:                 ; sound id 0-127 -> "
                "music slot+1 (1..16),\n"
                ";                                SFX_IDX_BASE+slot, or "
                "0 = absent\n")
        for row in range(0, 128, 16) if not imuse else ():
            vals = ",".join(f"${v:02X}" for v in table_idx[row:row + 16])
            f.write(f"        .byte {vals}\n")
        f.write("\nsnd_track_hdrs:                ; flags,bank,addr_lo/hi,"
                "3 unused,rate_frac,rate_int (Format B)\n")
        for h in hdr_rows:
            f.write(f"        .byte ${h['flags']:02X}, {h['bank']}, "
                    f"${h['addr'] & 0xFF:02X}, ${h['addr'] >> 8:02X}, "
                    f"{h['loop_bank']}, "
                    f"${h['loop_addr'] & 0xFF:02X}, "
                    f"${h['loop_addr'] >> 8:02X}, "
                    f"${h['rate_frac']:02X}, ${h['rate_int']:02X}"
                    f"   ; id {h['id']}, {h['bytes']} B, "
                    f"{h['frames']} frames\n")
        f.write("\nsnd_sfx_hdrs:                  ; prio,bank,addr_lo,"
                "addr_hi,flags (bit0=loop)\n")
        for s in sfx_rows:
            f.write(f"        .byte {s['prio']}, {s['bank']}, "
                    f"${s['addr'] & 0xFF:02X}, ${s['addr'] >> 8:02X}, "
                    f"${s['flags']:02X}"
                    f"   ; ids {s['ids']}, {s['bytes']} B\n")

    used = sum(p["size"] for p in parts)
    cap = sum(r.end - r.start for r in regions)
    print(f"gen_snd_tracks: {len(tracks)} tracks, {total} B stream "
          f"({used} B placed incl. jumps) in {cap} B of regions "
          f"({cap - used} B spare)")
    for r in regions:
        print(f"  region bank {r.bank:2d} ${r.start:04X}-${r.end - 1:04X}: "
              f"{r.cursor - r.start} B used, {r.remaining} B free")
    return 0


if __name__ == "__main__":
    sys.exit(main())
