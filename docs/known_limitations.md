# Known Limitations

Divergences from the original SCUMM engine that are **understood, reproduced
and deliberately not fixed yet**. Each entry records the mechanism, the blast
radius, why it is parked, and — where one exists — the live workaround.

This is not a bug list. A bug nobody has diagnosed belongs in an issue; an entry here means the cause is known and the cost of fixing it was
judged higher than the cost of living with it *for now*.

Format for new entries: **Symptom → Mechanism → Scope → Workaround → What a
fix costs**.

---

## A stop-walk is lost to a later animate; a zero-length walk counts as moving

**Symptom.** (1) MI2, Phatt arrival: the arrest scene hung with the guard at
the end of the path and Guybrush stuck below him (room 27, SC_048).
(2) MI1 finale at Stan's (room 59): "use root beer with LeChuck" gets
Guybrush punched again (to the dock, then once more) instead of ending the
game on the first try; `scenarios/part_4.jsonl` was recorded with this and
replays it.

**Mechanism.** Two divergences that interact:
- `animateCostume(actor, 252..255)` is ScummVM's chore 2, stop walking
  (`Actor::animateActor`).  SCUMM64 posts it to the one-byte
  `VM_STOP_WALK_ACTOR` mailbox, and *any* later `animateCostume` in the same
  VM tick clears that byte (`vm_rom.c`, OP_ANIMCOSTUME).  SC_048 does
  `animateCostume(8,255)` then `(8,245)` (turn) with no break, so the guard
  never stopped; MI2 has 46 scripts with this stop-then-animate shape.
- ScummVM's `Actor::startWalkActor` returns without walking when the actor
  already stands on the box-adjusted target.  SCUMM64's `walk_start_impl`
  always activates the walk, so for a pass the actor is "moving".  At Stan's
  the punch lands Guybrush on LeChuck's walk spot; the zero-length walk
  before the sentence trips SC_122 ("punch again if the ego moves").

