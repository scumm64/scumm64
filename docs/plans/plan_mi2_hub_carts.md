# Plan: MI2 hub carts (one cart per island)

**Status:** Monkey Island 2 is playable end to end on four hub carts (Scabb,
Phatt, Booty, Finale; 2026-11-23), from Part One to the Big Whoop finale.
Open: the Part III light effects (the candle in room 79, the match in the
dark room), Look at on some carried items, saves that did not reach the disk
image, autosave rotation, and an N-cart check in `room_graph.py`. The rest of
this document is the original static audit, updated where marked; section 6
lists what only a run can settle.

## 1. The model

MI2 is not linear, so the carts cannot be a sequence. Each island gets a cart, and
travelling to another island means a save, a cart swap with a power cycle, and a load.

Decisions so far:
- A swap on every trip is acceptable.
- Saving must let the player change disk and retry when something goes wrong.
- Loading is mandatory: starting from any cart but the first requires a save disk.
- Carts may share rooms freely, as MI1's cart 1 and cart 3 already do.

## 2. Bottom line

The hub is feasible, and the audit found no blocker in the scripts themselves. Travel
restarts cleanly on the destination cart with one extra `startScript`. MI2 re-establishes
actors per room, so most of what a power cycle wipes comes back by itself.

Three things do need engine work, and none of them is optional:
1. **Object state:** `saveload.s` clears cart-local object ids on `$60`, which would
   reset an island's objects when the player returns (section 5.1).
2. **Renamed objects:** the rename table had 4 entries and was not saved, while MI2
   renames at least 17 objects the player can carry (section 5.2; built 2026-11-07).
3. **Cold-boot load:** a full load after a power cycle is a new path that nothing
   exercises today (section 5.3).

The two questions that could have changed the design are now answered, again
statically. **Globals fit without paging per cart,** with 6 table slots spare, 442 B of RAM and
no new opcode; this one is built and tested on Part One (section 5.6). **Only two strings must survive a trip,**
and neither needs a general string store (section 5.5).

## 3. Where the seams are

| Seam | Trigger | Type |
|---|---|---|
| Between islands | `SC_97(781/782/783)`, from room 82's three map objects and room 22 `LS_202` | Hub: repeats |
| Part 2 to Part 3 | `SC_50`, from room 20 `LS_211` (the swamp, on Scabb) | One-way |
| Part 3 to Part 4 | `SC_82`: rooms 69, 84, 85, 83 | Same cart if LeChuck and Dinky share one |

`LS_202` also holds inline `loadRoomWithEgo` calls to rooms 46, 27 and 7. Each is
guarded on `g298` matching that island, so they return the player to where the ship
already is and never leave the cart, provided the invariant in section 4 holds.

Rooms that must appear on more than one cart:

| Rooms | Why | Carts |
|---|---|---|
| 22, 24, 82 | Ship and map | Scabb, Phatt, Booty |
| 23 | Dread's cliff: its path leads only to room 2 | Scabb |
| 68, 70, 72, 73, 74 (1,920 px) | "Meanwhile" cutscenes `SC_103`..`SC_106`, played by `SC_97` through `g533` (section 3.1) | Phatt, Booty, Finale |
| 25, 68, 74 | `SC_101` (Part Two card), run from room 22 through `SC_67` | Scabb |
| 93 | Exits to Phatt 35/37, and also used by Dinky rooms 88, 90, 91, 92 | Phatt, Finale |
| 56 | `SC_139`, started from room 86 | Booty, Finale |

The cutscene rooms are view-only here, so the existing cameo mechanism should cut their
cost. Room 93 needs a check that its Dinky exits are unreachable from the Phatt side
(done, section 6 item 2).

Rough widths in SCUMM px, before the boot and ending rooms:

| Cart | Own rooms | Shared | Total |
|---|---|---|---|
| Scabb | 8,424 + cliff 320 | ship 1,280, card and scenes 68, 74: 960 | 10,984 |
| Phatt | 7,064 | ship 1,280, cutscenes 1,920, plus room 93 | 10,264+ |
| Booty | 8,544 | ship 1,280, cutscenes 1,920 | 11,744 |
| Finale (LeChuck + Dinky) | 9,592 | room 56 | 9,592+ |

MI1 averages about 10.9k px per cart, with free space left on carts 2 and 3. Whether
these fit is **not established**: costume frames and object scripts need measuring.

**Room 23 corrected (2026-11-05):** the first version of this table put it on all three
island carts. After the charter, `LS_202` leaves the cabin for room 7, 27 or 46, never 23.
To check when building Phatt and Booty: the cabin door (object 234) has a hard-wired exit to
23, so confirm it cannot fire there, or the off-cart guard would strand the player.

### 3.1 The "meanwhile" scenes do not need every cart

`SC_109` picks the scene from the map-piece count alone (`g532` 1..4 gives `SC_103`..`SC_106`),
and `SC_97` plays it on the next sail. Rooms: `SC_103` 68 + 72 (loaded as 130, a pseudo-room of
72), `SC_104` 68 + 70, `SC_105` 68 + 73, `SC_106` 68 + 74. A static search of the four scripts
finds no writes to game state, and the original already drops a scene: two pieces before
sailing overwrite `g533`.

A trip between islands touches two carts and `g533` survives the save, so a scene can play on
either side. Any two of the three island carts therefore cover every trip. Scabb must carry
25, 68 and 74 for `SC_101` anyway and is the tightest cart, so Phatt and Booty carry 70, 72 and
73, and Scabb does not.

