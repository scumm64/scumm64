# Per-script cutscene freeze (replace the "all globals are freeze-proof" proxy)

Status: **PLANNED**, 2026-09-11. Not started. Two Loom port patches wait on
it (the SC_006 hover gate and the room 25 hut door; their `retire_when` names
this plan). Note: the claim in `vm/vm_slot_helpers.s`'s comment that
"VM_SLOT_FREEZE_PROOF_MASK is only 8 bits" is outdated: a `_HI` mask for
slots 8-15 exists (`vm/vm_tick_phase1.s`).

> ## 2026-10-06 additions (Loom M3) — read with the review below
>
> - **A fifth global-start path exists:** `game/game_change_room.s`
>   `RUN_ROOM_HOOK` (plan_loom_ega_v3.md M3.4) starts VAR_ENTRY/EXIT hook
>   scripts via `rom_vm_start_global_script_nested` (every game). ScummVM starts them
>   with `runScript(n, 0, 0, ...)` — NOT freeze-resistant — so the new
>   freeze policy must treat them as freezable, unlike SCUMM64-only paths.
> - **Loom exercises this immediately:** its VAR_CUTSCENE_START_SCRIPT (SC_2)
>   does `freezeScripts(127)`; Loom's 203 freeze-resistant + 16 recursive
>   startScript sites are the other half of M3.6.
> - **Loom band-aids waiting on this (data, `tag: port`, `retire_when`
>   names this plan):** room 25 hut door OC 446 (wait on Bit[3438] before
>   loadRoomWithEgo) and, 2026-12-15, **SC_006 itself**: its per-pass
>   hover redraw (`startScript(8,[Local[2]])`) is skipped while Bit[3438]
>   is set.  (A first version held SC_006 in `while (Bit[3438])
>   breakHere;` waits, closer to the freeze, and soft-locked room 24:
>   LS_200's box-3 cutscene walk never finished while SC_006 was held --
>   cause not found, worth knowing before this plan freezes SC_006 for
>   real.)  Symptom it fixed: the room-22
>   Goodmold walk-in talk text (Pos 160,152) lost letters left of the
>   object icon, because each hover pass's SC_008 drawBox erased those
>   cells.  When this plan lands, drop both patches.
> - **Gate:** a full MI1 playthrough recorded with the record/replay
>   harness (3-4 chunks). A/B by replaying all chunks against HEAD vs the
>   change.