**Scope.** Any stop followed by another animate in one tick (MI2 widely, MI1
in the finale's SC_122/SC_124); any walk to the spot an actor stands on.

**Workaround.** MI2 SC_048: `patches.json` `source_patches` swaps the
guard's stop and turn (turn, then stop), so the stop is the last animate.
MI1: none; the finale takes two extra punches.

**What a fix costs.** Planned in `docs/plans/plan_stop_walk_zero_walk.md`.
Making the stop survive alone (tried and reverted) broke MI1's finale and
the cart-1 chain.  Skipping the zero-length walk alone (tried as an
experiment) PASSES part 4 and shortens
the finale by one punch; the two together broke "pick up root beer".  The
sentence chain waits on a walking LEVEL (no walk-end event), so the
combined failure comes from the stop half, still to be diagnosed.  Land
the walk half first, then the stop half, then retire the MI2 patch and
re-record MI1 part 4.

---

## `keepText` is dropped: a kept line still times out

**Symptom.** MI2's card catalog (room 32): the picked card's subject, book
and blurb print over the raised card and vanish after one to three seconds
(longer text stays longer). In the original they stay until the card is put
back or another one is picked.

**Mechanism.** SCUMM's string escape `FF 02` (`keepText`) ends the message at
once (`_haveMsg = 0`, so nobody waits on it) but leaves the text on screen
until the next print or a clear. The reader (`tools/convert/re/scumm_disasm.py`
`read_string`, code 2) drops the escape, so a kept line is an ordinary
narrator line: shown for the talk delay (`60 + len * VAR_CHARINC` jiffies,
`gfx/bmptext_timer.s`), then restored away.

**Scope.** 88 MI2 strings carry it: the card, intro and "Meanwhile" captions,
the credits, the copy-protection prompts. Most of those are cleared or
replaced by their own script before the timer matters.

**Workaround.** None needed for the catalog's puzzle: the book's name stays
in the "Hmmm. `<book>.` I'll have to remember that." choice for as long as
the card is up.

**What a fix costs.** A text marker (the way `WIDE_TEXT_MARKER` rides at the
head of a line) that the reader emits for code 2 and the bmptext timer turns
into "no timeout, not active": WAIT_MESSAGE must not block on a kept line.
Every caption above would then stay until cleared, which needs a pass over
them.

---

## Room 39's actor scripting is partly dropped — two opcodes still missing

**Symptom.** In the hell maze (room 39): actors 10 and 11 have no costume;
actor 8 is never positioned.

**Mechanism.** Two converter drops, both for want of a VM opcode:

| Dropped op | Site | Effect |
|---|---|---|
| `ActorOps(10,[…Costume(Var[274])…])`, same for actor 11 / `Var[275]` | `LS_207` | `actor_ops sub=0x01` with a non-literal value. Costume-from-a-variable has no encoding, so both actors keep whatever costume they had. |
| ~~`putActorAtObject(8, Local[0])`~~ | ~~`LS_208`~~ | **Resolved by replacing the whole script**: LS_208 is the maze's reachability probe (actor 8 parked at the target, actor 9 walked to it from the ego, `getDist(8,9) < 8`), and SCUMM64's two NPC sprite slots were already held by LS_207's actors 10/11, so the probe never walked and always said "no". `tools/convert/maze_oracle.py` now computes the probe's answer at build time from the layout dispatchers, the box geometry and the objects' walk points, and emits a replacement LS_208 (patches.json `maze_oracle`). It self-verifies against a port of ScummVM's box code, and that port was checked against the real LS_208 running in an instrumented ScummVM. |

**Fixed:** the third drop, `Var[273] = getActorFacing(10)`, is gone —
`get_actor_facing` now has an opcode (`OP_GETACTFACING` 0x45 + var-form 0xC5,
GETACTOR query 7) and `ls.py`/`oc.py` emit it. Var[273] is written again, so
the guide's turn gates the navigator's head instead of firing on the entry
delay. That closed the game-wide gap too — 13 sites across `LS_202` (room 31),
`LS_201` (room 42), `LS_207` (room 39) and `SC_060/061/064/107/108/120/136/138`.

**Scope.** Room 39 only, for these sites; the var-costume gap is game-wide.
Neither can hang a script — each degrades into "the actor is in the wrong
state", not "the VM waits forever".

**Why it is parked.** Both want a new opcode in Bank 17, which used to have
**7 bytes free**. That is no longer the constraint — see "Bank 17 headroom"
below — but **MAIN is**: it had 4 bytes of slack when `getActorFacing` landed,
and paying for that opcode's ~40 B servicer arm meant evicting `ui_draw_verbs`
to HICODE. HICODE itself now ends at `$F18B` against a `$F1FF` ceiling, so the
next opcode that needs MAIN has to find its own tenant to evict first.

**Workaround.** None needed for playability. The actors still exist.

**What a fix costs.** No Bank-17 body relocation is needed. The expensive half
is MAIN, not Bank 17:

| Piece | Bank 17 | MAIN / elsewhere |
|---|---|---|
| `actor_ops` var-value Costume arm | a var-operand arm beside the literal one | the costume mailbox drain already exists; converter emit |
| runtime `putActorAtObject` | a new handler arm | object-position lookup via MAINCALL — budget ~40 B of MAIN, which is not there today |

For calibration, `getActorFacing` cost **13 B of Bank 17** and
**~40 B of MAIN**, and the MAIN half is what made it a day's work.

### Bank 17 headroom

Reclaimed: 7 B → 78 B (65 after `getActorFacing`), no relocation and
no behaviour change:

- **`-Oi` instead of `-O` on the `$(VM_ROM)` rule (+30 B).** cc65's `-Oi`
  inlines the `incax2` / `ldax0sp` / … runtime helpers into constant-address
  arithmetic. The codegen diff against `-O` is peephole-only.
- **Dead test bytecode (+35 B).** `_test_bytecode` in `vm/vm_fetch.s` was ~36 B
  of hand-written scheduler test script ("path to village", `walkActorTo`
  immediate/variable) that nothing had driven since the `TEST_VM_PHASE7` hooks
  came out of `game.c`. `vm_init_script_base` now points `SCRIPT_BASE` at a
  single `$A0` STOP byte, which is all a boot-time placeholder has to be —
  every slot sets `SCRIPT_BASE` itself on dispatch.
- **Write-only `TEST_BASE` shadow (+6 B).** `vm_init_script_base` mirrored the
  base into `$CF90/$CF91` "for restoring later"; nothing in the engine or the
  tools ever read it. Removing the two stores also hands two bytes back to the
  full page `$CF`.

If more is ever needed, the next lever in this bank is the opcode dispatch
itself: `vm_step_impl` is 9 KB of linear `lda $CFE9 / cmp #op / bne` chain over
117 arms, and the `lda` is re-loaded in every arm because cc65 cannot see across
the `jsr`s in the bodies (~348 B of pure reload). A `switch` does not help —
cc65 lowers it to the same compare chain — so collapsing it means a hand-written
jump-table dispatcher, which is a much larger and riskier change than anything
above.

**Not in this list, because it is not a divergence:** room 39 also drops 12
`setClass` calls (classes 10, 20 and 21 on objects 526/528/529/531 and actors
8-12). Those are dead writes. `scumm2mi64.class_alloc` allocates a runtime bit
for an `(object, class)` pair **iff some script sets it AND some script tests
it**, scanned over every `.dmp`; it allocates nothing for these pairs, so
nothing in the game ever reads them back. Dropping them is correct.

---

## FIXED: a queued putActor was invisible to a `getActorX` later in the same script chain

`putActor` is still queued (`drain_putact.s`), but `svc_getactor` now lands the
queue before it answers, so a script chain reads what SCUMM's synchronous
`putActor` would give it.  The fix costs 3 B of MAIN, because a MAINCALL
servicer already runs with HICODE mapped and can call `drain_putact_and_put`.

Room 65's `LS_202` is what forced it.  The climb down from the monkey head does
`putActor(ego, 71, 17)` and reads `getActorX(ego)` in the same tick to get the
ladder's x.  It read the x from room 12, so every step put the ego off the right
of the room, and the follow camera panned after him until the climb ended.

Room 39's `LS_202` still has its `YIELD` patch (`regenerate_039` in
`data/mi1-ega/regenerate_scripts.sh`).  It is now redundant but harmless.

The fix does not cover `getDist`: `svc_getdist` still reads positions without
draining the queue.

### `getActorWalkBox` and locked boxes

SCUMM64's box lookup answers the FIRST box containing the point, in index order,
where SCUMM's `_walkbox` is the open box `adjustXYToBeInBox` chose.  In
the rooms that rebuild their box matrix (MI1: 7 and 39), the scan
prefers an open box and falls back to the first locked one, and a locked stored
box goes back through that scan.  This matters where boxes overlap: at
(244,105) in room 39, boxes 2 and 48 both contain the point.  With box 2 and its
neighbours locked, the ego stored in it could not path anywhere.

Other rooms still answer first-match, locked or not.  There a lock does not gate
the path, so it does not strand the ego.  The maze-oracle probe still classifies
the ego by position, not by box.

### Related, FIXED: `putActorAtObject` on a `drawObject`-moved object

The converter used to resolve every literal `putActorAtObject(actor, obj)` at
build time from the object's *static* walk point. Room 39's caves all sit at
(0,0) until `LS_200`/`LS_201` draw them into the rolled layout, so `LS_204`'s
teleport put the ego in the top-left corner, where it snapped into walkbox 3.
Left layouts 2, 5 and 10 lock all of box 3's neighbours, so about 3 cave
trips in 10 sealed the player in with no exits. Now `ls.py` lowers
`putActorAtObject` on any object that a literal `drawObject(obj, x, y)` in the
same room moves to `OP_WALKOBJ` with bit 7 of the actor byte set ("put, don't
walk"). MAIN's `drain_putact_and_put` (`drain_putact.s`, called from
`game_change_room`'s entry settle and from `game.c`'s post-tick PUTACT drain)
resolves the live walk point, which `conv_drawobj.s` keeps in step with every
`drawObject`, and places the actor through the PUTACT path. Only `LS_204`'s
four sites qualify game-wide.

