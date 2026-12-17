# Engine gaps for Loom / Indy3 / MI2, ranked by size

**Status:** backlog; the table below is the 2026-10-27 ranking and is not
kept current. Done since: #1 (viewport, MI2/Zak), #2 (`gen_global_map.py`),
#3 (ego ≠ actor 1), #7 (string ops, mostly), #8 (actor classes /
IgnoreBoxes), #13 (iMUSE stub), #14 (image verbs from another room), #19
(talk colours), and Loom's share of #6 (lights) and #11 (audio); more than 5
args is done via `arg_overflow`. Open: #4 (real-time sequences), #5
(freeze-resistant start), #9 (dialogue choices over 40 columns,
unverified), #10 (v3 walking), #12 (shake/intensity), #15 (InitCharset),
#16 (saveLoadVars), #17 (unverified), #18 (room transitions), the tail of
#20 (stopObjectScript, get_actor_scale), and the Indy3/Zak shares of #6 and
#11. Sources:
`docs/plans/plan_loom_ega_v3.md`, `docs/plans/plan_indy3_ega_v3.md`,
`docs/archive/plan_mi2_boot_slice.md` and an earlier v4→v5 delta study for MI2,
checked against the engine at the time so that items already shipped are
excluded. Those include saveVerbs/restoreVerbs,
the text-verb personality, stable/local object ids, image verbs, room hooks,
script timers, Local[7+] frames and the Format B player. Sizes are estimates
in focused weeks, including MI1 replay gating. RAM and MAIN pressure are
weighted heavily, because on this engine they usually cost more than the
logic does.

Goal: do the hardest and biggest items first, before the long tail of
diminishing returns.

## Not gaps

- **More than 2 NPC sprites.** Handled by planting actors into the bitmap
  and selectively removing unneeded sprites. The half-sprite multiplexer
  idea is not a priority.
- **Multiple z-planes.** Left out at the beginning. MI2 has 27
  multi-plane rooms and MI1 has 6 that SCUMM64 renders with one plane, so MI2
  can start with one plane too. If it is picked up later, the z-mask buffer
  (`$C000`, 20 B per row) must not overlap VM state; the VM slot state that
  used to sit inside it has since moved to MAIN.
- **Runtime actor scaling** (MI2 `setScale` → tier selector, NPC tiers).
  In progress separately.
- **Vertical scrolling.** No v3–v5 target needs it: before v7, ScummVM's
  camera has no Y axis (`camera.cpp` `cameraMoved`). The one MI2 case that
  looks like it, the Booty Island cliff (rooms 58 clifftop / 59 cliffbot,
  both 320×144), is `screenEffect(133)` / `(132)` around `loadRoom`. That is
  ScummVM `fadeIn` → `scrollEffect(133 - effect)` in `gfx.cpp`: a one-shot
  8-px-step wipe between two flat rooms. Effects 130–133 are used by only
  three scripts: SC_55 (look down the cliff), SC_46 (the cliff cutscene,
  58 → 59 → 58) and SC_58 (a cutscene starting in room 63, which preloads
  64 and 65). The scripts need no patch: treat 130–133 as a plain cut first
  (free). A directional colour-RAM reveal of one character row per frame
  can follow as polish (S). A true push-scroll (M) is not worth it for
  three scripts. Tracked under "Room transitions" below.

## Ranked list