> ## 2026-09-12 review — read this before starting
>
> The underlying defect below is **real and still worth fixing**: SCUMM64 exempts
> every global script from the cutscene freeze, and SCUMM's freeze-resistance
> is a property of how a script was *started* (opcode bit `0x20`), never of
> "is it a global". That part of the plan checks out against ScummVM.
>
> But the plan is **no longer motivated by the room-021 banana bug**, and
> several of its supporting claims are wrong. Corrections, all measured:
>
> **1. The banana bug was not this.** It was `walkActorToActor` being dropped
> by the converter at every one of its 46 call sites — SC_002's generic
> GIVE-to-a-person branch among them — so the ego never approached the give
> target and the `getDist(ego, objB) >= reach` gate that follows always failed.
> Fixed 2026-09-12; the give now completes with `SC_023` live. The trace in
> "Observed failure" below was read the wrong way round: `LS_204` reads
> `Var[110]` *before* its `cutscene(2)`, so no freeze policy could have
> protected it. See `docs/known_limitations.md` for what the fix left behind.
>
> **2. "Its only reader is `vm_freeze_scripts`" is false.**
> `game/game_change_room.s:1620/1637` is a second reader — a separate freeze
> loop for cross-room inherited cutscenes — and it *additionally* exempts true
> globals by BANK (`bank != 0 && bank != ROOM_SCRIPT_BANK -> skip`, ~:1645).
> Flipping site 2 changes nothing on that path. It needs its own row in the
> decision table, and MAIN has ~9 bytes of slack, so editing it is not free.
>
> **3. The decision table is not the full set of "what makes a slot
> freeze-proof".** `vm/vm_tick_phase1.s:325-334` ORs the mask bit *directly*
> after slot init, bypassing `INIT_FREEZE_PROOF` — a duplicate of site 9.
> Benign today (both say 1), but it will not move when site 9 does.
>
> **4. Step 3 names two converter emit sites; there are at least five.**
> `ls.py:874` (the EN path — and the `background` flag is *discarded upstream*
> at `ls.py:684`, so it must be plumbed, not just read), `ls.py:2488` (the one
> the plan found), **`oc.py:1059` (not mentioned at all)**, `ls.py:1745` (the
> SCUMM64-synthesised `START_GLOBAL 14` dialogue dispatch — by the plan's own
> "leave SCUMM64-only paths freeze-proof" rule this should emit the `_BG` form,
> but a naive edit makes SC_014 freezable), and the two raw `0x2B` bytes in
> `patches.json`'s cart-2 boot handshake (`START_GLOBAL 23`, `START_GLOBAL
> 119`). `tools/build/objimg_hide_mine.py:244` also matches `OP_START_GLOBAL`
> exactly to resolve dynamic-hide call sites and would need the new byte too.
>
> **5. The census is understated ~2.5x.** "25 of 343" is right for global
> *scripts*, but the blanket exemption protects every global start from *any*
> script. Measured with `version=4` and the correct 6-byte SC header: 1652
> `startScript` sites, 204 carrying `0x20`, of which **62 target a global**
> (EN 17, LS 20, OC 9, SC 16).
>
> **6. Open question, answered.** Exactly **one** background var-form site
> exists in the whole game: `SC_047`'s `startScript(Var[192])` (the
> wandering-NPC spawner, already curated out in `regenerate_scripts.sh`). So
> site 4 = `0` is safe; say why rather than leaving it open.
>
> **7. "The prerequisite already exists" is half-true.** `oc.py:1046-1049`
> emits plain `OP_CALL` for every *non-recursive* start regardless of
> `background` (the comment admits it), so 9 OC room-local background sites
> already drop the bit.
>
> **8. Ground truth worth absorbing.** `beginCutscene` does not freeze. MI1's
> cutscene-start script is `Var[35] = 18` -> **SC_018**, whose last
> instruction is `freezeScripts(127)` (127 < 0x80, so freeze-resistant slots
> are exempt — the plan's semantics are right). Two consequences: SCUMM64 freezes
> *before* running SC_018 where SCUMM freezes at the *end* of it, and for
> `cutscene(2)` SC_018 deliberately tears the sentence down itself
> (`doSentence(254)` + `startScript(11)` + `startScript(12)` + `Var[180] =
> -1`). SCUMM64 drops `freeze_scripts` (`ls.py`'s misc-skip list) and also drops
> literal `doSentence(254)` (`ls.py:4303`, `pass  # no-op in SCUMM64`) even
> though `vm_rom.c:3339` implements the `0xFE` sentinel correctly — so that
> handler is reachable only from `oc.py`'s path, which writes `Var[107]` and
> emits a bare `OP_DO_SENTENCE`.
>
> **8a. Correction to 8, 2026-09-12.** "for `cutscene(2)` SC_018 tears the
> sentence down itself" is **backwards** — that block runs for every argument
> *except* 2. `ScummEngine_v5::jumpRelative(cond)` takes the branch when the
> condition is **false**, so in `scumm_disasm.py`'s output the `target` is the
> *skip* path: `cond_ne {var, value, target}` reads `if (var == value) goto
> target`, and SC_018's `cond_ne Local[0], 2` therefore jumps *over* the
> teardown when the argument is 2. (Cross-check: the converter emits
> `cond_zero` as `BAND; JNZ -> target`.) Same script, same misreading, matters
> elsewhere: SC_018 saves the verbs only for `cutscene(1)` and `cutscene(3)`,
> which is why SCUMM64 blanking the UI for all 244 cutscene sites was a divergence
> in its own right (since fixed for MI1: `saveVerbs`/`restoreVerbs` own verb
> visibility and `ui_strip` mode `"verbs"` keeps the strip in cutscenes).
>
> Bank 17 had 239 bytes free and MAIN 9 as of 2026-09-12 (`vm_rom_map.txt`,
> `game.map`) — enough for sites 2/3/4, not for much in `game_change_room.s`.
> (MAIN later went back to **0**.)

## The defect