## `VAR_VIRT_MOUSE_X` is only rescaled where it is a walk/put OPERAND

**Symptom.** None reproduced. This is the unswept half of an earlier fix;
it is recorded so the next person who finds a click-coordinate
oddity looks here first.

**Mechanism.** `game.c`'s `handle_input` fills `VAR_VIRT_MOUSE_X` (SCUMM
gid 20 → SCUMM64 `Var[72]`, romcall.h `VAR_VIRT_MOUSE_X_SLOT`) with `scrn_x + (scroll_x << 1)` — deliberately
**SCUMM-scale**, for ScummVM parity, exactly like `VAR_CAMERA_POS_X`. The
engine halves it again at the doors that consume it as a coordinate
(`svc_getactor`'s neighbours in `game/vm_queries.s`: `svc_findobj` does
`game_x = scumm_x >> 1`). `walkActorTo` / `putActor` have no such door — their
var-form operand reaches the walker verbatim — so the converter now stages
those through a runtime `OP_XSCALE` (`opcodes.SCUMM_SCALE_X_GIDS`,
`_stage_x_operand` in `ls.py`/`oc.py`).

What is NOT staged is a read of `VAR_VIRT_MOUSE_X` inside an arbitrary EXPRESSION.
`ls.py`'s `_is_scumm_scale_leaf` still recognises only `Var[2]`, so
`Local[0] = VAR_VIRT_MOUSE_X - 40` keeps SCUMM units and anything compared
against it is off by 2x.

**Scope.** Room 42 `LS_204`, room 48 `LS_206`, room 57 `LS_201` and room 18
`LS_201` load it outside a walk/put operand.  (This list used to also name
room 28 `LS_220` and room 30 `LS_211`: those read SCUMM's own `Var[198]`,
the trial-progress array `Var[197+i]`, which once shared the SCUMM64 slot with the
mouse mirror.) Whether each is actually used as an x coordinate
has not been checked — some may be comparisons that want SCUMM units.

**Workaround.** None needed so far.

**What a fix costs.** Small: add `VIRT_MOUSE_X_GID` to `_is_scumm_scale_leaf`
alongside `SCUMM_SCALE_X_VAR`, which expands the leaf to `load; XSCALE`. The
reason it was not done blind is that it changes all 6 sites at once and each
needs its own read to confirm it is a coordinate and not, say, a
screen-half test.

---

## `walkActorToActor(a, to, 255)` walks *onto* the target (dist 255 only)

**Status.** Fixed for every numeric `dist` (43 of the 46 sites in
the corpus; one more passes 0). `dist` rides in an `OP_WALKDIST` (0x47) prefix
emitted right before the `WALKOBJ`; Bank 17 stores it in `VM_WALKOBJ_DIST`
(`$FFBE`), and MAIN's walk-to-object drain (`game.c` → `walkobj_apply_dist`,
`game/face_actor.s`, HICODE) offsets the resolved target exactly as
`ScummEngine_v5::walkActorToActor` does (`script_v5.cpp:3362`): `+dist` when
the target is left of the walker, else `-dist`, clamped at x = 0, before the
`rom_walk_adjust_pos` box snap. This was what hid Herman behind Guybrush on the
part-3 beach (room 1 LS_200, `dist` 30, ego at the right edge: a full overlap).

**What remains.** `dist == 255` means "the pair's scaled half-widths". SCUMM64
has no `getActorWidth`, and both 255 sites — SC_002's generic GIVE-to-a-person
branch and SC_043 — gate on `getDist` right after the walk against a threshold
that is not computed faithfully (next entry). Landing *on* the target is what
keeps those gates passing, so the converter deliberately stages no dist for
255 and those two walks still overlap.

**Mailbox caveat (accepted, budget).** Plain `WALKOBJ` does not empty the
mailbox (≈5 B of Bank 17). A dist can only attach to the wrong walk when two
`WALKOBJ`s land in one VM tick, which already loses the first walk (the drain
holds a single pending entry). The mailbox's empty value is `$FF`, not 0:
under-KERNAL RAM is never cleared at boot, so `apos_init` fills it together
with `ACTOR_POS`.