| # | Feature | Size | Needed by | What for |
|---|---|---|---|---|
| 1 | **Variable viewport from SetScreen**: view top and height per room, a text band above the view, 128–200 px rooms in the builder and packer | **L** 3–5 wk | Indy3; MI2 | Indy3's normal view is 128 px at y16, plus 27 tall close-ups (176–200 px). MI2 has about 25 full-screen rooms. It touches the bitmap row base, z-mask rows, sprite Y origin, hotspot grid and text placement. Indy3 act 1 gets by with bottom padding (`plan_indy3_ega_v3.md` §2a); Venice onward does not. |
| 2 | **Globals and bits beyond 256**: a wider var window plus the converter remap | **L** 2–4 wk, limited by RAM | MI2 (215 distinct globals up to Var[597], 417 bits up to 787, indexed `Var[334+i]` arrays); Zak later | MI2's scripts do not fit the 256-slot window at $CC20. It needs 256–512 more bytes of RAM. Settle the RAM map before MI2 conversion starts. |
| 3 | **Ego ≠ actor 1**: sprite path, walk-speed cache, WAIT_ACTOR and camera keyed to `Var[VAR_EGO]` | **M–L** 2–3 wk | Indy3 | Henry is playable from the castle to the zeppelin, plus 12 cutscene ego swaps. This is step 1 of Zak's four-character refactor. Pickups and printEgo are already done (Indy3 M5 audit). |
| 4 | **Real-time sequences at C64 speed**: getActorX/Y/Width inside expressions, drawBox health bars per frame, area-4 digit keys and a joystick mapping | **M–L** 2–4 wk, the most uncertain | Indy3 | Fist fights (parallel scripts SC_35–46) and the biplane. Measure the frame rate in VICE first; whether to simplify is Indy3 plan Q4. |
| 5 | **Freeze-resistant and recursive startScript; chainScript with more than 5 args** | **M** ~2 wk, replay-gated | Loom (203 + 16 sites); probably MI2 | Scripts that survive a cutscene freeze. Loom M3.6 is still open. |
| 6 | **lights: darkness and flashlight** (values 0 / 8 / 12) | **M** 1.5–2 wk | Indy3 (catacombs 47/60/66, room 73 light switch in act 1); Loom (room 30, 37 sites) | A black room with a 56×56 window that follows the ego. Planned in `docs/archive/plan_lights.md`. |
| 7 | **General string resources**: PutCodeInString, SetStringChar/GetStringChar, getString | **M** 1.5–2 wk | MI2 (714 / 311 / 62 uses); MI1 | Library catalogue, spit contest, Wally's map, help text. Also retires MI1's slot-29 special case. |
| 8 | **Actor classes and v5 actorOps sub-ops**: classes 20–23 stored, `setClass(actor,0)`, IgnoreBoxes/FollowBoxes, AnimSpeed | **M** ~1.5 wk | Loom (418 sites dropped by the converter at the time); MI2 (175 / 42 / 14) | Actors that ignore boxes, never clip, or animate at another speed. |
| 9 | **Dialogue choices longer than 40 columns** | **M** 1–2 wk | Indy3 (98 of 216 choices, longest 63) | Wrap them, or lower them onto MI1's scrolling dialogue menu (Indy3 plan Q3). |
| 10 | **v3 walking** (findPathTowardsOld, no locked-box check while walking) | **M** 1–2 wk | Loom; Indy3 | Walking that feels like the original. |
| 11 | **v3 audio**: Player_AD tempo-map timing, truthful isSoundRunning, per-cart track subsets | **M** total, engine part **S** | Loom (about 18 min of music; SC_37/39/40 poll isSoundRunning); Indy3 (72 sounds) | Both games still build with `audio: false`. Mostly tooling and arrangement. |
| 12 | **Palette effects**: RoomIntensity dim/blank, SetPalColor flashes, ShakeOn/Off | **S–M** ~1 wk | MI2 (207 / 25 / 28); Loom (49 / 16); Indy3 (13 fade loops); MI1 (4 shakes) | Fades, darkness, flashes, screen shake. |
| 13 | **iMUSE stub**: `OP_SOUND_KLUDGE`. **Built**; no per-call-site table needed | **S** engine | MI2 (2,049 calls, about 200 result reads) | Keeps "wait for cue" loops and animation sync from hanging. Status answers truthfully, `get_param` and `query_queue` answer 0, and every poll in Part One exits on 0. |
| 14 | **Image verbs bound from another room** (`SetToObject(obj, room)`) | **S–M** | MI2 (inventory: 140 icons in room 94) | MI2's inventory. |
| 15 | **Runtime charset switching** (InitCharset) | **S–M** | MI2 (7 charsets); Indy3 (2) | Fonts per context. |
| 16 | **Snapshot save/restore; saveLoadVars** | **S–M** | MI2 (roomOps 9 around the credits restart); Indy3 (IQ series score) | Temporary state save; IQ across playthroughs (or drop it, Indy3 plan Q2). |
| 17 | **Text background restore clipped to the message's rows** | **S** | Loom | A message's background save/restore covers 5 rows from its top row, so a low message (row 19) restores over the distaff and undoes anything drawn there meanwhile. Fix: clip the save window to the message's real rows. |
| 18 | **Room transitions**: dissolve, oldRoomEffect, screenEffect 130–133 wipes | **S** | Loom; MI2 (51 screenEffect uses, including the cliff) | Cosmetic. See "Not gaps" above for the cliff. |
| 19 | **Talk colours, talk animation on empty text, runtime actor palette** | **S** | Loom (9 glow sites, Hetchel's two heads) | Cosmetic. |
| 20 | **Small ops batch**: stopObjectScript, getStringWidth, getActorScale, VAR_ROOM_RESOURCE upkeep, pickupObject room arg, v5 boot vars | **S** each, ~1 wk total | Indy3 (7 + 4 sites); MI2 | Long tail. |

Not in the table because it is converter work rather than engine work, though
it is on MI2's critical path: the v5 container reader, the 256-colour strip
and costume codecs, the v5 opcode decoding and the FL-object merge. That is
**L** on its own.

## Suggested order

1. **#1 viewport and #2 global space.** These are the two big items left,
   and both are mainly memory-map decisions that get more expensive as more
   things take fixed addresses.
2. **#3 ego and #4 real-time sequences when Indy3 leaves act 1.** #4 starts
   with a VICE frame-rate measurement, not code.
3. **#5 onward fit between those as they come up.** Most take a week or
   less.