The prologue on `SC_97` needs a gate: play the scene if this cart has its rooms, otherwise leave
`g533` pending for the other side of the trip. A sail that stays on Scabb keeps it pending.
Costumes for a scene (LeChuck's 77 and the others) must be on the same carts.
**Built 2026-11-22.** Phatt carries 68, 70, 72, 73, 74 and plays every scene. Booty has room only for
68, 72 and 73 (ROML and the orphan bundle's whole bank ran out), so it plays `SC_103` and `SC_105`.
Scabb plays none. The gate is a `global_script_appends` entry on `SC_97` per cart (Scabb, Booty):
it jumps over the `if (Var[533])` block, so the scene stays pending and rides the next trip's save.
Rooms 68/130/73 checked loading on Booty in VICE; a scene not yet watched end to end (`SC_103`
was seen playing over a black screen on Booty before this).

## 4. Resuming a trip

`SC_97` can restart from its entry on the destination cart. It starts from a blank room,
hides and restores the cursor itself, and its route depends only on saved variables
(`g523`, `g533`, the first-visit bits). Its background starts (`SC_162`, `SC_117`,
`SC_124`, `SC_96`) are music, which is inert while `audio` is false.

**Source cart:** a prologue on `SC_97` (`global_script_appends`) compares the
destination's cart with this cart.
- Same cart: fall through, no swap.
- Different cart: store the destination in a global declared in `game.json`, save,
  verify, then show the "insert cart" screen. A failed save offers a disk change and
  retries, as the current seam does.

**Destination cart:** patch `SC_1` at offset 2522, after its setup and before its branch
to `SC_92` (the intro). The prefix rebuilds verbs, constant strings, pseudorooms, the ego
and the charsets, which is exactly the state a power cycle loses. Then:

```
$60 state-only load
if travel global is set:
    startScript(16, [2])        ; see below
    startScript(97, [global])
    clear the global
else:
    $40 full load
```

**Why `SC_16(2)` is required:** room 82's entry runs `SC_16(1)`, which saves the verbs
away, stops `SC_22` and sets `Bit[782]`. Its exit normally undoes that, but after a swap
that exit never runs. `SC_16(2)` restores the verbs, clears the bit and restarts `SC_22`
and `SC_9`. Room 82's exit also blanks string 41, but `LS_209` writes that string before
reading it, so skipping the exit is harmless.

**Invariant:** in the cabin, `g298` names the island of the cart in use. Requiring the
writing cart on load (below) keeps this true.

**Part 2 to Part 3** uses the existing linear pattern: `SC_50` runs on the Finale cart,
which already has rooms 67, 68 and 70.

### Correction to the first proposal

The first proposal was to load a save on any cart that carries its room. **That is wrong.**
A save made in the cabin with `g298` = Phatt, loaded on the Scabb cart, would hit
`loadRoomWithEgo(27)` on leaving the ship. The engine's off-cart guard refuses it without
any message, and the player is stuck. A save must require **the cart that wrote it**, or
for a travel save, the destination's cart.

### Save header

Add a cart id and a generation counter. Autosaves alternate between two slots, and
Continue picks the newest valid one. The map hash must cover every cart's id layout.
Every cart shows the same menu, with New Game only on the first. On a wrong cart, the
prompt names the cart needed.

## 5. What a power cycle loses

| State | Stored | Finding | Action |
|---|---|---|---|
| Object state and owners | `obj_state` | Local range cleared on `$60` | **Must fix, 5.1** |
| Object names | `name_override`, 255 B | Saved, pruned per room as ScummVM does | Done, 5.2 |
| Running scripts | VM slots | Only `SC_22` needs restarting at a trip | `SC_16(2)`, section 4 |
| Verbs | `verb_table` | Built by `SC_21` in the `SC_1` prefix | Reboot restores them; exception in 5.3 |
| NPC costumes | `ACTOR_COSTUME` | Every room using a literal actor sets its costume in its own code | None for trips; see 5.4 |
| NPC positions | `ACTOR_POS` | Literal-actor gaps only in rooms 14, 56, 88, 91 | Recommend saving; see 5.4 |
| Ego costume | Engine | Boot sets 1; temporary changes are restored by the same scripts | Check in 6 |
| Pseudorooms | Build data | Set in the `SC_1` prefix | None |
| Constant strings | RAM | Set in the `SC_1` prefix | None |
| Mutable strings | RAM | Two cross a swap: 46 and 43 | **Must fix, 5.5** |
| Global variables | `$CC20`, 256 words + RAM regions | Whole-game map built | Done, 5.6 |
| `Var[553+i]` | `$1DB0`, outside the vector | One reference, in room 19 | None now; moves with the arrays in 5.6 |

Long-lived global scripts, by what restarts them:
- **Room entry:** `SC_23`, `SC_49`, `SC_167`, `SC_158`, `SC_45`.
- **Local to a room's scene:** `SC_54`, `SC_38`, `SC_40`, `SC_119`.
- **Music only:** `SC_120`, `SC_122`, `SC_141`.

None of them has to survive a trip.

### 5.1 Object state

**Built and verified 2026-11-06.** The original proposal assumed a shared stable id range,
and that does not fit: 221 objects counted as stable against 209 ids. That count was too
high, because a global script usually runs on one cart only.

`limits.object_cart_plan` in `game.json` lists each planned cart's rooms.
`gen_object_defs_wholegame.py` derives which carts can reach each object: its home room, any
room naming it, the carts that can start a global script naming it (a script nothing starts by
literal counts as every cart), and every two-way cart for a pickup. View-only cameo rooms do not
count. The boot warps past `SC_1`'s setup do not count either.

| Cart | Objects it can reach, of 209 ids |
|---|---|
| Scabb | 175 |
| Phatt | 209 (exactly full; room 93's shared objects are the first thing to trim) |
| Booty | 161 |
| Finale | 179 |

Each object has **one id**, reused only between objects that never share a cart, so all scripts
still convert once. `id_by_cart` lists the carts it exists on; on others it stays an inert pool
id, and tables are built per cart as before.

Everything built once for all carts must resolve ids without a cart. Room bundles are shared files, and object
image ids come from a raw reader: under `part1` a Phatt object's hotspot kept its raw id (bone 278, scripts 180),
and images were indexed under raw ids. `build_room.py` and `objimg_hide_mine.py` now resolve without a cart.

**The store** (`game/objstore.s`, `OBJSTORE_*` in `game_limits.inc`): 44 ids are used by different
objects across the two-way carts, so **118 B** in HIRAM, far below the 244 B bound, saved through
the object-bits stage. None of them is pickupable, so one byte of state each, and the owner is
always 15. A save copies this cart's objects into it, a load copies them back. The store is
zeroed at boot: RAM under the KERNAL survives a reset, and it held junk until that was added.
The save format is now version 14 with map hash `$11`, so **older MI2 saves do not load**.

**Class 24:** the store's bits are indexed by object (`cl24` in `object_defs.json`), so a saved bit
means the same object on every cart. 174 objects share 152 bits, and the bitmap cannot grow
because `$1D46` is the local-frame pool. Objects only on the one-way cart come last and wrap onto
bits of objects no one returns to. **Those bits must be cleared at the Part 3 seam: not built.**

**Verified in VICE:** mark Scabb's stick (id 26) state 5, sail to Phatt, boot the Phatt cart from the
travel save, mark Phatt's door (also id 26) state 9, save, boot Scabb and load: the stick is 5, and
Phatt's slice of that save holds the door's 9. A file edited so `obj_state` and the store disagree
loads the store's value. The bucket puzzle regression (Largo, laundry, swamp, door) matches.

### 5.2 Object names

**Built and verified 2026-11-07.** The audit, for the record: `setObjectName` stored text in a
4-entry table outside the save. 53 objects with literal ids are renamed outside `SC_1`, 17 of them
pickupable (grog mug and bottle, map piece, hankie, gloves, bucket and others), and `SC_63` renames
library books, including pickupable ids 302, 303 and 304. A fifth name overwrote slot 0 and slots
1-3 were never freed, so room 21's `LS_211`, which renames all ten jars on entry, left at most four
labelled; and a swap reset every carried item to its original name (the spit paper reads "spit
dripping down wall").

**The rule is ScummVM's.** `killScriptsAndResources` drops, on every room change, the new names of
objects owned by a room or by no one. Only an actor's items keep theirs; room scripts reapply the
rest on entry. So the table only ever holds this room's names plus the carried ones.

**Built** (`game/name_override.s`, opt-in by `limits.object_names` in `game.json`):
- A packed table of `{id, text, NUL}` entries, oldest first, text at most 31 characters (the
  `$03C0` buffer). MI2: 255 B, about 144 B of it for room 21's jars.
- `name_override_room_change`, called by `game.c` before each room change, drops every entry whose
  object has owner 0 or 15, or is a bundle or pool id (room-only by definition). Actor ids and
  `$E000+` ids are kept.
- When a name does not fit, the oldest name no actor owns goes first, then the oldest of all.
- `saved: true` puts the table in MAIN (`LOWCODE`), where the save code can read it inside the IEC
  window, as the last save region. Text is stored, not a message id, because the room that set the
  name may not be on the next cart. Save format v15 for MI2; by the version logic a v14 file loads without names (not run).
- Carried items keep one id on every two-way cart (5.1), so a saved name cannot land on another
  object there. Room objects that do share an id across carts are dropped at the first room change
  after the load, before any of them can be shown.
- Cost on Scabb: 256 B of MAIN (399 to 277 free) and 279 B of HITAIL code (945 to 661 free).
- MI1, Loom and Indy3 keep the old 4-slot code: MI1's debug build has no room for this in MAIN or
  HITAIL. MI1 cart 1 builds byte-identical (PRG and CRT) with and without the change.

**Verified:**
- `tools/tests/test_name_override.py` runs the 6502 code on a host CPU: replacement, truncation, the
  owner rule, all ten jars with three carried names, eviction order, and 1,600 random steps against
  a Python model. Planting a wrong owner test or an off-by-one size makes it fail.
- In VICE, Scabb then Phatt (the 7.1 route): three renames through the engine's rename mailbox
  (carried bucket 124, door 108 still in its room, pool object 16050). Entering the laundry dropped
  the door and the pool object, kept the bucket, and room 14's entry added "laundry guy". Leaving
  for the ship dropped that too. After the travel save and a Phatt boot, the table held the bucket
  alone, and hovering it in the inventory showed the new name.

**Not verified:** a rename by a real carried-item script across a swap (the test used the engine's
rename mailbox with a room message as the text), room 21's jars in VICE, and Booty (it builds).
**Known limit, not new:** a 31-character name runs past the sentence line into the verb row. Some
book titles reach it.

### 5.3 Cold-boot load

An F5 load within a session keeps the VM slots and the verb table in RAM. A load after a
power cycle has neither, and MI1's seams only use `$60` followed by a transition script.
So this is new, and manual saves depend on it. Known gaps:
- `SC_22` and `SC_9` must be started, as in section 4.
- Room 20's `LS_213` changes verb 11 to "Row to" and saves the verbs away. A save made
  while rowing would come back with "Walk to". Either refuse F5 there or restore it.
- Room scripts started by a click (not by room entry) do not come back. This matches
  the existing state-at-rest contract, but deserves a check in rooms 53 and 54.

### 5.4 Actor tables

Costume and position look safe by census, but a census does not see a placement behind
a first-visit flag. `ACTOR_POS` (30 B) and `ACTOR_COSTUME` (16 B) both sit under the
KERNAL, so saving them means staging as `OBJBITS_STAGE` does. The recommendation is to add them
anyway: earlier save holes (talk colours, actor classes, actor rooms) were each found
late and the same way, and ScummVM saves all of this.

### 5.5 Strings

Readers were matched to writers from the raw bytes, because the reader's text output
drops the `0xFF` codes. `%s` is `FF 07` plus a literal slot in v5. The copy-protection
scripts in LFL 108 were excluded, since `SC_1` skips them.

**Two strings cross a swap:**
- **String 46, the bones code.** `SC_88` picks one of 8 sequences at random, once, from
  room 60 on Booty. Rooms 72 and 80 on the Finale cart read it. The choice is not kept
  anywhere else, and `SC_1` writes a default into the slot, so a reboot would silently
  replace the code the player was taught. **Built 2026-11-20, without a save-layout change:**
  46 is MI2's `string_slots.choice` (patches.json). The converter lowers each of `SC_88`'s
  eight `PutCodeInString(46, ...)` to "store the code's number (1..8) in
  `global_space.string_choice`" (slot 245, the table's last spare word, so saved) and any
  other text (`SC_128`'s boot "XX") to 0. `GetStringChar(46, i)` pushes that number and `i`,
  and `OP_STR_GETCHAR` reads the letter from a 112 B table that `gen_game_limits.py` writes
  into Bank 17 (`GAME_STR_CHOICE_TABLE`); 0 when no code is chosen. Old saves keep loading
  (slot 245 is 0 in them: no code yet). The earlier plan (46 as `byte_array_slot`, 14 more
  saved words) would have changed the save layout, and the byte-array buffer is now the
  string store.
- **String 43, the prize ticket's description.** Room 33's entry rewrites it from the
  saved `g547`, but the carried ticket's Look at handler (object 354) can run on any cart.
  Fix: a source patch on that handler that prints one of two literal messages by `g547`.
  The ticket's name goes through the rename table (5.2). **Built 2026-11-20** (patches.json,
  whole-file patch on object 354's `OC.dmp`: `if (Var[547] == 1)` the circus line, else the Hook
  Island line, both copied from `LS_209`). It also fixes a case on Phatt: 43 and 44 together are
  113 B, so the store can evict 43 there too.

**Everything else stays within a room or a script:**
- Slots 29, 34, 35, 39, 40, 41, 42, 44, 45, 47 and 48 are written before they are read, in
  the same room or by the same room's entry.
- Slots 33, 36, 37 and 38 are filled by room 79's own scripts. Slots 33, 47 and 49 are
  also used by `SC_120`, which is music.
- Slots 26 and 28 are rewritten by boot or just before printing.
- Slots 30, 31 and 32 have no live reader. Slots 1 to 22 are boot constants, with no `%s`
  reader found.

Caveat: four scripts copy strings with a variable slot (rooms 34, 60, 79, 80). Each stays
within its room, but the slots were not traced at run time.

### 5.6 Globals

A hub cannot reuse a variable per cart without saving it, so the whole game has one map:
`tools/convert/gen_global_map.py` writes `data/mi2-dos/global_map.json` from the scripts and the
`global_map` section of `patches.json`. **Built and merged 2026-11-05.**

| In the 256-slot table | Words |
|---|---|
| Roles, including the 3 reserved for save request, save result and travel | 68 (with bits and class words) |
| Bit window, included above | 43 |
| Scalars and `Var[160+i]` kept in place | 80 |
| Scalars given a free slot | 93 |
| Shared always-0 slot and shared write-only sink (13 variables) | 2 |
| Spare | 6 |

The estimate above this table was wrong in two ways. Indexed bits take 43 words, not 36
(`Bit[407+n]` spans 104 bits and `Bit[615+n]` 77). Room 72 swaps two 48-word arrays.

**Outside the table: 221 globals in 442 B of RAM,** reached through `OP_LDA_INDEXED`, so no
new opcode. A literal access lowers to the indexed form (`util.lower_array_literals`). Ten
declared arrays take 352 B. The other 90 B are 45 overflow scalars: when the table runs
short, the least-referenced scalars that only room code touches become one-word arrays.

| Region | Bytes | Why it is free in MI2 |
|---|---|---|
| `$170A` | 32 | MI1's insult pool |
| `$1DB0` | 48 | MI1's three small arrays |
| `$190E` | 98 | `str29_buf`, past 14 B once kept for the bones code (now a table word, 5.5) |
| `$4171`, after VMSTATE | 264 | Reserved from MAIN: 863 B free becomes 589 B |

All four are saved, as one region each, with `SAV_VERSION` 9 + regions. **Per-cart paging is
not needed.** Room 72's 192 B serve only the Finale cart, so that is the first thing to
reclaim if MAIN runs short. Saves would then need per-cart layouts.

**Verified:**
- A/B on `part1.crt` with real clicks: boot to Woodtick, Largo dialogue, pick up, then six
  map trips (rooms 7, 16, 23, 4, 20, 7). Every trip landed in the same room. All bits and
  variables matched at five checkpoints, except the bug below and `Var[106]`, which rooms 16
  and 20 fill from `getRandomNr`. Screens matched apart from sprite-sized boxes (at most
  18x17, most likely the cursor) and one small 2x1 difference in room 4.
- The same run showed the bug's reverse direction: on the old cart, room writes to `Var[586]`
  (109) set `Bit[464,466,467,469,470]`, which are room flags. On the new cart they stay 0.
- The census gate went from 86 dropped global accesses to 37, all in the copy-protection
  scripts that never start. No new kind of loss appeared.
- MI1: `saveload.s` and `vm_main_state.s` assemble to identical code. For MI1, Loom and
  Indy3 the map functions are identities. Those games were not rebuilt.

**Not verified:**
- At the time of this audit only Part One's 27 rooms and the global scripts converted. The other 83 rooms were
  mapped but untested, and most RAM arrays are not reached yet.
- MI2 save and load with the new regions has not been run.
- Array and bit extents are read from the scripts, and a wrong one corrupts its neighbour.
  The generator refuses an undeclared base, but not a declared one that is too short.

**Part One layout bug (confirmed in VICE 2026-11-05; the map fixes it, all four now read 0).** `bit_vars.holes` lends
window words that look unused, but indexed bits reach them. `SC_1` calls `SC_85` with room
numbers, which sets `Bit[407+n]`. On `part1.crt`, the four slots read exactly the predicted
values from boot through Woodtick:

| `SC_85` args | Bits | Slot | Lent to | Reads | Effect |
|---|---|---|---|---|---|
| 11, 12, 13, 21, 22, 23 | 418..430 | 218 | `Var[550]` | `0x701C` | Juju bag item count: see below |
| 29, 30, 39, 40 | 436..447 | 219 | `Var[581]` | `0xC030` | Music only |
| 49, 50 | 456, 457 | 220 | `Var[582]` | `0x0300` | Music only |
| 85, 86 | 492, 493 | 222 | `Var[597]` | `0x3000` | None on Part One |

- **`Var[597]`:** every test on Part One's cart is `== 1`, which `0x3000` fails just as 0
  does, so the title timing did not regress. Room 60's `LS_212` also tests `== 0`, so
  the bones song would take the wrong branch once that room ships.
- **`Var[550]`:** `SC_125` counts items put in the juju bag and builds the doll at exactly 5.
  From `0x701C` it can never reach 5, so **the doll could never be made**. That handler
  needs later items, so it does not bite on Part One. What can show now is the bag's
  Look at and Open text, which branch on zero, if the player holds the bag.
- **Reverse direction:** room 13's `LS_211` writes `Var[581]` and `[582]`, which clears those
  room bits. Only `SC_64` reads them, and its callers are rooms 81 and 82, not on this cart.

Nothing was visibly broken on Part One's critical path, but this layout could not have
reached a later cart.

## 6. Open, in the suggested order of checking

1. **Ego state at the moment of travel:** confirm costume 1 from all paths into room 82,
   including room 81 (`LS_201`) and room 46.
2. **Room 93: on the Phatt cart since 2026-11-19 (48/64 banks).** It is the tunnel between
   the waterfall (35, the gaping hole, obj 360) and the beach (37, the cave, obj 371), played as
   pseudo-rooms 167, 166, 165 through doors 872/873. It is not a shortcut: the island map's beach
   (obj 247, `LS_207`) needs `Bit[525]` (set in the tunnel) and `Bit[92]`, so without it the beach
   and cottage are unreachable. The Dinky exits are not reachable from Phatt: door 874 acts only
   in pseudo 162..164, the elevator 877 is hidden outside 161 (`LS_200`), and 160..164 are entered
   only from each other and Dinky rooms. The converter drops the loads to 88/90/91/92 (warning
   census, `room_not_on_cart`). `SC_049` (lighting) runs only in VGA mode. VICE: waterfall →
   167 → 166 → 165 → beach and back, all doors.
   A room-change audit of every `loadRoom`/`loadRoomWithEgo` (2026-11-19) found no other way off
   an island past room 22 → map → `SC_97`, except the end of Part 2 (`SC_050` from the Scabb swamp,
   the finale handoff).
3. **`g298` invariant:** check every path into room 22.
3b. **Booty cart: built 2026-11-06, 55/64 banks.** Rooms 45..66 + 22, 24, 82, no cutscene rooms yet. Scabb to Booty
   verified through a real save and swap. Room 60 (tree planks, the bone dance) needed four things, all in `patches.json`:
   - `locals_in_globals`: the dance's Local[6] in slot 254 (animateCostume 8 B to 4 B), or the room is past 16 KB.
   - `single_holder_classes`: classes 22/23 (the oar's and the reinforced oar's hole) in slots 252/253. One of each exists.
   - `stateful_pins`: 667 (the ground) gets the compact id below hole 668, and `id_runs` makes the generator refuse a
     run that stops being consecutive. LS_205/206 order and step through 667..673, so climbing was dead.
   - `objid_globals` and `object_literals`: Var[163]/[164] and the literals no scan can classify.
   Verified by clicks through town, map and Big Tree: plank planted, climbed, climbed down; oar planted, stepped on, breaks, dance starts
   ("Do not attempt to adjust your set!"). Not played: the dance to its end, the reinforced oar, any other Booty puzzle,
   Phatt to Booty. Other rooms may order objects the same way; `id_runs` only guards what is declared.
   **Audited 2026-11-07** (every script, per-cart map): the library books (rooms 21, 28, 30, 43) were broken the same
   way and now run as `id_runs` 302..304; room 60's run grew to 674 and its object operands were double-remapped by
   `object_literals` (fixed); SC_48's jail spared the wrong object (x taint, fixed). The audit is a live-range scan of
   every script with the dialect reader (ordered compares, steps and arithmetic on object-holding variables), checked
   against each cart's id map; rooms not yet on a cart have no map to check against. Re-run it when the Finale cart exists.
3c. **Costume from a variable, 2026-11-06.** `Costume(Var[160])` in a map room's exit was dropped, so Guybrush left Booty's
   island map still wearing the map marker: a nearly empty sprite in every later room. The VM always supported it; `ls.py`
   and `oc.py` now emit it (12 sites plus a literal one in an object script, room 62).
   **`sound_only_stubs`:** room 50's `LS_212` is a music sequencer whose only yield depends on a non-zero sound result, so
   with no sound it froze the VM entering Stan's shop. `SC_141` (Finale) has the same shape: stub it when that cart is built.
4. **Orphan object scripts: built 2026-11-06.** `orphan_scripts` on a cart packs the handlers of items whose home
   room is elsewhere, verb 91 (the icon) included. Phatt carries 80 objects and 352 handlers, past the header's
   255, so `build_orphan_scripts.py` splits donor rooms into several bundles (11 KB and 5.6 KB); Scabb has 50 objects,
   9 KB. A handler that starts a home room's local script still cannot run off its cart.
5. **Tooling:** `room_graph.py` handles two carts. It needs an N-cart check that fails
   the build on an unreviewed off-cart edge.

## 7. Verification plan

- **Swap harness:** drive a trip in VICE, save, reset, boot the destination cart, and
  compare the state vector against the source's plus a screenshot of the arrival.
- **Cold-load soak:** for each room on a cart, save, power cycle, load, and compare
  actors and hotspots with a same-session load. This finds 5.3 and 5.4 gaps directly.
- **ScummVM reference:** compare actor costume and position at each `SC_97` entry.

## 7.1 The trip as built (2026-11-06)

Both ends are data, `global_script_appends` in `patches.json`, in the MI1 seam pattern. Var[95] and
[96] are the save mailbox, Var[97] the destination, slot 9 the travel save.

- **Prologue on `SC_97`:** the destination compared with this cart's island. Same: sail on. Different:
  save, verify with a probe, ask for the other cart.
- **Handshake on `SC_1`, Phatt only, at the branch past its setup:** state-only load, `loadRoom(82)`,
  then `SC_97` with the destination. This differs from section 4: going back to the map makes `SC_110`
  sail across it, and room 82's own entry and exit handle the verbs, so no `SC_16(2)`.

**Phatt cart:** 22 rooms, 45 of 64 banks, about 684 KB free before curation. All 19 of its own rooms
converted first time, with no costumes curated.

**MI1 replays on this batch:** cart 3 PASS 53, cart 2 PASS 627, cart 1 from the first trial PASS 574, full chain
stops at the known event 109.

**Not done or not verified:**
- **Scabb handshake built 2026-11-06.** A trip to Scabb saves to slot 0; other trips stay on slot 9 (menu slots are 1..8).
  On boot Scabb probes slot 0: a drive still waking answers "no device", so that retries for about 4 s; anything else
  invalid means a new game, with no prompt. Verified: new game on an empty disk, new game with only a Phatt-bound save,
  Scabb to Phatt to Scabb with Scabb's object state and inventory intact, walking afterwards.
- **Travel saves are consumed (2026-11-07).** Mailbox command `$20|slot` deletes a slot's file (DOS scratch through
  the existing `iec_scratch`; opt-in `limits.save_delete`, so other games keep their bytes). Each handshake deletes its
  slot once the state-only load succeeds, before `loadRoom(82)`. A later power-on of Scabb with that disk is a new
  game, and Phatt/Booty no longer find a stale trip. Phatt and Booty still share slot 9: the wrong cart loads the save,
  deletes it, and `SC_97`'s prologue saves it again (the destination is in Var[97]) and asks for the other cart.
  Verified in VICE: Scabb to Phatt (slot 9 gone after the load, arrival at room 27); a Scabb-bound slot 0 resumed
  into Woodtick with the inventory and was deleted, and the next boot played the intro; a Phatt-bound save on Booty
  was rewritten and the swap prompt shown. The prompt still doesn't name the island. After an arrival the travel save
  is gone; the F5 pause menu (slots 1..8) still saves, but a menu save only loads on the cart that wrote it and nothing
  checks that (no cart id in the header), and there is no load at power-on.
- No autosave rotation. The menu and cart id in the header are built (section 9).
- Clicking Booty asks for a cart that does not exist.
- Phatt's arrival plays through `SC_48` (wharf, the governor's feast, the jail) with auto-clicked first
  options. The rest of its rooms have not been played.
- **`LS_200`'s `WaitForActor(Local[0])` compiles to "wait for actor 1"**, the fallback for a local staged from
  the ego, so room 44's guards re-issue their walks without waiting. Not fixed.
- **Clicks during `SC_48`'s first 6 s of a menu** wait until its timed branch, which holds the only click-wait
  the converter injects. The governor dozes first, then answers. Not fixed.
- **The voyage is invisible.** `SC_111` traces the route one dot per tick through `SC_112`, 563 steps from
  Scabb to Phatt, and `drawBox` with variable coordinates compiles to nothing outside a `label_font` game. So
  the map looks frozen for about 100 s at real speed, with the cursor off. Next to fix.
- Five dropped expressions in rooms 33 and 34 (`Bit[46]` from an embedded `getRandomNr`), 15 more
  `setClass` with no storage bit, and 2 non-literal costumes: in the census, not reviewed.
- Does the player keep island items entering Part 3? `SC_50` does not clear them. If so, Finale must
  reach them, and its 179 objects grow. Finale may need splitting at Part 4.

## 9. Booting an island cart from a menu save (built 2026-11-19)

**The fault.** A save made with the F5 menu on Phatt or Booty cannot be used
after a power cycle. The island carts' `SC_1` handshake (7.1) only looks for
the travel save in slot 9; with none it prints "Insert your travel save disk"
and retries forever, so the F5 menu is never reached. The travel save itself
is consumed on arrival. The only way back is to boot Scabb, start or load a
game there, and sail. Seen 2026-11-19: a slot-5 save, made in Phatt's
library (header room 30), could not be resumed on a rebuilt Phatt cart.
Scabb has the milder form: with no slot-0 trip it starts a new game, and its
menu saves load only after the intro.

**Stopgap used that day (not a feature).** A copy of the menu save, with
Var[97] set to the island's map object (Phatt 783, Scabb 781, Booty 782; the
`SC_97` prologue compares against it), its byte-sum checksum (header bytes
10-11, the sum of every byte after the 13-byte header) fixed up, written as
slot 9. The cart then takes it as a trip: state-only load, map, and on to
the island's dock, not the saved room.

**Design.**

1. *Cart id in the header (save v16).* One more header byte: the cart that
   wrote the save (game.json cart index). `save_read` refuses a file from
   another cart with a new result code, `ERR_OTHER_CART`, which the menu shows
   as "Saved on another island's cartridge." A travel save is written on
   one cart and read on another, so the trip paths keep their state-only
   load ($60|slot), which skips the check. v15 files (no id) fall back to a
   room test: the header room must be on this cart, and a ship or map room
   (22, 24, 82, on every cart) also needs `g298` in the save to name this
   cart's island (the cabin invariant, section 4).
2. *A boot menu on every hub cart.* The `SC_1` handshake keeps its first step
   (a trip for this island in slot 9: state-only load, delete, map). When
   there is no such trip, instead of retrying it asks the engine to open the
   F5 menu in BOOT mode: the Load row only, no Resume, status line "Load a
   game saved on this island." A successful load is the normal full load
   ($40|slot: state, then the saved room at the saved position). New request
   code `$10` on the save mailbox ("open the load menu, boot mode"), answered
   when the menu closes, so the script never runs past it without a game.
   Scabb opens the same menu after its slot-0 probe fails, with a "New game"
   entry that returns to the intro.
3. *No pre-probing.* The menu does not probe the eight slots when it opens
   (`pause_menu.c`: eight header reads stall a real 1541 for seconds); a
   click on an empty slot answers "Empty slot." as today.

**Engine/game split.** The menu mode and the `$10` request are engine
features with no island knowledge; the cart index comes from game.json; the
decision to open the menu is the converted `SC_1` handshake (patches.json),
as the trip itself is.

**Steps.**
1. Header byte + `ERR_OTHER_CART` + v15 room fallback (`saveload.s`,
   `tools/emulator/progress_snapshot.py`, the save-vector guard), MI1 untouched (its
   carts already refuse each other through `SAVE_MAP_HASH`).
2. Boot mode in `pause_menu.c` and the `$10` request.
3. The three `SC_1` patches (Phatt, Booty, Scabb).
4. A tool, `tools/games/mi2_save_tool.py`, that prints a save's header, cart and
   Var[97] and can turn a menu save into a trip (the stopgap above), for
   testing.

**Verification.** In VICE with a 1541 trap drive: power on Phatt with (a) a
Phatt menu save only, it opens the menu and loads into the saved room;
(b) a Booty menu save only, "Saved on another island's cartridge.";
(c) a Phatt trip in slot 9, today's arrival; (d) an empty disk, the menu
with every slot empty and no way past it; (e) the same on Scabb, plus "New
game". MI1 carts byte-identical, part-one replay as today.

### 9.1 As built (2026-11-19)

Changes from the design above:
- **No version bump.** The cart id is the high nibble of header byte 9 (the flags byte, whose bit 0
  is "ego position valid"; bits 1-7 were always 0). It holds the cart's index in
  `limits.object_cart_plan.carts` plus 1, so the woodtick test cart (an alias) shares part1's id.
  A file with nibble 0 is one written before this change. v15 files load as before, and
  `SAV_VERSION` and the region count are untouched.
- **Room fallback only.** A file with no cart id loads if its header room is a room on this cart.
  The `g298` test for the ship rooms was not built. A cabin save from before 2026-11-19, loaded on
  the wrong island's cart, can still strand the player; `tools/games/mi2_save_tool.py stamp` gives such a
  file its cart.
- **Orphan rows are not rooms.** `build_crt.py` files each orphan-script bundle in the room table
  under its donor room's id (Phatt: 7, 8, 9...; Booty: 7, 30...), with view bank 0. So
  `_lookup_room_bank` says "on this cart" for those ids. With `GAME_CART_ID` it now leaves the row's
  view bank in `$FD`, and the fallback refuses 0. **The off-cart guard in `game_change_room.s` has
  the same hole and is not fixed.** A save stamped with this cart but naming a donor room (only a
  hand-made file can) loads the bundle as a room and hangs.
- **Wording is cart-neutral:** "Load a saved game." and "Saved with another cartridge."
- **The menu runs while the screen is blank.** `SC_1` reaches the handshake with `VM_BLANK_SCREEN` set
  from boot, and that branch of `main_loop.s` never called `pause_menu_frame`, so the menu drew but
  took no input. It now owns the frame there too (`SAVE_BOOT_MENU` builds only).
- **Handshakes** (`tools/games/mi2_handshakes.py` is the source; `--write` regenerates the bytes in
  `patches.json`, `--check` compares):
  - Phatt and Booty: state-only load of slot 9. A trip arrives as before. "No device" prints
    "Switch on disk drive 8, then wait a moment." and retries. Anything else opens the menu ($10).
  - Scabb: probe slot 0. "No device" is retried about 4 s, then a new game, as before; a trip resumes
    as before. Anything else opens the menu with New game ($11).
  - After a menu load: `startScript(9)` and `startScript(22)`, what `SC_16(2)` restarts (`SC_1`'s
    own debug boot path does the same), then stop. The full load's pending room does the rest.
- **The debug agent** (`)` with `$0278` = 0, "save") picks New game in boot mode, never a save.
- **Opt-in:** `limits.save_cart_id` and `limits.boot_menu` in `game.json` (`GAME_CART_ID`,
  `SAVE_BOOT_MENU`). MI1 cart 1 builds byte-identical with and without the change (same md5).
  MI2 Phatt MAIN: 299 B free.

Verified in VICE (headless, trap drive, copies of a real play-test save disk,
test files made with `mi2_save_tool.py`):
- (a) Phatt with only a v15 slot-5 save from play (library): the menu, then room 30 with verbs,
  inventory and hover; Guybrush walks.
- (b) Phatt: a Booty-stamped save and a v15 save whose room is 7 (an orphan row) answer "Saved with
  another cartridge."; an empty slot "Empty slot."; a Phatt-stamped save loads. Booty: a
  Phatt-stamped save and a v15 room-30 save are refused, and a Booty save in room 46 loads.
- (c) Trips: slot 9 on Phatt arrives at room 27, and on Booty at rooms 45 and 46; slot 0 on Scabb
  lands in Woodtick. Each slot is deleted.
- (d) An empty disk: the menu stays and every slot is empty. No drive at all: Phatt prints the drive
  message and retries; Scabb starts a new game.
- (e) Scabb: the menu with New game; a Phatt save is refused; New game plays the intro, and its
  title screen matches a no-drive boot. A Scabb-stamped save loads Woodtick.

**Known limit:** a player who powers on Phatt or Booty before the travel disk is in the drive gets the
menu, and the menu cannot reach slot 9; they power-cycle again.


## 8. Suggested order

1. Whole-game global map: done (5.6).
2. Object store, proven on one trip: done (5.1, 7.1). Rename table: done (5.2).
3. Header cart id, cold-boot load and the boot menu: built (section 9). Autosave rotation: not started.
4. `SC_97` prologue and `SC_1` patch: done for Phatt (7.1). The two strings in 5.5.
5. Fill in the island carts and measure space.
6. The Finale cart (section 10).

## 10. The Finale cart (started 2026-11-19)

**As built (2026-11-19):** the `finale` cart carries Part 3 (rooms 67..80), 32 of 64 banks. With no
seam yet, its `SC_1` handshake (`finale_boot`, `tools/games/mi2_handshakes.py`) starts `SC_9` and `SC_22`
and plays `SC_050` from a fresh state. VICE: the narration over room 68, the dock (70), the verbs,
and Guybrush walking along the dock. Largo and the two delivery men are invisible in the arrival:
costumes 16 and 44 are to be curated. Guybrush hidden until his first walk is by design. Every
room of the game except 108 now converts (`regenerate_rooms.sh`), so the census reflects Parts 3 and 4;
two new buckets wait on the strings (room 79's `copyString`, room 80's `getString`).

### 10.1 Room set

Taken from a descumm pass over every script and object handler, walking from `SC_050`
(the crate scene that ends Part 2). A room changes three ways in MI2: `loadRoom`,
`loadRoomWithEgo`, and `putActorInRoom(VAR_EGO, n)` followed by `actorFollowCamera(VAR_EGO)`.
Section 6's audit counted only the first two. The third adds no island hop, but see room 81 below.
The walk ignores the debug Alt-W (`SC_004` to `SC_165`), room 56's own exits (it is only `SC_139`'s
backdrop here) and room 93's Phatt exits (pseudo 165..167 only). The matches (object 232, carried
from Scabb) start `SC_069` in room 77.