**What finishing it costs.** `getActorWidth` (or a constant 12-px SCUMM64
half-width pair, ScummVM's default actor width) for the 255 form, *and* a
faithful SC_002 reach threshold — the two must land together.

---

## SC_002's give-reach threshold is a leftover accumulator, not a computed value

**Symptom.** None observed — but the value the generic GIVE branch compares
`getDist` against is not the one SCUMM computes.

**Mechanism.** SC_002 builds its reach gate as
`Local[7] = getActorWidth(objB)/2 + getActorWidth(ego)` and then bails when
`getDist(ego, objB) >= Local[7]`. SCUMM64 has no `getActorWidth` opcode, so both
reads are dropped and only the trailing `+=` survives: the converted code is
`Var[64] = Var[64] + Var[0]`, i.e. an accumulator seeded with whatever `Var[0]`
happened to hold (the object-owner read a few instructions earlier).

This used to be invisible: `tools/convert/re/scumm_disasm.py` decoded
`0x6C/0xEC` as `sound_kludge`/`get_inv_count` instead of `getActorWidth`, so
`ls.py`'s misc-skip list dropped it under a name nobody would grep for. The
decode is fixed, so the build now prints
`WARNING: DROPPED get_actor_width at SC_002.dmp offset 218`.

**Scope.** One call site in the whole game — this one.

**Why it is parked.** With `walkActorToActor` resolving at runtime the ego now
walks *onto* the give target, so `getDist` is ~0 and the gate passes for any
threshold >= 0. The stale threshold only matters if the walk cannot reach the
target (unreachable box), where the ego stops short and the comparison becomes
a coin flip.

This walk is the ONLY one: MI1's click router does not pre-walk the ego
onto the clicked actor in C, so SC_002's own `walkActorToActor(ego, target, 255)` decides where the ego
stops. If giving to an NPC starts answering at random from a distance, the
stopping point is short of the target and this threshold is the cause: fix it
with the `getActorWidth` read below.

**What a fix costs.** A `getActorWidth` opcode. SCUMM64 already holds actor widths
in RAM (`ACTOROPS_WIDTH` writes them), so it is a small read — but it is one
site, and the behaviour it guards is currently correct for the reason above.

---

## Runtime class-24 (untouchable) changes do not survive a room change

**Symptom.** An object that a script reveals by clearing class 24 becomes
clickable as expected, then silently goes unclickable again as soon as you
leave the room and come back. If the script that revealed it was a one-shot
(a pickup, a cutscene), the object is **permanently unreachable** in that
save. Found on the ink in room 7, which blocks the part-2 voodoo
recipe.

**Mechanism.** SCUMM class 24 is "untouchable" — `findObject`/`obj_get_at`
skip an object that has it. SCUMM64 keeps it in a runtime bitmask at `$CEC4`,
indexed by the object's INDEX in `current_room_objects`, and
`obj_seed_untouchable` (`game/obj_class.s`, called from `game_change_room`)
**rebuilds that mask from the static `class_table.bin` data on every room
entry**. `conv_untouch.s` says so in its own header comment. Runtime
`setClass(obj, 24)` toggles — routed through the `OP_SETSTATE` `$FE`/`$FF`
sentinels — land on the mask and nowhere else, so the re-seed discards them.

ScummVM instead keeps `_classData[]` as persistent global state:
`putClass` mutates it, it is stored in savegames, and it is never re-derived
(`script.cpp` / `object.cpp`). The per-room seed is the divergence.

The reveal path itself is correct end to end — verified in VICE:

| step | ink untouchable |
|---|---|
| enter room 7, feather pen not yet taken | 1 |
| pick up the pen (its OC does `setClass(88,[24])`) | **0** |
| leave room 7 and return | **1** |

**Scope.** 129 objects take a runtime `setClass(…, 24)` game-wide. Most are
toggled by their own room's ENTRY script, which re-runs on entry, so the
re-seed is harmless — those objects self-heal. The exposed ones are the
roughly 33 that are **clear-only one-shots**, revealed by something that
cannot repeat. Known members include the ink (88), shovel (410), sword (402),
vase (630), hunk of meat (331) and root beer (907). Whether each is actually
reachable-then-lost depends on whether the player can leave the room between
the reveal and the pickup.

**Workaround (live, per incident).** Clear the object's bit in the mask by
hand over the VICE monitor, then pick the object up immediately — once it is
in the inventory the mask no longer gates it:

```python
# object's room-object INDEX, not its id: scan the RAM bundle at $0C20
#   header[10] = num_objects, records start at $0C20+45, 11 B each,
#   record[0:2] = obj_id (LE)
# then clear bit (index & 7) of $CEC4 + (index >> 3)
```

`tools/emulator/progress_snapshot.py` does not carry the mask (it is transient by
design), so a dump/restore will not preserve the workaround either.

**What a fix costs.** Persist the runtime override instead of re-deriving it:
a ~30-byte per-object bitmap that `obj_seed_untouchable` applies on top of the
static seed, and that `conv_untouch.s` updates alongside the mask. The catch
is that it holds cross-room state, so it MUST live inside `SAVE_VECTOR`
(`tools/checks/check_mem_collisions.py`) or it silently drops out of savegames — the
project's signature failure mode. Both candidate regions are full
(`obj_state` $1DF4-$1FCC exactly, `persist_val` $1970-$19A0 exactly), so it
means growing the save vector **and** the on-cart serializer **and**
`progress_snapshot.py`'s `REGIONS` together, with a `SAV_VERSION` bump and a
migration story for existing saves. Parked on that basis.

**Status: fixed for COMPACT ids only.** The engine stores the
override in bit 5 of `obj_state[id].state`, so a reveal (or hide) on an
object with a compact id (< `MAX_OBJECTS`) now survives room changes and
saves, even when a script in another room makes it. Room-only ids still have
no slot and keep the old behaviour. The only way to move one onto the working
path is `patches.json` `stateful_pins`, which gives it a compact id and
changes `SAVE_MAP_HASH` (saves need `tools/emulator/restamp_save.py`). Pinned so far:
the part-4 LeChuck hotspots 924/935/936/939, and 994, the melee-map shortcut
to the Sword Master (room 61's entry script reveals it).

A whole-game descumm scan found 43 room-only objects whose
class 24 is toggled by a script other than their own room's entry script.
Most are in-room toggles by local scripts, which is probably harmless. These
are cross-room and look like real losses (not verified in game): **968**
(revealed from room 36's entry script), **572/583** (hidden by the dam
explosion SC_044, room 15), **886** (revealed by SC_001 at boot). After 994,
only **one** compact id is free (235), so fixing more than one of these needs
the per-object override bitmap described above, not more pins.

---

## Music stalls briefly while a room's view decompresses

**Symptom.** The SID track cuts out for a fraction of a second during every
room load, then resumes. No other audible effect; playback is not corrupted
and the track does not restart. Introduced by the direct-from-ROM
view decompression (`docs/archive/plan_direct_view_decompress.md`).

**Mechanism.** The view is now decompressed by `view_loader`, a RAM blob at
`$0300` that maps the view's cart bank and runs zx0 straight out of it. The
blob runs under its own `SEI`, so no music IRQ can fire for the duration —
roughly 7 KB of zx0 output, a few frames.

Interrupts cannot simply be re-enabled around it. The blob selects the view's
bank with a bare `STA $DE00` and does **not** update the EasyFlash bank
shadows, so an IRQ landing inside it would find `EF_BANK_SHADOW` /
`EF_MODE_SHADOW` describing a mapping that is not live. That is the
`$80BB`-JAM class (`rom/efshadow.inc` rule 2) — a hang, not a glitch.

The previous loader could keep the music running only because it decompressed
from a RAM staging buffer with the cart already off. That staging buffer is
exactly what capped compressed views at 4352 bytes and hung room 18, so it is
not coming back.

**Scope.** Every non-fullscreen room load. Fullscreen rooms have always
behaved this way — the fullscreen loader has used the same in-blob
decompression since it was written — so this only equalises the two paths.
Nothing else in the engine is affected; the stall is bounded by the
decompression and ends when the blob returns.

**Workaround.** None needed; it is cosmetic.

**What a fix costs.** The blob would have to become shadow-correct: write
`EF_BANK_SHADOW` / `EF_MODE_SHADOW` before each `STA $DE00` / `STA $DE02`
(efshadow.inc rule 2), and then keep interrupts enabled across the zx0 body so
the SID IRQ can tick — the IRQ stub restores the mapping it finds in the
shadows around each tick. That means editing the hand-assembled blob bytes in
`build_crt.py`, which is fiddly: `view_loader` is derived by slicing
`fullscreen_loader`, and lengthening the prologue would move the zx0 body off
`$0376`, where its own absolute `JSR`s point. Either both blobs change
together, or the derivation has to start rebasing those JSRs. Parked as cosmetic.

---

## A cutscene(1) nested inside a bare cutscene keeps the verb panel drawn

**Symptom.** In one MI1 sequence the verb panel stays drawn (inert, no
pointer) where the original hides it.

**Mechanism.** MI1's scripts own verb visibility
(`ui_strip: "verbs"`): `SC_018` hides the
verbs with `saveVerbs` for `cutscene(1)`/`(3)` only. ScummVM runs
`VAR_CUTSCENE_START_SCRIPT` at EVERY `cutscene()`, nested ones included;
SCUMM64's `OP_CUTSCENE` runs it on the outermost one only (`vm_rom.c`). So a
`cutscene(1)` started inside a bare or `cutscene(2)` one never saves the verbs.

**Scope.** Statically one site: `SC_129` (`cutscene(2)`) starts `SC_148`
(`cutscene(1)`). Object-verb scripts are not traced by that scan.

**Workaround.** None needed; cosmetic. Input is off either way.

**What a fix costs.** Run the hook at every nesting level, which also moves
`SC_018`'s cursor/userput refcounts and `freezeScripts` onto every level —
a VM change to price separately.

---

## A sentence takes 7–9 passes to act; timers sized for the original can be unwinnable

**Symptom.** Room 19: light the cannon fuse, then "use pot", and Guybrush says
"It's much too dangerous to climb out there for no reason." The fuse
(LS_251) runs out before he reaches the nozzle.

**Mechanism.** Every query SC_002 makes (`getObjectOwner`, `getVerbEntrypoint`,
`getDist`) is a one-pass wait-for-result round trip, and the
sentence → SC_002 and startObject → handler handoffs each add a main-loop
deferral. "Use pot" → ego walking is **16 passes** in SCUMM64 and ~1–2 ticks in
ScummVM. Now that script delays are faithful, so the fuse no longer
hides it. Pass-by-pass ledger:
[sentence_pipeline_latency.md](plans/sentence_pipeline_latency.md).

**Scope.** Every click and script-issued sentence game-wide is sluggish. It only
*breaks* a puzzle where a script timer races a player click; room 19's fuse is
the one known case.

**Workaround.** `regenerate_019()` lengthens LS_251's delay 120 → 360
(data-layer band-aid, documented there). "Use pot" with the fuse unlit
also works and is race-free.

**What a fix costs.** The getOwner/getDist yields are load-bearing (room 35
and room 85 busy-wait on them), so the fix is "yield only when polled in a
loop" plus a nested startObject and a same-pass SC_002 start. That's engine work
in Bank 17 and MAIN, both tight. Parked.

---

## Speech: three small divergences from ScummVM's actorTalk

Found during the talk-colour audit (and the `VAR_TALK_ACTOR` / ego
talk-stop follow-up). None has a known visible case in
MI1 today.

**Symptom / mechanism.**

- **An actor outside the room still speaks.** ScummVM's `actorTalk` returns
  without drawing anything (and without touching `VAR_TALK_ACTOR`) when
  `!a->isInCurrentRoom()`. SCUMM64 draws the line in that actor's colour.
- **The first print of a frame wins, not the last.** Once a print has been
  routed to the `$FE` sentinel (global and streaming room scripts,
  `vm_rom.c` "Global script message source setup"), every later
  `PRINT`/`PRINTEGO` in the same tick is dropped by its `!= 0xFE` guard.
  In SCUMM each print calls `stopTalk` and replaces the previous one. Before
  `VAR_TALK_ACTOR` was maintained, this lost the ego's lines in room 71
  whenever the snore printed earlier in the same tick.
- **`print(255,[Text(" ")])` clears nothing.** The converter lowers it to
  `OP_CLEAR_TEXT`, which only advances the PC (and now sets
  `VAR_TALK_ACTOR` = 255). In ScummVM it is a narrator print that
  `stopTalk`s the current line. SCUMM64's line simply runs out its timer.

**Scope.** Any game. MI1's scripts mostly wait out lines with
`WaitForMessage`, which hides all three.

**What a fix costs.** The room check needs an actor-room lookup in Bank 17
(`ACTOR_ROOM_TABLE`, cheap). "Last print wins" needs the `$FE` routing to be
rewritable within a tick, and that is entangled with dialogue-source routing.
Clearing the text is a mailbox to `game.c` (bmptext restore).

---

## Actor palette: only a costume's main sprite colour can be remapped

**Symptom.** `ActorOps(actor, [Palette(slot, colour)])` recolours only part of
what it recolours in the original, or nothing. Visible cases in MI1: the
room-58 firefly's white/yellow core (it follows the halo instead); the village
pirates' random trouser/sash colours (only the shirt varies); the second
colours of room 39's, room 51's and room 34's actors; room 87's Sea Monkey
actor 9, whose black (64% of the figure) should be brown.

**Mechanism.** A C64 multicolour sprite pixel is one of three inks: two
shared by every sprite (mc0 black, mc1 white) and one per sprite (spr). The
pool bake quantises every EGA colour of a costume to the nearest of the
three, so the per-sprite ink usually stands for several EGA colours at once.
SCUMM64 (game.json `actor_palette`) honours a Palette op only when
`slot` is the costume's **main** spr colour — the EGA colour with the most
stand/walk pixels on that ink (`build_crt.costume_main_spr_src`, filled into
`vm/vm_fetch.s` `costume_sprsrc`) — by replacing the sprite's `$D02A..$D02D`
colour (`romcall.h` `ACTOR_SPRCOL`). That remap then also recolours the
other EGA colours sharing the ink. A remap of a colour quantised to mc0/mc1
cannot be per-actor at all. Further cuts: the ego is not covered (its
costume path is separate), except for one shape: a game that lists
`ego_silhouette` colours (Loom: room 65's SC_32/SC_33) gets the whole ego
sprite drawn in one colour while every listed colour maps to the same one
(`vm/vm_fetch.s` `ao_ego_palette`, `game/sprite_rom.s` `_ego_silhouette`;
`docs/archive/plan_lights.md` Phase 5); the palette is not saved (ScummVM saves
`Actor::_palette`), so a recolour lasts until the next costume change or
load; an actor dressed only by the AC table (no script setCostume) has no
known main colour and ignores Palette.

**Scope (MI1, 107 Palette ops measured).** 32 are inside
`if (VAR_VIDEOMODE == 4)` (CGA only, never run). Of the rest that resolve to
an NPC costume: about 20 hit a main colour and show; ~10 do nothing in the
original either (colour absent from the costume); ~25 hit a secondary or
shared colour and are lost. 12 target the ego.

**Workaround.** None at runtime. Recolours that are set once (room entry,
actor setup) and never animate — rooms 87, 34, 39, 51, 76, 25 — could be
baked at build time as recoloured pool costumes (ROM cost per variant, no
engine code); the half-sprite multiplexer design (an unbuilt idea) fixes one colour per actor, so a second per-actor ink is not an option.

**What a fix costs.** Build-time baking: a converter/build pass that applies
static Palette ops to a per-(room, actor) copy of the costume — a few hundred
bytes to ~3.5 KB of cart per variant. Animated remaps (firefly core, SC_110's
sword-fight pirates, 3%) have no fix within the one-ink-per-sprite rule.

---

## RoomColor (room palette) is baked only for metaroom pseudo-rooms

**Symptom.** A room whose entry script calls `RoomColor(a, b)` keeps its
normal colours, except in a forest-style pseudo-room.

**Mechanism.** SCUMM v4 `roomOps` SO_ROOM_PALETTE (`_shadowPalette[b] = a`)
recolours the whole screen until the next room load; SCUMM64 has no palette for
its bitmap and the converter drops the op.  `tools/graphics/gen_room_color_variants.py`
bakes the one case that needs only object images: constant remaps inside a
host room's `if (VAR_ROOM == alias)` branch, applied to the objects that
branch draws (MI1 forest 215: red flowers -> yellow, the trail the yellow
petal points at).  build_crt gives that alias its own object-image index row.

**Scope (MI1).** Not baked: room 33's entry (10 calls) and SC_152 (3), which
are not alias branches; any remap that would recolour the room background
(the tool reports and skips it); actors in a remapped pseudo-room (the
original recolours them too).  CGA-only calls never run.

**What a fix costs.** A background remap needs a recoloured view per remap
(a view is kilobytes); per-object variants cost one blob each plus a 2 + 5 *
objects index row.


---

## Actor classes: what `VM_ACTOR_CLASS` does not model

**Symptom.** None observed in MI1, Loom or Indy3. Listed so a new game's
divergence is recognisable.

**Mechanism.** Classes 20 NeverClip / 21 AlwaysClip / 22 IgnoreBoxes on an
actor live in the per-actor byte `VM_ACTOR_CLASS` (romcall.h; see
`docs/architecture.md`), written by `OP_ACTOR_CLASS` and read by the
walk, the putActor snap and the ego/NPC mask decision. Left out:

- **actorOps 18/19/20/21** (NeverZClip / AlwaysZClip / IgnoreBoxes /
  FollowBoxes) are still payload-skip stubs. None of the three converted
  games uses them (`tools/checks/audit_actor_classes.py`); a v3/v4 small-header
  game cannot reach 18/19 at all (o5_actorOps `convertTable`). ScummVM's
  20/21 also re-`putActor` an actor in the current room.
- **`_forceClip` is a boolean.** AlwaysZClip(n) and class 21 force
  z-plane `n`; SCUMM64 masks against its single walk-behind plane either way.
- **"No box" for a sprite NPC.** NPCs follow their walkbox's mask
  (`npc_masks.s npc_clips`). An
  IgnoreBoxes actor has no box and draws unmasked, as v4's
  `getMaskFromBox(kInvalidBox)` answers 0; but an NPC with no box for any
  other reason (no walkdata, nothing to snap to) stays masked, the ego's
  default too. ScummVM would draw both unmasked.
- **v5 games.** The VM's write masks are the v3/v4 shape (21/22 move the
  flag with the class bit). The converter therefore routes only class 20
  for a v5 title, whose 21/22 stay ordinary class bits — so a v5 actor's
  `_forceClip` / `_ignoreBoxes` are not modelled yet.
- **`classOfIs` on a variable actor** of class 20/21/22 still reads the
  static class table; only a literal actor gets the per-actor answer (one
  site in the three games, MI1 SC_064, literal).

**What a fix costs.** actorOps 20/21: ~20 B in Bank 17's actorOps arm (the
flag write) plus the re-putActor.

## Walkbox direction flags: walking only, no flip on free boxes

**Status.** The walker honours SCUMM's box direction codes
(`flags & 7`, ScummVM `Actor::remapDirection`): a code-1/2 box faces the
actor E/W or N/S by its movement, codes 3-6 fix the facing.  Room 18 (the
crack) locks every box to N/S, which is why its top-down ego costume CO_079
only has walk cycles for N/S; the village, hell-hall, crossing, church and
foyer stairs use the codes too.  `build_room.py` packs the code into bits
2-4 of the runtime flags byte (bit 5 = the X/Y flip of a code-1/2 box) and
`game/facing_delta.s` remaps the step's facing by `WS_CURRENT_BOX`.

**Not carried.**
- ScummVM also remaps a STANDING/turning actor (`faceActor`, the stand
  after a walk through `setDirection`): on a code-2 box a turn to the east
  answers north or south.  SCUMM64's `face_actor.s` applies the requested
  facing as is, so the ego can briefly stand E/W in room 18 after facing an
  object; the next step corrects it.
- A flip bit on a FREE box (code 0: room 7 box 4, YFlip alone, which
  mirrors the facing) is dropped by the repack.
- Under code 1 (2) a step with no x (y) movement keeps the last facing,
  where ScummVM reads the sign of the whole leg's delta.

---

## Lights: what the flashlight and dark modes do not model

**Symptom.** Small departures from ScummVM in dark rooms (`lights`, Var[9];
`docs/archive/plan_lights.md`, `docs/architecture.md` "Lights"):

- **Mode 0 (Indy3 only):** actors are drawn in their normal colours. ScummVM
  draws them with the dark palette (`actor_use_colors` clear).
- **Single-screen rooms ignore lights.** Only wide (scrolling) rooms go dark:
  a single-screen view cannot be repainted outside the room change. Loom's
  only dark room, 30, is wide. Indy3's room 73 (mode 0/11) is single-screen.
- **The window snaps to whole cells.** ScummVM moves it in 8-px strips
  horizontally (same as SCUMM64) and in 2-px steps vertically. SCUMM64 moves it a
  whole 8-px cell row at a time.
- **A row move fills in over ~2 frames.** The 7 columns are relit one at a
  time (~50k cycles). Nothing shows outside the window meanwhile; the new
  row appears left to right.
- **The window holds while a message is on screen.** It catches up when the
  message ends. Relighting a column under a caption would garble the text's
  colours.

**Mechanism.** Mode 0's palette needs per-actor palette work beyond Phase 5's
ego silhouette (Loom M6.3). Single-screen rooms need a repaint path outside the room change
(plan Phase 6). The rest follows from cell-based colour RAM and the
column-load cost.

**Scope.** Loom room 30 (the only dark room on the Loom carts) shows the last
three; the first two touch Indy3 only, whose dark rooms are not on a cart yet.

**Workaround.** None needed for Loom.

**What a fix costs.** Mode 0: Phase 5's sprite-colour override. Single-screen:
a view re-fetch from ROM plus the object passes, the same as the lit repaint
in `game/lights.s`. 2-px vertical steps: not on a cell display.

## Kid switch: a walk in progress stops

**Symptom.** Zak, dynamic ego: switching kids while one walks leaves that
actor where it is. ScummVM lets an actor in the room finish its walk.

**Mechanism.** The ego object walks on walker 0 and an NPC on the walker its
slot picks; `game/ego_bind.s` does not move a live walk between them.

**Scope.** Only a switch made during a walk, and only in a game with
`ego.dynamic`.

**Workaround.** None needed: the kid walks again on the next command.

**What a fix costs.** Re-issuing the walk's target for the parked actor (the
NPC walk start already exists) and for the bound one, and re-testing the
two-walker rules in `game/npc_walk.s`.