`vm_freeze_scripts` (vm/vm_slot_helpers.s) exempts every slot flagged in
`VM_SLOT_FREEZE_PROOF_MASK`, and `vm_find_and_init_slot` sets that bit for
**every global script**. So no global script is ever frozen by a cutscene, and
a multi-frame cutscene does not get the stable world it exists to provide.

The routine's own comment already says this is wrong:

> It IS over-broad — it let SC_002 keep running through the SC_117 LeChuck
> cutscene during the r70→r72 transition — but removing it without a
> per-script replacement breaks more than it fixes.

The per-script replacement now exists (see "Why now"), so the exemption can go.

## Observed failure (the one that forced this)

Room 021, giving the banana to the monkey. `LS_204` (the room's
`VAR_VERB_SCRIPT`) opens its give branch with `cutscene(2)`, plays the monkey
animation, and only then re-runs `SC_004` to commit the sentence — a span of
many frames. Measured on hardware (cart2, 2026-09-11), sampling every 0.25 s
with the monkey parked and the cursor resting on it:

```
t=0.50  cut=0  V108=98 V109=2 V110=1   []        <- sentence intact
t=0.75  cut=1  V108=98 V109=2 V110=0   [204]     <- branch fires, V110 destroyed
t=1.25  cut=0  V108=98 V109=2 V110=0   []        <- cutscene over, nothing ran
```

`LS_204`'s branch runs correctly. By the time it re-runs `SC_004`, the sentence
state it depends on has been torn down by scripts SCUMM would have frozen, so
`SC_002` never dispatches the room's give handler and `LS_202`/`LS_203` (which
do `setOwnerOf` and bump the hunger counter `Var[253]`) never run. The banana
stays in the inventory.

Control: with `SC_023` **not** running (a `progress_snapshot restore` straight
into room 021 does not start it), the identical give completes —
`LS_202 Local[0]=98`, `LS_203` runs, `Var[253]` 0→1, banana owner 1→14.

This is not room-021-specific. It is every cutscene in the game.

## Ground truth (ScummVM)

- `ScummEngine::runScript(script, freezeResistant, recursive, lvarptr, cycle)`
  — `engines/scumm/script.cpp:146`; stores `s->freezeResistant = freezeResistant`
  at :206.
- `ScummEngine_v5::o5_startScript()` — `script_v5.cpp`:
  `runScript(script, (op & 0x20) != 0, (op & 0x40) != 0, data);`
  **freezeResistant is opcode bit `0x20`**, recursive is `0x40`.
- `ScummEngine_v5::o5_chainScript()` — `script_v5.cpp:834`:
  `runScript(script, vm.slot[cur].freezeResistant, vm.slot[cur].recursive, vars);`
  **a chained script INHERITS the caller's flag** — it is not 0 and not 1.
- `freezeScripts` — `script.cpp:1061/1070`: freezes every non-dead slot except
  the current one and those with `freezeResistant` (the `flag >= 0x80` arm is
  the "freeze everything" variant).

So freeze-resistance is a property of *how the script was started*, never of
"is it a global".

## Why now: the prerequisite already exists

- `tools/convert/re/scumm_disasm.py` already decodes the bit: every `start_script` /
  `call_script` instruction carries `background: True|False`.
- `tools/convert/scumm2mi64/ls.py` already **uses** it for room-local calls
  (~line 2469): `OP_CALL_BG` / `OP_CALL_BG_REC` vs `OP_CALL` / `OP_CALL_REC`.
- `vm_rom.c` already honours it there (~line 2252):
  `INIT_FREEZE_PROOF = (CACHED_OP == OP_CALL_BG || OP_CALL_BG_REC) ? 1 : 0`.
- Measured over the shipped global scripts: **25 of 343** `startScript` sites
  carry `0x20`. Those are exactly the scripts the blanket exemption was
  protecting (multi-stage global-driven flows, the title-screen chain).

**The gap**: `OP_START_GLOBAL` (0x2B) has no `_BG` variant, and ls.py emits it
unconditionally — so for *global* starts the bit is currently dropped on the
floor. Closing that gap is most of this work. Flipping the default without it
would freeze precisely the 25 scripts that must keep running → the deadlock the
old comment feared.

`VM_SLOT_FREEZE_PROOF_MASK` is **single-purpose** despite its comment implying
a dual semantic: its only reader is `vm_freeze_scripts`. Room-slot reaping
deliberately routes on BANK instead (`game/verb_dispatch.s:287`). Everything
else only maintains the bit across slot lifecycle. So repopulating it from the
right predicate changes nothing else.