| Part | Rooms | Width (SCUMM px) |
|---|---|---|
| 3, LeChuck's fortress | 67 (card), 68, 69, 70, 71, 72 (pseudo 130..132), 73, 74, 75, 76, 77, 78, 79, 80 | about 4,800 |
| 4, Dinky | 83, 84 (card), 85, 86, 87, 88..92, 93 (pseudo 160..164), 96..98 (jungle, pseudo 140..155), 110, 56 (view only) | about 5,700 |
| FL libraries (8 px) | 99..102, for the jungle | - |

That is about 10.5k px. Phatt carries about 10.3k in 48 of 64 banks, so one cart looks
plausible; costumes and objects decide it.

Not on the Finale, though `object_cart_plan` listed them: **81** (Kate's glass-bottom boat), reached
from Booty's wreck dive (room 63 `SC_058`, room 66) and from the sea map (`LS_204`), and leaving for
46, 63 or 82. **On the Booty cart since 2026-11-19** (57 of 64 banks; the plan moved it, which changes
only the monkey head's id map and keeps the save hash `$D4`). Not played in VICE yet. The sea rooms
63..66 were already there, and no other Booty room leads off the cart. Room 82 (map), 94 (icons), 95 (map-piece close-up, every cart), 103, 108 and 109 (boot, copy
protection) are not Finale rooms either. Room 87 is on Part One for the intro and here for the end.

### 10.2 What it needs

1. **The seam.** `SC_050` runs on Scabb (room 20, `LS_211`). It starts with `loadRoom(67)`, so it
   can run whole on the Finale: a prologue on Scabb saves and asks for the cart, and the Finale's
   `SC_1` handshake does a state-only load and starts `SC_050`. This is the 7.1 pattern.
   **Built 2026-11-22, verified end to end in VICE.** Scabb: `SC_050`'s first bytes jump to a block that
   sets Var[97] = 99 (bound for the Finale), saves slot 9, verifies with a probe, and asks for the
   Finale cartridge. Finale `SC_1`: state-only load of slot 9; bound for the Finale -> delete it,
   re-record the 12 shared class-24 bits (item 2), `SC_9`, `SC_22`, `SC_050`; else the load menu.
   Phatt/Booty booted with that save treat it as a trip that is not theirs (re-save, ask for another
   cart). `SC_141` (dock music, started by `SC_050`) spun the VM without sound: now a
   `sound_only_stubs` entry, which global scripts can use too. Source: `tools/games/mi2_handshakes.py`.
2. **Class-24 bits** of Finale-only objects wrap onto island objects' bits (5.1): clear them at the seam. **Built 2026-11-22:** the Finale
   handshake records each shared Finale object's own DOBJ starting value (all 12 start clear), which
   is the same as forgetting the island object's recorded change.
3. **String 46**, the bones code (5.5): rooms 72 and 80 read it. **Built 2026-11-20** as a saved
   choice number and a ROM table (5.5).
4. **Carried items.** `SC_082` (Part 4) empties the inventory, `SC_050` does not, so island items reach
   Part 3. Their ids must exist on the Finale.
   **Built 2026-11-23, verified in VICE:** `object_cart_plan.carried_into: ["finale"]` reserves every
   real item (pickupObject or setOwnerOf(obj, ego)) of the two-way carts on the Finale, except
   `not_carried`: the four map pieces (Wally takes them, room 8 `LS_205`) and the sign (515, useless;
   the Scabb seam drops it before the travel save). `SC_061` (a developers' cheat that gives the map
   pieces) is in `unreachable_scripts`, and room 95 is off the Finale's plan. Capacity: `max_objects`
   229 -> 236 (the obj_state RAM and the save already held 236) with `object_id_split` kept at 229, so
   no island object changed number; the run planner and the shared assignment take the wider space,
   skip ids 234/235 (objects that keep their own number) and make moving a two-way object cost 1000.
   Finale: 214 of 214 ids. The items' own verb code travels as orphan bundles, split by size
   (`limits.orphan_bundle_max`) into 8 KB halves; `build_crt.py` may place one in a free half of a
   non-gscript bank. Save hash `$8E` -> `$BC`: island saves re-stamped; Finale saves from before do
   not load.
5. **The close-up viewer `SC_024`: built 2026-11-19 as a source patch.** The original snapshots the game
   with `saveLoad(1,26)`, shows a picture room and restores with `saveLoad(2,26)`; the converter drops
   both, so a close-up never came back. The rewrite: mode 1 freezes the scripts and loads the room as
   before; mode 2 waits four ticks for the caller to end its cutscene, unfreezes, puts the ego back in
   `Var[102]` (the room `SC_007` notes on every exit) and follows him. No close-up room moves the ego, so
   he reappears where he stood. Difference from the original: the room's local scripts restart from its
   entry instead of resuming. `Var[71]` (`VAR_GAME_LOADED`), read only by the old `SC_024`, is pinned in
   the global map so its slot is not reassigned (that would have moved 50 globals and broken saves).
   Room 95 (the map-piece close-up) is on part1, Phatt and Booty as a cameo room, so its four objects
   need no compact ids (Phatt's are full); the save hash stays $D4. VICE on part1: Dread's map (room 82)
   and a map piece (room 95) open and return to the cabin with Guybrush in place. Room 80 (the bones
   directions) waited for the bones code (string 46, built 2026-11-20, 5.5). The string store also
   overlapped the `$190E` global region (both in `str29_buf`, `$190E`..`$196F`: room 72's arrays and
   `Var[320]`); since 2026-11-20 the store has its own 112 B in MAIN after VMSTATE's globals, and the
   save layout is unchanged. Room 80's verses themselves were dropped: its 16 `print(254)` lines sit
   at `Pos(Local[0], Local[1])` and fill from `getString(47/48)`. With game.json dialect `label_var_pos`
   (2026-11-20) the converter lowers them: `OP_PRINT_AT` col `$FE` pops the SCUMM x, y (row = nearest
   cell, so the 7 px line pitch gets 16 distinct rows), msg `$FE` draws the template just loaded into
   `STRING_LOAD_BUF`. With MI1's proportional font (game.json `ui_font`; MI2's verb panel stays in the fixed font)
   and the verse block moved from x 42 to x 8 (source patch on room 80 `EN`), VICE (finale, code 3)
   shows all 16 lines whole and correct. The text keeps black cells: `label_no_bg` on the dithered
   parchment swallowed the text.
6. **FL objects** (`loadFlObject`, the study's item 8). **Rapp's coffin (room 19, Scabb) done 2026-11-19;
   the jungle (96..98, from rooms 99..102) done 2026-11-21** (end of this item). All 59 FL objects are pure images (no name, no
   verbs). The build makes each one an ordinary object of the room that draws it:
   `tools/unpack/extract_fl_objects.py` finds every literal `loadFlObject` and the `drawObject(obj, setXY)`
   that places it (`fl_objects.json`); `convert_room.py` adds it to the host's `objects.json` there, last
   in click order; `gen_object_patches.py` bakes every image state there, with the host's background
   under its transparent pixels (the unpacker's `HD.xml` now carries the room's TRNS colour: re-run
   `make GAME=mi2-dos unpack` once); `gen_object_defs_wholegame.py` counts it as the host's. The
   scripts' `loadFlObject` stays a no-op. Room 19 gains 20 objects, 118 image records, 84 KB of
   object images on part1 (72 -> 156 KB, 305 KB free). VICE: Rapp rises, talks and sinks back.
   The scan calls the coffin's FL objects pickupable (the scripts free them with `setOwnerOf(obj, 0)`
   then 15), so they keep an id on every two-way cart; dropping that frees 19 ids on Phatt and 27
   on Booty but moves the save hash ($D4 -> $0E): left for a moment when saves may break.
   **The jungle, 2026-11-21.** Each of the 13 pseudo-rooms (96: 149, 150; 97: 141..143, 145, 147,
   148, 155; 98: 140, 144, 146, 151) stamps a fixed set of library objects in its branch of the host's
   entry script, often the same object at a different place per pseudo-room, and most have a z-plane.
   `extract_fl_objects.py` files those draws under `scenery` (host, pseudo-room, objects in draw
   order) instead of placements; `tools/graphics/fl_alias_views.py` (run by `regenerate_rooms.sh`) bakes per
   pseudo-room the host's BM with the objects on top, its z-plane with each object's ZP01 applied as
   ScummVM's `Gdi::decodeMask` does, and the host's own object images over that scenery
   (`gen_object_patches.py --alias`). `build_room.py` writes `.view.alias<N>.zx2` / `.mask.alias<N>.bin`;
   `build_crt.py` packs each as a bundle-less single room and points its room-table row at the host's
   bundle (`fix_alias_view_rows`), and `merge_objimg_alias_rows` gives it a full object-image row.
   No engine change. The library objects the call box's script animates (1096..1098, `LS_202`) stay ordinary
   objects of room 97. Cost: about 170 KB of the Finale's free space (234 KB -> 169 KB left);
   room 97's object rows (86 KB, every object in every pseudo-room) are the part to trim if needed.
   VICE (room loads by poke): all 13 show their own scenery; not walked yet (z-planes unverified).
   **Found on the way: Rapp's coffin could not be opened** (room 18). The crypt's coffins are pool
   objects; the clicked one arrives as its runtime id (16183) and `LS_201` compared it with a raw 183,
   so the map piece was out of reach. `object_literals` room 18 (182..186) and `objid_globals` room 19
   (Var[522], compares now see pool ids for such globals) fix it.
7. `SC_141` is music with a sound-result wait: stub it (6, item 3c).
8. **The ending:** `SC_160` (room 93's entry, Dinky only) leads to 110 and chains `SC_165`, which plays
   the ending in 86 and 87.