---

## Every global script is freeze-proof: a cutscene does not freeze the input script

**Symptom.** Loom, room 25 (the she-shepherd's hut): after the
conversation, clicking the door left the right half of the flock in room 24
black (the background strip that objects 438/440 normally cover).

**Mechanism.** ScummVM's `beginCutscene` → `freezeScripts` freezes every
script except the ones started freeze-resistant (the `F` flag of
`startScript`, inherited by `chainScript`). SCUMM64's `ss_global_alloc` sets
`INIT_FREEZE_PROOF` for *every* global. Loom's SC_006 (chained from SC_001
without `F`) therefore keeps running during a room-local cutscene. On the way
out, Bobbin crosses walkbox 2 and LS_200 starts LS_204, a cutscene (SC_002 sets
Bit[3438]). SC_006 is not frozen, so the door script OC 446 runs
`loadRoomWithEgo` mid-cutscene. The room change kills LS_204 before its
`endCutscene`, so SC_003 never clears Bit[3438], and room 24's entry script
skips LS_202/LS_203 (the flock objects, box flags and classes).

**Scope.** Any room where a room-local cutscene can start while the ego walks
to an exit whose handler changes room. Only Loom room 25 has been seen.

**Workaround.** `data/loom-ega/patches.json` `source_patches`: room 25's OC 446
waits while Bit[3438] is set before `loadRoomWithEgo` (tagged `port`, with a
`retire_when`).