## Design

Set `INIT_FREEZE_PROOF` from the real flag wherever SCUMM gives an answer, and
**keep today's behaviour (1) on the SCUMM64-only entry paths** where SCUMM has no
opinion. That way nothing which currently works can start hanging, and no
default has to be invented.

### Decision table — every `INIT_FREEZE_PROOF` write site

| # | Site (`src/vm/vm_rom.c` unless noted) | Path | Today | Target |
|---|---|---|---|---|
| 1 | ~2252 | `OP_CALL` family (room-local) | BG ? 1 : 0 | **unchanged** — already correct |
| 2 | ~2324 | `OP_START_GLOBAL` | `1` | `CACHED_OP == OP_START_GLOBAL_BG ? 1 : 0` |
| 3 | ~3437 | `OP_CHAIN_GLOBAL` | `1` | **inherit the caller's bit** (see below) |
| 4 | ~3572 | `OP_START_SCRIPT_V`, global branch | `1` | `0` (var form; see Open question) |
| 5 | ~3881 | `vm_start_impl` (room object script) | `0` | unchanged |
| 6 | ~3928 | `vm_start_global_impl` | `1` | **unchanged (1)** — engine-only path |
| 7 | ~4070 | `vm_start_local_nested_impl` | `0` | unchanged |
| 8 | ~4176 | dialogue script start | `0` | unchanged |
| 9 | `vm/vm_tick_phase1.s` ~252 | deferred sentence start | `1` | **unchanged (1)** — engine-only path |

Sites 6 and 9 are SCUMM64 inventions with no SCUMM counterpart (`SC_001` boot
dispatch, `rom_vm_start_global_script_nested` from `ui_send_scumm_input`, the
deferred sentence start, cross-room verb dispatch). Leaving them freeze-proof
is deliberate: it preserves current behaviour on every path where fidelity
gives no answer, and none of them is the bug.

### Site 3: chainScript inheritance

`OP_CHAIN_GLOBAL` must copy the **caller's** bit, because SCUMM does. Read it
from `VM_SLOT_FREEZE_PROOF_MASK` / `_HI` indexed by `ACTIVE_SLOT` *before* the
caller's slot is stopped, and stage that value into `INIT_FREEZE_PROOF`.
`bit_masks,x` and the LO/HI split at slot 8 are already in
`vm_slot_helpers.s`; mirror the test at `_vm_slot_stop`'s `cpx #8 / bcs`.

Do this carefully: `CHAIN_GLOBAL` is on the hot sentence path
(`LS_205 → SC_002`), and it sets `VM_YIELD_FLAG = YIELD_STOP` *before*
allocating the new slot, so the caller's mask bit is still set at that point.

## Implementation steps

1. **New opcode `OP_START_GLOBAL_BG`.** Free bytes as of this writing:
   `0x08 0x2F 0x54 0x81 0x82 0x83 …`. Prefer **`0x2F`** (adjacent to
   `OP_START_GLOBAL` = 0x2B). Add to `vm_rom.c`, `tools/convert/scumm2mi64/opcodes.py`,
   `OPCODE_SIZES` in `util.py` (2 bytes, same as `OP_START_GLOBAL`), and
   `tools/convert/disasm_mi64.py`. Run `python3 tools/checks/check_opcode_map.py --root .` —
   it gates duplicate values and var-form reachability.
2. **VM dispatch**: route `OP_START_GLOBAL_BG` into the existing
   `OP_START_GLOBAL` arm; the only difference is site 2's ternary.
3. **Converter**: in `ls.py`'s `start_script` handler, emit
   `OP_START_GLOBAL_BG` when `inst.get('background')` — mirroring what the
   `call_script` branch already does at ~2469. Two emit sites to cover
   (~line 874 and ~line 2488).
4. **Sites 2, 3, 4** per the decision table.
5. Rebuild both carts (`make GAME=mi1-ega CART=cart2`, then `make GAME=mi1-ega`
   so `name_bank.bin` returns to its cart-1 baseline).

Expect the emitted global blob to shift substantially: a changed opcode on 25
sites moves every downstream offset.

