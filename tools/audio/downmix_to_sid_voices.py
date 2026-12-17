#!/usr/bin/env python3
"""Downmix a parsed AdLib sound IR to a 3-voice SID timeline.

Reads the IR JSON from parse_adlib_sound.py, classifies each AdLib
channel via the heuristic mapper, statically routes channels to one of
three SID voices V1/V2/V3, and walks the event stream to produce a
voice-level timeline with hard-preempt policy on contention.

Routing policy (v1 — pure static, role-based):

    V1 ('bass slot')        <- the BASS channel.
                               Fallback: channel with lowest median note.
    V2 ('lead slot')         <- the primary LEAD_SUSTAINED channel
                               (most notes; tiebreak widest range).
                               Fallback: highest-uptime non-bass channel.
    V3 ('bus')               <- everything else: DRUM + PLUCK + remaining
                               LEAD/PAD. The voice's SID patch is
                               reprogrammed at every note_on to whatever
                               patch the source channel needs.

Preempt policy: a note_on on a busy voice forces an immediate note_off
for the previous note. Note_offs whose target note is no longer the
voice's current holder (because preemption already cut it) are dropped.

This is deliberately a blunt v1: no ADSR-completion modeling, no priority
weighting between archetypes, no smart re-routing of overflow. The point
is to get a numerical baseline (preempt rate per track, voice utilization)
and a listenable result; refinements come once we've heard it.

Usage:
    python3 tools/audio/downmix_to_sid_voices.py data/ir/sounds/LF_028/SO_101.json
    python3 tools/audio/downmix_to_sid_voices.py <ir.json> --out path.json
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import os
import sys
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(TOOLS))
from map_adlib_to_sid import map_instrument
import adlib_pitch  # noqa: E402


VOICES = ("V1", "V2", "V3")

# Priority for preempt decisions. A new note preempts a held one iff
# new_priority >= held_priority; otherwise the new note is dropped (not
# played). Equal-priority contention falls through to recency (preempt
# wins). The numbers are meaningful only relative to each other.
ARCHETYPE_PRIORITY = {
    "LEAD_SUSTAINED": 4,    # sustained melodies — protect from drum/pluck preempt
    "PAD":            3,
    "BASS":           3,    # in practice always on V1, never contended on V3
    "PLUCK":          2,    # short attack-decay, less perceptually critical
    "DRUM":           1,    # noise burst — droppable
    "INACTIVE":       0,
}

POLICIES = (
    "hard-preempt",         # always preempt; the v1 baseline
    "priority",             # priority-based preempt-or-drop; the v1.5 default
    "priority-spill",       # priority + primary lead can spill V2 -> V3
    "priority-decay",       # priority + held lead's priority decays over time
    "priority-spill-decay", # both extensions
    "priority-pinned",      # per-channel user-specified tiers + drop set
    "pinned-dedicated",     # tier-0 channels get dedicated voices; lower
                            # tiers fill holes dynamically across voices
)

DECAY_TICKS_DEFAULT = 200   # ticks before held LEAD_SUSTAINED loses 1 priority step

# priority-pinned default tier for unspecified channels: lowest-priority but
# still allowed to play (not dropped). Use --drop to exclude entirely.
PINNED_DEFAULT_TIER = 99


# -----------------------------------------------------------------------------
# Channel routing
# -----------------------------------------------------------------------------

def route_channels(mapped: List[Dict]) -> Tuple[Dict[int, str], Dict[str, List[int]]]:
    """Return (channel -> voice, voice -> list of channels routed there).

    Only considers channels with archetype != INACTIVE — the caller has
    already filtered those.
    """
    by_arch = {"BASS": [], "LEAD_SUSTAINED": [], "PLUCK": [], "DRUM": [], "PAD": []}
    for m in mapped:
        by_arch.setdefault(m["archetype"], []).append(m)

    routing: Dict[int, str] = {}

    # V1: BASS, or lowest-median fallback
    bass_pick: Optional[Dict] = None
    if by_arch["BASS"]:
        # Prefer the BASS with the most notes
        bass_pick = max(by_arch["BASS"], key=lambda m: m["facts"].get("count", 0))
    elif mapped:
        bass_pick = min(mapped, key=lambda m: m["facts"].get("median", 64))
    if bass_pick:
        routing[bass_pick["channel"]] = "V1"

    # V2: primary lead — most notes among LEAD_SUSTAINED, tiebreak by span.
    # Fallback: highest-uptime non-V1 channel (uptime = note count, crude
    # proxy; could refine to ticks-active).
    lead_pick: Optional[Dict] = None
    leads_sorted = sorted(by_arch["LEAD_SUSTAINED"],
                          key=lambda m: (-m["facts"].get("count", 0),
                                         -m["facts"].get("span", 0)))
    if leads_sorted:
        lead_pick = leads_sorted[0]
    else:
        candidates = [m for m in mapped if m["channel"] not in routing]
        if candidates:
            lead_pick = max(candidates, key=lambda m: m["facts"].get("count", 0))
    if lead_pick:
        routing[lead_pick["channel"]] = "V2"

    # V3: everything else
    for m in mapped:
        routing.setdefault(m["channel"], "V3")

    inverse: Dict[str, List[int]] = {v: [] for v in VOICES}
    for ch, v in routing.items():
        inverse[v].append(ch)
    for v in VOICES:
        inverse[v].sort()

    return routing, inverse


# -----------------------------------------------------------------------------
# Voice timeline simulation
# -----------------------------------------------------------------------------

def effective_priority(arch: str, held_for_ticks: int,
                       policy: str, decay_ticks: int) -> int:
    """Return the priority of a held note, optionally decayed by age.

    For decay-enabled policies, every `decay_ticks` of held time subtracts
    1 from the priority (down to a floor of 1). This models the idea that
    a long-held LEAD_SUSTAINED is already in its decay phase and less
    perceptually disruptive to preempt.
    """
    base = ARCHETYPE_PRIORITY.get(arch, 2)
    if policy in ("priority-decay", "priority-spill-decay") and \
       arch == "LEAD_SUSTAINED" and held_for_ticks > 0:
        steps = held_for_ticks // decay_ticks
        return max(1, base - steps)
    return base


def simulate(events: List[Dict],
             routing: Dict[int, str],
             archetype_for: Dict[int, str],
             total_ticks: int,
             policy: str = "priority",
             spill_channel: Optional[int] = None,
             decay_ticks: int = DECAY_TICKS_DEFAULT,
             channel_tier: Optional[Dict[int, int]] = None,
             drop_set: Optional[set] = None,
             voice_eligibility: Optional[Dict[int, set]] = None) -> Tuple[List[Dict], Dict]:
    """Walk events in time order, output voice events + stats.

    Voice state: holder = (channel, note) currently held; None if free.

    Policies (see POLICIES):
      "hard-preempt": every note_on on a busy voice preempts the held note.
      "priority":     new note preempts iff its priority >= held priority,
                      else dropped.
      "priority-spill": like priority, but the spill_channel (primary lead)
                      tries V3 when V2 is busy before preempting V2.
      "priority-decay": like priority, but a held LEAD_SUSTAINED's effective
                      priority decays by 1 every `decay_ticks` ticks.
      "priority-spill-decay": both extensions.
    """
    holder: Dict[str, Optional[Tuple[int, int]]] = {v: None for v in VOICES}
    held_since: Dict[str, int] = {v: 0 for v in VOICES}
    busy_ticks: Dict[str, int] = {v: 0 for v in VOICES}

    # Process events with note_off before note_on at the same tick, mirroring
    # the AdLib player's same-time semantics (release the old voice channel
    # before allocating a new one). Without this, an immediate note_off->note_on
    # pair on a channel falsely registers as a preempt.
    events_sorted = sorted(
        (e for e in events if e["type"] in ("note_on", "note_off")),
        key=lambda e: (e["t"], 0 if e["type"] == "note_off" else 1),
    )

    voice_events: List[Dict] = []

    note_on_in = 0
    note_on_out = 0
    note_off_in = 0
    note_off_out = 0
    preempted = 0
    dropped_by_priority = 0
    stale_note_offs = 0
    contention_per_voice = {v: 0 for v in VOICES}   # times we preempted on this voice
    drops_per_voice = {v: 0 for v in VOICES}        # times we dropped incoming on this voice

    def release(v: str, t: int, reason: str, holder_tup: Tuple[int, int]):
        nonlocal note_off_out
        ch, note = holder_tup
        voice_events.append({
            "t": t, "voice": v, "type": "note_off",
            "channel": ch, "note": note, "reason": reason,
        })
        note_off_out += 1
        busy_ticks[v] += t - held_since[v]

    spill_count = 0   # times a note went to V3 instead of its primary slot
    spillable = policy in ("priority-spill", "priority-spill-decay")
    channel_tier = channel_tier or {}
    drop_set = drop_set or set()
    voice_eligibility = voice_eligibility or {}
    dropped_by_drop_set = 0

    def can_take(target_v: str, ch: int, t: int) -> bool:
        """True if the policy permits placing a new note from `ch` on
        `target_v` at time `t` — either the voice is free, or the held
        note can be preempted under current policy."""
        if holder[target_v] is None:
            return True
        if policy == "hard-preempt":
            return True
        held_ch, _held_note = holder[target_v]
        if policy in ("priority-pinned", "pinned-dedicated"):
            # Lower tier number = higher priority. Equal tier: new wins (recency).
            held_tier = channel_tier.get(held_ch, PINNED_DEFAULT_TIER)
            new_tier  = channel_tier.get(ch,      PINNED_DEFAULT_TIER)
            return new_tier <= held_tier
        held_arch = archetype_for.get(held_ch, "")
        new_arch = archetype_for.get(ch, "")
        held_p = effective_priority(held_arch, t - held_since[target_v],
                                    policy, decay_ticks)
        new_p = ARCHETYPE_PRIORITY.get(new_arch, 2)
        return new_p >= held_p

    def find_filler_slot(ch: int, t: int) -> Optional[str]:
        """For pinned-dedicated fillers: prefer free voices first, then
        voices held by lower-priority fillers we can preempt. Never preempt
        a tier-0 dedicated holder. If voice_eligibility constrains this
        channel, only consider those voices."""
        eligible = voice_eligibility.get(ch, set(VOICES))
        for v in VOICES:
            if v in eligible and holder[v] is None:
                return v
        for v in VOICES:
            if v in eligible and can_take(v, ch, t):
                return v
        return None

    for e in events_sorted:
        if e["type"] == "note_on":
            note_on_in += 1
            ch = e["channel"]
            if ch in drop_set:
                dropped_by_drop_set += 1
                continue
            t = e["t"]
            primary_v = routing.get(ch)
            if primary_v is None:
                if policy == "pinned-dedicated":
                    # Filler channel: dynamic voice search.
                    primary_v = find_filler_slot(ch, t)
                    if primary_v is None:
                        dropped_by_priority += 1
                        # Charge the drop to a notional voice for stats: any.
                        drops_per_voice[VOICES[0]] += 1
                        continue
                else:
                    continue        # shouldn't happen if INACTIVE was filtered

            # Pick the target voice. Spill-eligible channel: when primary is
            # held by ITS OWN past note (the common case for ch2 self-overlap),
            # prefer V3 if V3 has room — that way the held lead's tail keeps
            # ringing on V2 instead of being chopped. Only fall back to
            # preempting V2 if V3 is also unavailable.
            target_v: Optional[str] = None
            if spillable and ch == spill_channel and primary_v != "V3":
                if holder[primary_v] is None:
                    target_v = primary_v
                elif can_take("V3", ch, t):
                    target_v = "V3"
                    spill_count += 1
                elif can_take(primary_v, ch, t):
                    target_v = primary_v
            else:
                if can_take(primary_v, ch, t):
                    target_v = primary_v

            if target_v is None:
                # Couldn't place this note anywhere under the policy.
                dropped_by_priority += 1
                drops_per_voice[primary_v] += 1
                continue

            if holder[target_v] is not None:
                release(target_v, t, "preempt", holder[target_v])
                preempted += 1
                contention_per_voice[target_v] += 1
            holder[target_v] = (ch, e["note"])
            held_since[target_v] = t
            voice_events.append({
                "t": t, "voice": target_v, "type": "note_on",
                "channel": ch, "note": e["note"], "vel": e["vel"],
                "archetype": archetype_for.get(ch),
                **({"spilled": True} if target_v != primary_v else {}),
            })
            note_on_out += 1
        elif e["type"] == "note_off":
            note_off_in += 1
            ch = e["channel"]
            if ch in drop_set:
                continue
            # No routing check: a pinned-dedicated filler has no primary
            # voice, and skipping here (before 2026-10-12) meant its notes
            # never ended until something preempted them.  Unrouted
            # channels under other policies hold nothing, so the search
            # below simply finds no match for them.
            t = e["t"]
            # With spill, a ch2 note may live on V3 instead of V2. Match
            # against any voice currently holding (ch, note).
            match_v: Optional[str] = None
            for vv in VOICES:
                if holder[vv] == (ch, e["note"]):
                    match_v = vv
                    break
            if match_v is not None:
                release(match_v, t, "note_off", holder[match_v])
                holder[match_v] = None
            else:
                # The note we would have released has already been preempted
                # (or was dropped at note_on). Drop the off — it carries no info.
                stale_note_offs += 1

    # Close any still-held notes at song end
    for v in VOICES:
        if holder[v] is not None:
            voice_events.append({
                "t": total_ticks, "voice": v, "type": "note_off",
                "channel": holder[v][0], "note": holder[v][1],
                "reason": "song_end",
            })
            note_off_out += 1
            busy_ticks[v] += total_ticks - held_since[v]
            holder[v] = None

    # Do NOT sort voice_events here. They are already in correct emission
    # order: when a same-tick chain like ON->preempt->ON->preempt->ON happens,
    # the natural append order interleaves OFF(preempt) and ON correctly.
    # Sorting "offs before ons at same t" breaks this — it pulls preempt-OFFs
    # ahead of their matching ONs, leaving orphan ONs that the renderer can
    # never close (the "black MIDI" hanging-notes effect).

    stats = {
        "policy":              policy,
        "spill_channel":       spill_channel,
        "decay_ticks":         decay_ticks if "decay" in policy else None,
        "channel_tier":        channel_tier if policy in ("priority-pinned", "pinned-dedicated") else None,
        "drop_set":            sorted(drop_set) if drop_set else None,
        "voice_eligibility":   {ch: sorted(vs) for ch, vs in voice_eligibility.items()}
                                if voice_eligibility else None,
        "note_on_in":          note_on_in,
        "note_on_out":         note_on_out,
        "note_off_in":         note_off_in,
        "note_off_out":        note_off_out,
        "preempted":           preempted,
        "dropped_by_priority": dropped_by_priority,
        "dropped_by_drop_set": dropped_by_drop_set,
        "spilled":             spill_count,
        "stale_note_offs":     stale_note_offs,
        "preempt_rate":        round(preempted / note_on_in, 4) if note_on_in else 0.0,
        "drop_rate":           round(dropped_by_priority / note_on_in, 4) if note_on_in else 0.0,
        "contention_per_voice": contention_per_voice,
        "drops_per_voice":     drops_per_voice,
        "voice_busy_ticks":    busy_ticks,
        "voice_busy_pct":      {v: round(100 * busy_ticks[v] / total_ticks, 2)
                                if total_ticks else 0.0
                                for v in VOICES},
        "total_ticks":         total_ticks,
    }
    return voice_events, stats


# -----------------------------------------------------------------------------
# Reporting
# -----------------------------------------------------------------------------

def fmt_assignments(routing: Dict[int, str], inverse: Dict[str, List[int]],
                    archetype_for: Dict[int, str], facts_for: Dict[int, Dict]) -> str:
    out = []
    for v in VOICES:
        chans = inverse[v]
        descs = []
        for ch in chans:
            arch = archetype_for.get(ch, "?")
            f = facts_for.get(ch, {})
            descs.append(f"ch{ch}({arch} n={f.get('count', 0)} med={f.get('median', '?')})")
        out.append(f"  {v}: {', '.join(descs) if descs else '(empty)'}")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("ir", help="path to AdLib sound IR JSON")
    ap.add_argument("--out", default=None,
                    help="explicit IR output path. Overrides --out-dir + naming.")
    ap.add_argument("--out-dir", default="data/ir/sid_downmix",
                    help="directory under which to write <LF>/<SO>__<policy>.json")
    ap.add_argument("--policy", choices=POLICIES, default="priority",
                    help=f"preempt policy (default: priority). Choices: {POLICIES}")
    ap.add_argument("--decay-ticks", type=int, default=DECAY_TICKS_DEFAULT,
                    help=f"ticks before held LEAD priority decays 1 step "
                         f"(default: {DECAY_TICKS_DEFAULT}); only used by "
                         f"priority-decay / priority-spill-decay")
    # priority-pinned tier flags. Channels are listed as comma-separated
    # ch numbers (e.g. "0,2,3" or "ch0,ch2,ch3"). Lower tier wins.
    ap.add_argument("--keep", default="",
                    help="priority-pinned tier 0 (must-keep) channels, e.g. ch0,ch2,ch3")
    ap.add_argument("--secondary", default="",
                    help="priority-pinned tier 1 channels")
    ap.add_argument("--last", default="",
                    help="priority-pinned tier 2 (lowest, opportunistic) channels")
    ap.add_argument("--drop", default="",
                    help="channels to discard entirely, e.g. ch5,ch6,ch7")
    # Per-voice filler eligibility (pinned-dedicated only). Channels listed
    # under --vN-fill are tier-1 fillers RESTRICTED to voice N. They never
    # appear on other voices. Useful when bass should only fill a specific
    # slot, or a sustained channel should only cover the gaps in one pluck.
    ap.add_argument("--v1-fill", default="",
                    help="(pinned-dedicated) channels eligible to fill V1 only")
    ap.add_argument("--v2-fill", default="",
                    help="(pinned-dedicated) channels eligible to fill V2 only")
    ap.add_argument("--v3-fill", default="",
                    help="(pinned-dedicated) channels eligible to fill V3 only")
    ap.add_argument("--tag", default="",
                    help="optional suffix appended after the policy name in "
                         "the output filename — useful for per-song variants "
                         "of the same policy, e.g. --tag no-ch1")
    args = ap.parse_args()

    def parse_ch_list(s: str) -> List[int]:
        out: List[int] = []
        for tok in s.split(","):
            tok = tok.strip().lower()
            if not tok:
                continue
            if tok.startswith("ch"):
                tok = tok[2:]
            out.append(int(tok))
        return out

    with open(args.ir) as f:
        ir = json.load(f)
    if ir.get("type") != "adlib_sound":
        sys.exit(f"expected type=adlib_sound, got {ir.get('type')!r}")

    # Map every declared instrument; filter INACTIVE.
    mapped_all = [map_instrument(ins, ir["events"], ir["header"]["ticks"])
                  for ins in ir["instruments"]]
    mapped = [m for m in mapped_all if m["archetype"] != "INACTIVE"]

    archetype_for = {m["channel"]: m["archetype"] for m in mapped}
    facts_for = {m["channel"]: m["facts"] for m in mapped}
    sid_patch_for = {m["channel"]: m["sid_patch"] for m in mapped}

    if args.policy == "pinned-dedicated":
        keep_chans = parse_ch_list(args.keep)
        if not (1 <= len(keep_chans) <= len(VOICES)):
            sys.exit(f"pinned-dedicated needs --keep with 1..{len(VOICES)} channels "
                     f"(got {len(keep_chans)})")
        routing = {ch: VOICES[i] for i, ch in enumerate(keep_chans)}
        inverse = {v: [] for v in VOICES}
        for ch, v in routing.items():
            inverse[v].append(ch)
    else:
        routing, inverse = route_channels(mapped)
    total_ticks = ir["stats"]["duration_ticks"]

    # Spill-eligible channel: the primary lead (most-noted LEAD_SUSTAINED).
    # Same selection as V2 routing, so they always agree.
    spill_ch: Optional[int] = None
    leads = [m for m in mapped if m["archetype"] == "LEAD_SUSTAINED"]
    if leads:
        primary = max(leads, key=lambda m: (m["facts"].get("count", 0),
                                            m["facts"].get("span", 0)))
        spill_ch = primary["channel"]

    # Build pinned tiers + drop set for the pinned-* policies.
    channel_tier: Dict[int, int] = {}
    drop_set: set = set()
    voice_eligibility: Dict[int, set] = {}     # ch -> {voices ch may play on}
    if args.policy in ("priority-pinned", "pinned-dedicated"):
        for ch in parse_ch_list(args.keep):
            channel_tier[ch] = 0
        for ch in parse_ch_list(args.secondary):
            channel_tier[ch] = 1
            voice_eligibility[ch] = set(VOICES)
        for ch in parse_ch_list(args.last):
            channel_tier[ch] = 2
            voice_eligibility[ch] = set(VOICES)
        # Per-voice fillers (tier 1, restricted to the specific voice)
        for vname, raw in (("V1", args.v1_fill), ("V2", args.v2_fill), ("V3", args.v3_fill)):
            for ch in parse_ch_list(raw):
                voice_eligibility.setdefault(ch, set()).add(vname)
                channel_tier.setdefault(ch, 1)
        drop_set = set(parse_ch_list(args.drop))
        if not channel_tier and not drop_set:
            sys.exit(f"{args.policy} policy needs at least one of "
                     "--keep / --secondary / --last / --drop / --vN-fill")

    voice_events, stats = simulate(
        ir["events"], routing, archetype_for, total_ticks,
        policy=args.policy, spill_channel=spill_ch,
        decay_ticks=args.decay_ticks,
        channel_tier=channel_tier,
        drop_set=drop_set,
        voice_eligibility=voice_eligibility,
    )
    pitch = adlib_pitch.annotate(voice_events, ir)
    played_on = {v: set() for v in VOICES}
    for e in voice_events:
        if e["type"] == "note_on":
            played_on[e["voice"]].add(e["channel"])

    print(f"=== Downmix to 3 SID voices: {args.ir} ===")
    print(f"Active AdLib channels: {sorted({m['channel'] for m in mapped})}")
    print()
    print("Voice assignments:")
    print(fmt_assignments(routing, inverse, archetype_for, facts_for))
    print()
    print(f"Policy: {stats['policy']}"
          + (f"  spill_channel=ch{stats['spill_channel']}" if stats['spill_channel'] is not None else "")
          + (f"  decay_ticks={stats['decay_ticks']}" if stats['decay_ticks'] is not None else "")
          + (f"  tiers={stats['channel_tier']}" if stats['channel_tier'] else "")
          + (f"  drop={stats['drop_set']}" if stats['drop_set'] else ""))
    print("Stats:")
    print(f"  note_on  : {stats['note_on_in']:>5} in -> {stats['note_on_out']:>5} out")
    print(f"  note_off : {stats['note_off_in']:>5} in -> {stats['note_off_out']:>5} out "
          f"({stats['stale_note_offs']} stale dropped)")
    print(f"  preempted: {stats['preempted']:>5} ({100*stats['preempt_rate']:.1f}% of note_ons)")
    print(f"  dropped  : {stats['dropped_by_priority']:>5} ({100*stats['drop_rate']:.1f}% — "
          f"new note < held priority)")
    if stats["spilled"]:
        print(f"  spilled  : {stats['spilled']:>5} (V2-busy lead notes routed to V3 instead)")
    if stats["dropped_by_drop_set"]:
        print(f"  drop-set : {stats['dropped_by_drop_set']:>5} (notes from --drop channels)")
    print(f"  contention by voice: {stats['contention_per_voice']}")
    print(f"  drops by voice:      {stats['drops_per_voice']}")
    print(f"  voice busy %:        {stats['voice_busy_pct']}")
    print(f"  pitch ({pitch['pitch_model']}): shift vs 1:1 per channel "
          f"{pitch['shift_vs_1to1']}, folded {pitch['folded_octave_down']}, "
          f"worst rounding {pitch['worst_round_cents']} cents")
    print()
    # Rough sense of "what survived" per source channel
    per_ch_in: Dict[int, int] = {}
    for e in ir["events"]:
        if e["type"] == "note_on":
            per_ch_in[e["channel"]] = per_ch_in.get(e["channel"], 0) + 1
    per_ch_kept: Dict[int, int] = {}
    for e in voice_events:
        if e["type"] == "note_on":
            per_ch_kept[e["channel"]] = per_ch_kept.get(e["channel"], 0) + 1
    # Notes that played at all are 100% kept; truncated notes still appear as note_on,
    # so this metric is "did the attack survive?". A truer fidelity metric would track
    # truncation. v1 keeps it simple.
    print("Per-channel attack survival (note_ons emitted / source note_ons):")
    for ch in sorted(per_ch_in.keys()):
        a = archetype_for.get(ch, "?")
        v = routing.get(ch, "?")
        kept = per_ch_kept.get(ch, 0)
        src = per_ch_in[ch]
        rate = 100 * kept / src if src else 0
        print(f"  ch{ch:>1} -> {v}  {a:<16}  {kept}/{src} ({rate:.1f}%)")

    out_path = args.out or derive_out_path(args.ir, args.policy, args.out_dir, args.tag)
    out_ir = {
        "version":  "1.0",
        "type":     "sid_voice_timeline",
        "metadata": {
            "source_ir":     args.ir,
            "tool":          "downmix_to_sid_voices.py",
            "policy":        args.policy,
            "spill_channel": spill_ch,
            "decay_ticks":   args.decay_ticks if "decay" in args.policy else None,
            "pitch":         pitch,
        },
        "voice_assignments": {
            v: {
                "channels":  inverse[v],
                "archetypes": [archetype_for[c] for c in inverse[v]],
                # Every channel that plays on this voice needs its patch,
                # including pinned-dedicated fillers (--vN-fill / tier 1+).
                # Before 2026-10-12 only routed channels got one, and the
                # PSID generator played fillers with waveform 0 = silence.
                "fill_channels": sorted(played_on[v] - set(inverse[v])),
                "patches":   {str(c): sid_patch_for[c]
                              for c in sorted(set(inverse[v]) | played_on[v])},
            } for v in VOICES
        },
        "events":   voice_events,
        "stats":    stats,
    }
    if os.path.dirname(out_path):
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w") as f:
        json.dump(out_ir, f, indent=2)
    print(f"// wrote voice-timeline IR: {out_path}", file=sys.stderr)
    return 0


def derive_out_path(ir_path: str, policy: str, out_dir: str, tag: str = "") -> str:
    """Map data/ir/sounds/LF_028/SO_101.json -> <out_dir>/LF_028/SO_101__<policy>[__<tag>].json"""
    norm = os.path.abspath(ir_path)
    # Find the LF_xxx parent directory if present
    parts = norm.split(os.sep)
    lf = next((p for p in parts if p.startswith("LF_")), None)
    so_base = os.path.splitext(os.path.basename(ir_path))[0]
    suffix = f"__{policy}" + (f"__{tag}" if tag else "")
    fname = f"{so_base}{suffix}.json"
    if lf:
        return os.path.join(out_dir, lf, fname)
    return os.path.join(out_dir, fname)


if __name__ == "__main__":
    sys.exit(main())