**What a fix costs.** Honour the `F` flag for globals, gated by a `game.json`
dialect flag (Loom first): the converter passes the flag through and
`ss_global_alloc` sets `INIT_FREEZE_PROOF` only for `F` starts. It is a VM
bank change, and the Loom replays need a re-run. It is parked because the
pattern is rare; do it if more rooms show it.

## `setCameraAt` always repaints the whole view, even for a one-strip move

**Symptom.** Loom, room 34 (SC_087, the dragon flies left over the village,
cart 2): the pan was painfully slow, as if the whole room were
reloaded for every column. It took ~0.67 s per pass.

**Mechanism.** `main_loop.s` `setcamera` sends every `setCameraAt` that moves
the camera to `repaint_view`. That reloads the wide view, room objects, live
objects, every planted frame (`_anim_repaint_column $FF`) and the mask. ScummVM
v3–v5 (`ScummEngine::redrawBGAreas`, `gfx.cpp`) treats a move of exactly
±8 px (one strip) as `scrollLeft`/`scrollRight` and does a full redraw only
for bigger jumps. A script that steps the camera with `setCameraAt` one strip
per pass therefore gets a smooth scroll in the original and a full repaint
per pass on SCUMM64. Planted rows in the room make each repaint more expensive,
but they are not the cause.