## Verification

**Primary (must pass).** Room 021, give the banana with `SC_023` live:
`LS_202` receives `Local[0] = 98`, `LS_203` runs, `Var[253]` 0→1, and the
banana's `obj_state` owner goes 1 → 14. Recipe under "Harness" below.

**Regression surface — this cannot be unit-tested.** The failure shape is a
*hang*: a script that should keep running gets frozen and the scene never
advances. Play through, watching for a cutscene that stalls:

- the intro / title-screen chain (the flow the old comment names),
- `SC_117` LeChuck cutscene and the r70→r72 transition,
- any room transition driven by a global,
- the part-1 → part-2 seam and the cart handoff.

A quick static sanity check before playing: after the build, confirm the 25
background sites actually emitted the new opcode —

```
python3 - <<'EOF'
d=open('data/mi1-ega/global_scripts/global_scripts.bin','rb').read()
print('OP_START_GLOBAL_BG sites:', d.count(bytes([0x2F])))   # crude, expect >= 25
EOF
```

## Risks and rollback

- **Main risk**: a global that needs to survive a cutscene but whose
  `startScript` lacks `0x20` in the original data. It would freeze and the
  scene would stall. Mitigated by leaving sites 6 and 9 freeze-proof, which
  covers every engine-initiated start.
- **Rollback** is one line: restore site 2's `1`. Keep the new opcode and the
  converter change (harmless on their own) so the bisect is a single edit.
- Do this **from a known-good save**, not mid-puzzle, so a stall is
  distinguishable from an existing bug.

## Open question for the implementer

Site 4 (`OP_START_SCRIPT_V`, global branch) is the var-form
`startScript(Var[N], …)`. SCUMM still carries `0x20` on the opcode there, so
the faithful answer is a `_BG` variant of `OP_START_SCRIPT_V` too. The table
proposes plain `0` because the known call sites (`SC_002`'s
`startScript(Var[116], [obj, …])` give hook) are ordinary foreground scripts.
**Check the `background` flag on the var-form sites before choosing**; if any
carries it, add the variant rather than defaulting to 0.

## Harness (hard-won; saves an hour)

- **Re-read `src/game.lbl` after ANY change to MAIN's size.** Probe addresses
  move. `_current_room` went `$E24C → $E245` during the getActorCostume work
  and a stale read showed a plausible `room = 255`, which sent the
  investigation chasing a boot-handshake ghost.
- **Reaching room 021 with `SC_023` live**: a `progress_snapshot restore`
  straight into a room does NOT start the cursor script, and the cart-2 boot
  handshake keeps driving room changes under a restored state. Instead:
  restore to room 2, poke actor 2's `_room` into `$CEE8`, queue the room change
  via `$CF60`/`$CF61`, wait for `LS_200` (`0xC8`) to appear and the monkey's
  x to land in 0..160, then click it to enter 021 the real way.
- **Injecting a click with no joystick**: patch `LDA $DC00` in `handle_input`
  to `LDA #$EF / NOP` for one frame, then restore. `fire && !fire_prev` makes
  it exactly one click and `$EF` holds every direction bit high so the cursor
  does not drift. Poking the `$DC00` latch does **not** work — DDRA is `$80`.
- **Screenshots**: VICE's text monitor takes them — `screenshot "<path>" 2`
  (2 = PNG). The sentence line is drawn into the bitmap, not screen RAM, so
  reading the PNG is the only honest way to check it. Screenshot from a monitor
  session *after* the one that poked, or you capture the pre-redraw frame.
- **Giving yourself a banana for the test**: edit a snapshot's `obj_state`
  region — object id 98 is `banana`, stride 2, `{state, owner}`, `owner = 1`
  means the player carries it. `progress_snapshot.py show` prints the decoded
  inventory to confirm.

## Related

- `docs/known_limitations.md` — add an entry if this is parked rather than done.
- The two fixes that exposed this: getActorCostume had no opcode, and
  `OP_START_SCRIPT_V` never copied args into a room-local script's locals.
- Second, independent timing window in the same scene, **not** addressed here:
  if the monkey is still wandering when the click commits, `LS_204`'s own
  `actorFromPos` misses it, because SCUMM64 walks the ego first and commits
  afterwards while SCUMM runs the input script at click time.