**Scope.** Any script that moves the camera in small `setCameraAt` steps
inside a loop. Seen only in Loom SC_087 so far. A one-off `setCameraAt` jump
(room entry, cut to a new spot) is correct as is: ScummVM redraws fully there
too.

**Workaround.** `data/loom-ega/patches.json` `source_patches`:
SC_087's `setCameraAt(Local[1])` becomes `panCameraTo(Local[1])`
(opcode `B2` → `92`). A pan to a target one column away takes the ordinary
one-column scroll path. Measured in VICE: camera 152 → 0 in 9.0 s, one column
every ~0.24 s. The same commit fixes the loop's half-converted x (start
480 → 240, step 8 → 4), which is unrelated to this entry.

**What a fix costs. Cheap.** In `setcamera`, after the clamp: if the new
`cam_x` differs from `SCROLL_X` by exactly one column (4 SCUMM64 units), hand the
move to the scroll path (the same work `_cam_block` does for a pan step:
shift + `rom_scroll_load_wide_col` + per-column object/planted redraw)
instead of falling through to `repaint_view`. That is a few dozen bytes of
MAIN and no data changes. Once it lands, retire the SC_087 `panCameraTo`
patch (its `desc` says so). It is parked only because the data patch covers
the one known case.

---

## Box scan order: SCUMM64 picks the LOWEST box that contains a point, SCUMM the highest

**Symptom.** Where a point lies in two boxes (overlapping quads, a degenerate
path line drawn across a bigger box, a shared edge), SCUMM64 can start a walk in
a different box from the original, and the walk takes a detour. Loom room 15:
after the path behind the rock, `putActor(1,188,102)`
puts Bobbin at (94,102), which is inside box 2 (the beach) and on box 6 (the
cliff path). ScummVM picked 6 and walked him up the path; SCUMM64 picked 2, and
the walk to (224,92) went 2-3-4-5-6, back down the rock face and up again.

**Cause.** ScummVM `Actor::adjustXYToBeInBox` (actor.cpp) scans
`for (box = numBoxes; box >= firstValidBox; box--)` and returns the first box
that contains the point, so the HIGHEST-numbered one wins. SCUMM64's
`gfx/walkbox_asm.s` `fb_scan` (`_walk_find_box_impl`, and through it the
placement and walk-start paths) scans from box 0 up, so the LOWEST wins.
The stored-box hint (`walk_find_box_hinted`) hides it for an actor standing
still, which is why it shows mostly after a put.

**Workaround in place.** Loom LF_015/LS_200 source patch (patches.json, tag
`port`): the put moves to (200,98), on box 6 and just outside box 2.

**Proper fix (not done).** Reverse `fb_scan` to run from the last box down,
as ScummVM does. Every game shares this code and shared edges are common
(MI1 room 29 already relies on the stored-box hint to avoid a 1/6 flip), so
it needs the full replay runs of every game (MI1 carts 1-3, MI2, Loom, Zak)
before it lands. When it does, retire the room 15 patch (its `retire_when`
says so).

---

## Object z-planes are not applied at run time

**Symptom.** An actor that the original hides behind part of an object
image (the object's own z-plane, which SCUMM writes into the room mask when
it draws the object) stays visible. Loom room 15:
LS_200 draws object 343, whose z-plane masks everything below the dune's
crest, and walks Bobbin down box 3; in the original he sinks out of sight,
in SCUMM64 he walked visibly to the bottom of the screen.

**Cause.** SCUMM64 keeps one static z-plane per room (`zplane.png`, baked by
`convert_room.py`). bg_curation `zplane_objects` can bake an object's z-plane
into it, but only when that object is always drawn or the area is never
walked while it is not; room 15's beach box shares the mask bit, so 343's
mask cannot be baked.

**Workaround in place.** Loom LF_015/LS_200 source patches (tag `port`): the
walk down box 3 stops on the crest (180,91), and the walk back starts there.

**Proper fix (not done).** On `drawObject`, write the object's z-plane into
the runtime mask buffer for its strips (and restore the room's when another
state is drawn). Needs the object mask data on the cart and a mask-buffer
write path; retire the room 15 patches when it lands.

---

## VICE 3.3 (and possibly other old emulators): boots into the pause menu

**Symptom.** In VICE 3.3 (as still shipped by some distributions) every cart opens straight
into "Paused - click a slot. F5 resumes." instead of the title. VICE 3.8 and
3.10 boot normally, and so does a real C64.

**Mechanism.** The cart never runs KERNAL IOINIT, and `cia_init()`
(`src/util/compat.h`) writes CIA1 port A only, never port B. VICE 3.3 reads
`$DC01` as `$00` (every key held) until port B (`$DC01` or `$DC03`) is first
written, whatever `$DC00` drives. `pm_f5_down` (`game/pause_f5.s`) then sees F5
held on the first pass and opens the menu. A real CIA powers up with DDRB=$00
and its port-B pull-ups read `$FF`, so the hardware is unaffected. Not a VICE
setting: `-default`, joysticks off, empty control ports and the positional
keymap all read `$00` the same way. Verified: in 3.3, a monitor
write `> dc03 00` at boot makes the cart reach the title.

**Scope.** Emulator only, every game (shared init). VICE 3.4-3.7 not tested.

**Workaround.** Use VICE 3.8 or newer. In 3.3, enter `> dc03 00` in the
monitor; the keyboard then reads correctly (F5 should then close the menu;
only the poke at boot was tested).

**What a fix costs.** One `POKE(CIA1_DDRB, 0x00)` in `cia_init()`, ~5 B of
HICODE boot code. Not done: real hardware does
not need it.
