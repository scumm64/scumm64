# Text-verb labels from the scripts

Status: SHIPPED (MI1, steps 1-5; Indy3 reuses the generic form). Retires
`verb_names[]`, the last hardcoded English text in the MI1 personality. Loom
has labels compiled out. Still open: the taunt verbs (Known limitations), and
labels are not saved.

## What changed

ScummVM keeps each verb's name in the verb itself. `VerbOps Name "..."`
copies the text, and the renderer and the sentence builder read it from
there. SCUMM64 used to ignore the text: `VERB_TABLE_TEXT` stored a message id
that nothing read, and the MI1 personality drew a C table of its own
(`verb_names[]`, "Open" .. "Talk to").

Now the labels come from the script:

| layer | piece |
|---|---|
| data | `game.json` `verb_slots.labels: [first, last]`: the SCUMM64 verb ids whose Name text the engine keeps. MI1 uses `[1, 12]`, the grid verbs (Talk to = 12). |
| generator | `gen_game_limits.py` emits `GAME_VERB_LABEL_FIRST/COUNT`. It requires the ids to have verb slots, and at most 16 labels so the store fits one page. |
| converter | `ls.py` lowers a literal-id `VerbOps Name` in that range to `OP_SETOBJNAME verb, $FE, msg` (`opcodes.VERB_LABEL_ID_HI`). Names outside the range, and every Loom op, are emitted as before. |
| VM | Unchanged. `OP_SETOBJNAME` already records whose message table the text lives in: a global script's own table, or the current room's. |
| MAIN | `game.c` `apply_pending_setobjname()`: if obj_hi is `$FE`, it calls `verb_label_set(verb, text)` instead of `name_override_set`. |
| core | `game/verb_labels.s`: `verb_labels[COUNT][16]` (HIRAM BSS, 192 B for MI1) and `verb_label_set`. The set truncates to 15 characters, shifts ASCII A–Z to PETSCII as `dlg_petscii.s` does, then calls the personality's `ui_verb_relabel`. |
| personality (MI1) | `ui_draw_verbs` draws `verb_labels[slot]`. `ui_sentence.s` takes the sentence verb from the label. `ui_verb_relabel` blanks the old width and redraws the grid when it is on screen. |

Effect in MI1:
- SC_022 names the grid at boot.
- Room 42's game-over gag (LS_205) renames six verbs: Float / Bloat /
  Decompose / Bob / Stare / Order hint book. SCUMM64 now shows them; before,
  it kept showing "Open..".

## The room-change fix that came with it

`OP_SETOBJNAME` parks its script on `WAIT_SETOBJNAME` until MAIN applies
the rename, so SC_022 now takes about 12 frames. Its caller, SC_001, keeps
running meanwhile and reaches `loadRoom`. `game_change_room.s` then cleared
the pending rename, and the first label ("Open") was lost.

This is not specific to labels. Any global-script `setObjectName` whose
frame overlaps another script's `loadRoom` was dropped the same way, whereas
ScummVM applies the rename immediately. `handle_room_change()` now applies a
pending rename before switching rooms. A room script's rename therefore
still resolves against its own room's messages.

## Verified (VICE)

- **Boot:** all 12 labels are present, with correct capitals. The grid is
  pixel-identical to the pre-change build, compared on a baseline cart.
- **Live relabel:** posted a verb-10 label from a room-38 message through
  the mailbox from the monitor:
  - the new 15-character text drew in the highlight color;
  - a following empty label erased it completely, and "Use", which it had
    overdrawn, redrew intact.
- Full script regen changed only room 42. The global blob changed only in
  SC_022 (1231 → 1207 B), in the cart1, cart2boot and cart3boot blobs alike.
- Loom compiles with labels off: no label code or data is linked.
- Budgets after the change:

  | region | free before | free after |
  |---|---|---|
  | MAIN | 406 B | 374 B |
  | HITAIL | 115 B | 54 B |
  | HIRAM | 1214 B | 1022 B |

  Writing the label code in C overflowed HITAIL by 133 B. Both new routines
  are hand asm for that reason.

## Known limitations (not fixed here)

- **Overlapping labels were pre-existing.** SC_022 places the grid at
  character columns 0/6/12, but "Walk to", "Pick up" and "Talk to" are 7
  characters wide. The last character overdraws the next column ("Walk
  tose"). SCUMM's proportional font fits; SCUMM64's 8-px cells do not. The fix
  is a layout question, not a labels one. (Since fixed for MI1 by the
  proportional UI font and a source patch moving column 3 to x=112:
  `plan_ui_prop_font.md`.)
- **Labels are not in the save vector** (nor is the rest of the verb
  table). A save made during room 42's gag reloads with SC_022's labels.
- **The sentence line repaints on its usual triggers only** (hover, verb
  click). A relabel of the current verb shows there on the next repaint.
- **Taunt verbs 18–29 still don't draw.** LS_208's alternate verbs are
  outside the label range, and the MI1 personality draws grid slots 0..11
  only. The relabel is cosmetic and left out on purpose: the game's
  catch-all verb-255 handler completes the scene whatever verb is used.
  Covering them needs more than one page of labels: 29 × 16 B.

## Step 2: the inventory window belongs to SC_009

MI1 builds its inventory window in SC_009, the script SC_001 stores in
`VAR_INVENTORY_SCRIPT` (Var[34]):
- clamp the scroll in Var[118];
- fill Var[134..139] with `findInventory(VAR_EGO, scroll+i)`;
- name verbs 101–106 `Text(getName(Var[134+i]))` and switch each on when its
  slot holds an object;
- switch the arrows (107/108) on or off.

SC_004 turns a click on code 107/108 into `Var[118] -= 1` or `+= 1`
followed by `chainScript(9)`. SCUMM64 used to replace SC_009 with an empty body
and do all of this in C. Now the script runs as written.

| layer | piece |
|---|---|
| reader | `re/scumm_disasm.py` keeps the v4/v5 `getName` escape inside a VerbOps Name (`_keep_getname`) as `{getNameVar(global:N)}`. It is still dropped in speech. |
| converter | Name = exactly that token becomes VerbOps sub-op `0x22` (`VERB_TEXT_NAMEVAR`, operand = mapped var). `getInventoryCount` / `findInventory` become `OP_GETINVCOUNT` / `OP_FINDINV` with `$FF` operand bytes, meaning "pop from the eval stack". A lone `Off` on a literal verb that has a slot now takes the real VerbOps path: the 1-byte `OP_VERB_OFF` never reached the verb table. `patches.json` no longer empties SC_009. |
| VM (Bank 17) | `OP_FINDINV` and `OP_GETINVCOUNT` pop `$FF` operands; `FINDINV` is SCUMM's 1-based index. Pickups set `VM_INV_DIRTY` bit 1 ("pickup"); every owner change sets bit 0. |
| VM (Bank 18) | `conv_vmops.c`: sub `0x22` stores the var in `VERB_TABLE_TEXT` and sets `VERB_FLAG_NAMEVAR` (FLAGS bit 3, the bit image verbs use as DRAWN). New / On / Off / Name-var set `VERB_DIRTY` ($FFBF). |
| MAIN | After an owner change, `game.c` rebuilds `inventory[]` and runs the script in `GAME_INVENTORY_SCRIPT_ADDR` (`game.json` `inventory_script_var`: 34) nested, with arg 1 after a pickup (ScummVM `runInventoryScript`). It also runs after a save load. A raised `VERB_DIRTY` calls the personality's `ui_verbs_changed`. |
| MI1 personality | `ui_draw_inventory` draws rows from verbs 101–106 (On + NAMEVAR: `obj_get_name(Var[TEXT])`) and the arrows from 107/108. Column 39 is repainted on every row. `ui_click.s` sends arrow clicks to the input script as codes 107/108 and commits a row only when its verb is On. `ui_verbs_changed` repaints the rows, and repaints the whole strip when a grid verb was switched on or off (room 42's gag). |

Effect:
- A pickup scrolls the window to the new item, as in MI1; the C code reset
  it to the top on every change.
- The arrows follow SC_009.
- SC_014 hides them during a conversation, and SC_017 reruns SC_009
  afterwards.

### Converter fixes this exposed

- **Global `chainScript` with fewer args than the target's prologue now
  zero-fills the rest**, as `startScript` already did (ScummVM's `runScript`
  zeroes the locals). SC_004's `chainScript(9, [])` handed SC_009 the click's
  area (1) as `Local[0]`, which is its "scroll to the new item" flag, so
  every scroll jumped back to the end. The fix also touches:
  - globals SC_001, SC_014, SC_033 and SC_113 (one zero each);
  - room 15's `chainScript(44, [])`, room 25's `chainScript(102, [])` and
    room 51's `chainScript(20, [x])`.

  All of these used to read a stale arg.
- **`literal_compare_no_remap` gains SC_004 `Local[1]`** (the input code).
  `Local[1] == 108` had been object-remapped to 79, so the down arrow did
  nothing. Debug keys 316/317 were mangled the same way.

### Verified (VICE)

The test gave the ego nine items by poking owner bytes, then set
`VM_INV_DIRTY` to owner + pickup:
- SC_009 ran with arg 1: `Var[118]` = 3, the window showed items 4–9, up
  arrow lit, no down arrow.
- Two real clicks on the up arrow: `Var[118]` went 3 → 2 → 1 and the window
  refilled, with the down arrow lit.
- A down click took `Var[118]` to 2.
- "Look at" + a click on row 2 built "Look at sword": SC_004 resolved the
  row through `Var[136]`.

Budgets after step 2:

| region | free |
|---|---|
| MAIN | 337 B |
| HITAIL | 55 B |
| Bank 17 | 505 B |
| Bank 18 ROML | 190 B |

**Replays.**
- The part-1 chain (`tools/emulator/replay_part1.sh`) passes: 721 events, end state
  matches. The replayer scrolls the window when a recorded click needs an
  item outside it. It now writes SC_009's `Var[118]` and the
  `Var[134..139]` window itself and raises `VM_INV_DIRTY`, because under
  `--step-gate` the engine is parked and cannot rerun the script before the
  click.
- The cart-2 chain matches a baseline build event for event up to 365, with
  eight inventory scrolls. Both builds then fail identically at event 366, a
  lost exit click in room 12. That failure is pre-existing on `main` and not
  caused by this work.

**`game.c` restores Global[20] after the inventory script.** The first
cart-2 run diverged at event 146 because of the following chain:
1. SC_163 (the "memos" counter) is mangled by a pre-existing converter drop:
   `Var[352]` and `Var[353]` are above 255 with no `global_remap` slot.
2. SC_164's `startScript(163, [Var[353]])` therefore passes nothing, so
   SC_163 reads a stale Global[20] as `Local[0]`.
3. The engine's own inventory-script arg in Global[20] changed that stale
   value, and the player was handed the memo.

ScummVM's `runInventoryScript` leaves no global behind, so the engine now
puts Global[20] back after the call.

**Open: the memo bookkeeping (SC_163/SC_164) needs `Var[352]` and
`Var[353]` remapped below 256.** See `docs/plans/plan_high_global_overflow_page.md`.

### Known limitations of step 2

- **One column.** The window is a single column of six rows at column 27
  (SCUMM64 geometry; since the proportional font, cells 25-39). MI1's 2×3 layout and SC_022's verb positions for
  101–108 are ignored, and names are clipped to 12 cells.
- **Item order.** `inventory[]` is rebuilt in object-id order. ScummVM keeps
  pickup order, so `findInventory`'s order differs from the original.
- **Script ids.** Only global inventory scripts run (`VAR_INVENTORY_SCRIPT`
  < 200).

## Step 3: clicks find the verb in the verb table

`verb_at(col, row)` in `game/verb_labels.s` (engine core, MAIN) returns the
labelled verb whose drawn text covers a cell, as ScummVM's `findVerbAtPos`
checks each verb's `curRect`. A verb counts when:
- it is On and is not an image verb;
- its row (`Y >> 3`) matches;
- the cell falls inside its label: columns `X >> 3` up to
  `X >> 3 + strlen(label) - 1`.

SCUMM64's 8-px cells let a 7-character label run one cell into the next column
("Walk to" over "Use"). Where two labels cover a cell, the one that starts
later wins: that is the verb actually drawn in the cell, and what the old
thresholds chose.

`gen_game_limits.py` emits `GAME_VERB_LABEL_SLOT0` and requires the
labelled verbs to sit in one `verb_slots` range, so their slots are
contiguous.

MI1's `ui_click.s` calls `verb_at` first and falls through to the inventory
area when it returns 0. `verb_grid[]` is gone.

**Behaviour change.** A click on blank grid space after a short label (for
example, the cells after "Give") now selects nothing, as in the original.
The fixed thresholds used to pick that column's verb.

**Verified (VICE).**
- Each of the 12 verbs, clicked at its label's first cell, selects itself.
- Column 12, row 19 (where "Walk to" runs into "Use") selects Use.
- Column 10, row 22 (after "Give") selects nothing.
- "Turn off" covers columns 12–19, and column 20 hits nothing.
- "Use" plus a click on inventory row 0 runs "Use map".

**Budget.** MAIN 263 B free, HITAIL 67 B.

## Step 4: highlight under the cursor, colours from the scripts

ScummVM v4/v5 does two things every frame while the cursor is shown
(`handleMouseOver` → `verbMouseOver(findVerbAtPos)`):
- draws the verb under the mouse in that verb's own `hicolor`;
- puts the previously hovered verb back.

The engine never marks the selected verb; the sentence line shows it. MI1's
scripts add their own highlight: on a change of hovered object, SC_023
resets the previous default verb (`Var[182]`) to `Color(2)` and lights the
object's default verb (`Var[181]`, from `startObject(obj, 90)`) with
`Color(14)`.

SCUMM64 painted the selected verb in one global hi colour instead. That colour
was 9, because SC_022 sets the arrows' hi colour last, so it showed as brown.
Script colour changes never repainted, and no verb colour was mapped from
EGA, so MI1's green verbs drew as C64 red.

| layer | piece |
|---|---|
| converter | Literal VerbOps `Color/HiColor/DimColor` are mapped EGA→C64 (`opcodes.EGA_TO_C64`) for text-verb games; image-verb games still map at draw. |
| generator | `VERB_TABLE_HICOLOR`, a fifth per-slot array, for text-verb games (MI1: 5 × 43 = 215 B, exactly the table's space). |
| Bank 18 | HiColor stores per verb, plus the old global. New clears it. A Color sub-op that changes the colour raises `VERB_DIRTY_COLOUR`; New/On/Off/name-var raise `VERB_DIRTY_SHOWN`. |
| MI1 personality | `ui_hover_poll` (`ui_click.s`, every frame from `game.c`): the cell under the cursor goes through `cell_verb`, the routine shared with the click handler (grid via `verb_at`, inventory rows, arrows), and is cached while the cursor rests. On a change, only the grid or inventory that holds the old or new verb repaints. `verb_color(slot, verb)` (asm) returns the hi colour for `verb_hover`, else the slot's colour, else the dim colour. `ui_draw_inventory` and `ui_verbs_changed` are now asm (MAIN space). The inventory draws in the table colours instead of a fixed cyan. |

**`Var[357]` (`patches.json` `global_constants`).** SC_007, SC_017, SC_018
and SC_023 follow the `Color(2)` reset with `if (Var[357] == 1) Color(4)`.
`Var[357]` is above 255 with no free low slot, so the converter dropped the
comparison and always ran `Color(4)`. Every default verb turned red once
the cursor had passed an object.

A new converter rule lets an unmapped high global be declared a constant:
reads compile to the value, and writes stay dropped. 357 is 0 except while
SC_171's alternate colour scheme is active, and that scheme's write is lost
anyway. Every game's `patches.json` declares the section (empty for Loom
and Indy3).

**Verified (VICE).**
- Grid verbs are green (`$51`) with hi colour 7 (yellow).
- Resting the cursor on "Look at" sets `verb_hover` = 9 and draws it yellow.
- Moving onto the poster makes SC_023 light "Look at" (colour 7), and moving
  off puts it back to 5.
- Inventory rows draw purple, and the hovered row pink (EGA 13 → C64 10).
- Bytecode validator: 8348 passed. Reader parity: 0 desyncs. Loom compiles.

**Budget.** MAIN 206 B free, HITAIL 75 B, Bank 18 73 B.

## Step 5: the sentence line is verb 100

In MI1 the sentence line is verb 100. SC_022 places it at (160,144),
centred, colour 3. SC_012 sets its Name every time the sentence changes,
which happens from SC_023's hover, SC_004's clicks, SC_002 and a dozen
other callers. The Name is

    getVerb(Var[107]) " " getName(Var[108]) " " getVerb(Var[110]) " " getName(Var[109])

that is, verb, first object, preposition verb (129–132, named
"in/with/on/to" by SC_022) and second object. SC_023 itself writes the
hovered object into `Var[108]`, or into `Var[109]` while a preposition is
pending.

SCUMM64 used to build the line in C:
- the C `current_verb`;
- the hover from `Var[180]`;
- a hardcoded `" with"`/`" to"` chosen by the verb (Use/Give).

| layer | piece |
|---|---|
| reader | `getVerb` (escape 5) is kept inside a VerbOps Name as `{getVerbVar(type:id)}`, as `getName` already was. |
| manifest/generator | `verb_slots.labels` is now a list of ranges, `[[1,12],[100,100],[129,132]]`, numbered in order (17 labels). The first range is the clickable grid (`GAME_VERB_LABEL_GRID`, `verb_at`). The generator emits `GAME_VERB_LABEL(id)` for C and ca65, plus the `GAME_VERB_LABEL_RANGES` table. |
| converter | A labelled verb's Name becomes a template: literal text plus `VERB_LABEL_GETVERB` (`$02`) / `VERB_LABEL_GETNAME` (`$03`) followed by the global index, at most 15 bytes. It is emitted **inline** as VerbOps sub-op `0x24` (`VERB_TEXT_INLINE`: label index, length, bytes), with A–Z shifted to PETSCII at build time. `util.verb_ops_size` sizes it for every bytecode walker. Unlabelled verbs drop the tokens as before. |
| VM (Bank 17) | `OP_VERB_OPS` sub `0x24` copies the bytes into the label store within the opcode, so it is instant as in ScummVM. It raises `VERB_DIRTY_GRIDLABEL` (grid range) or `VERB_DIRTY_LABEL` (others). |
| store | `verb_labels` is a fixed address at the top of HIRAM, so Bank 17 can write it: `VERB_LABELS_ADDR` = `$FE00` − 16 × labels (MI1 `$FCF0`). The cc65 BSS is capped below it (`game_limits.mk` `GAME_HIRAM_SIZE` → `c64_4000.cfg` `__HIRAM_CAP__`). `game.c` zeroes it at boot. |
| core | `verb_labels.s` (HICODE): `verb_at`, `verb_label_ptr(verb)` for `getVerb`, `label_addr` (16-bit, 17 × 16 B). |
| VM, general fix | `OP_SETOBJNAME` now waits while another rename is still pending, instead of overwriting the single mailbox (same retry as `DIALOGUE_ADD`). Two same-frame `setObjectName`s used to lose one. |
| MI1 personality | `ui_update_sentence` (asm) expands verb 100's template against the vars: `getVerb` → `verb_label_ptr`, `getName` → `obj_get_name`, 0 or `$FFFF` → "". It centres the text on the verb's X when `Center` is set and draws the whole 40-column row in one call, in verb 100's colour. `ui_verbs_changed` sends `VERB_DIRTY_GRIDLABEL` to a full strip repaint and `VERB_DIRTY_LABEL` to the sentence line. `ui_sent_sep/with/to`, `ui_verb_relabel` and the C sentence logic are gone. |

**First delivery, and why it was replaced.** Steps 1–4 delivered labels
through `setObjectName` (`$FE`:verb), which parks the script for one frame.

SC_012 is started from SC_018 and SC_019, MI1's cutscene start and end
scripts, which run nested from the cutscene opcodes. Once SC_012 parked
inside that chain, the exit script that began the cutscene did not reach
its end before `loadRoom` killed it. The room-35 arrival from the archway
then stayed in a cutscene with the cursor off; the part-1 chain hung at
event 108, and the same hang showed in play.

The inline sub-op removes the park, the mailbox and the message fetch, and
labels apply in the frame the script sets them.

**Verified (VICE).**
- All 17 labels arrive at boot, including "Open".
- The default line reads "Walk to", centred in cyan.
- "Use", then the chicken, then hovering the poster, gives
  **"Use chicken on poster"**: `Var[110]` = 131, MI1's own preposition for
  the chicken, where the C code would have said "with".
- Bytecode validator: 8348 passed. Reader parity: 0 desyncs. Loom compiles.

- `part_1_prep_work` standalone passes (147 events) through the room-35
  arrival that hung.

**Budget.** MAIN 242 B free, HITAIL 66 B, Bank 17 283 B (the inline copy
compiled large under `-Oi`), Bank 18 73 B. HIRAM is capped at `$FCEF` for
MI1.

## Next: toward a script-owned interface (shared with Indy3 M6)

**Indy3 runs on `src/game/pers/indy3/`, the generic text-verb
form of this personality (every labelled On verb at its SetXY, inventory
rows at theirs, the sentence template, SC_004's click protocol) — see
`docs/plans/plan_indy3_ega_v3.md` M6 status. Two converter facts moved into data on the
way: the player-verb map (`patches.json` `verb_remap`, formerly
`SCUMM_TO_MI64_VERB`) and `VerbOps Dim` (`VERB_DIM` $11, `VERB_FLAG_DIM`).
The fold into engine core, leaving MI1's personality its inventory
geometry, is the next step.**

`plan_indy3_ega_v3.md` §2 principle 2 and M6 call for a **generic text-verb
renderer**: draw whatever verbs the script defines, places, names and
switches. MI1's interface is built the same way in its own scripts, so each
generic piece built for Indy3 can retire a piece of the MI1 personality.

| step | generic engine piece (Indy3 M6) | MI1 C it retires |
|---|---|---|
| 1 | **Labels.** This doc. | `verb_names[]` (done) |
| 2 | **Dynamic labels + the inventory script.** Done; see "Step 2" above. | `inv_scroll`, `ui_sync_inv_globals` (the C-side Var[134..139] mirror), and the C arrow scrolling (done). |
| 3 | **Hit-test from the verb table.** Done; see "Step 3" above. | `verb_grid[12]` and the column thresholds in `pers/mi1/ui_click.s` (done). |
| 4 | **Highlight under the cursor.** Done; see "Step 4" above. | The C highlight of `current_verb` (done). |
| 5 | **Sentence line = verb 100.** Done; see "Step 5" above. | `ui_sentence.s`'s builder and the `" with"` / `" to"` connectives (done). |

Once steps 2–5 land, the MI1 personality reduces to geometry and
input-protocol facts. Indy3 then needs no personality code for its verbs.

Status after step 5: the MI1 personality's verb, inventory and sentence
drawing all come from the verb table and the scripts. What remains of it is
geometry (the inventory column, the 40-cell row) and the input protocol
(click codes 101–108).

Two design points (written before step 2; label capacity is now a list of
ranges, 32 labels max):
- **Synchronous labels.** Each label costs a frame
  (`WAIT_SETOBJNAME`). That is fine for SC_022's 12 at boot, and the
  room-change fix covers the race. But Indy3 rewrites its verbs far more
  often (`VAR_VERB_SCRIPT` alone changes 91 times; dialogue choices are
  verbs 120–125). A `VerbOps Name` that resolves within the opcode would
  avoid a parked script per label. It needs a MAINCALL that fetches a
  message without nesting a ROM call, or the label store's source captured
  as (bank, table, msg) for MAIN to resolve.
- **Label capacity.** One 16 B buffer per verb does not scale to Indy3's
  15 verbs + 6 inventory + 2 arrows + 6 choices, or to MI1's taunt set. A
  packed pool, or dynamic labels that store an object id instead of text,
  would. Dialogue choices may instead go to the `OP_DIALOGUE_*` menu (Indy3
  decision Q3 in `docs/plans/plan_indy3_ega_v3.md`: reuse MI1's menu).

**Fix (after step 5): the hover flicker.** `VERB_DIRTY` lived at `$FFBF`,
under the KERNAL. The VM raised it with `|=`, and a read there returns the
KERNAL ROM byte (`$FD`, part of the SETNAM vector), so every verb change
set every bit, `VERB_DIRTY_GRIDLABEL` included. Each hover change
(SC_012 rewriting verb 100) repainted the whole strip. The flags are now
one byte each at `$FFBF-$FFC2`, which the VM only ever stores to
(`VERB_DIRTY_RAISE`) and MAIN ORs together. On/Off also raise
`VERB_DIRTY_SHOWN` only when the On bit actually flips. Measured over 16
hover changes in room 38: strip repaints went from 16 to 0, and the
sentence row (redrawn whole in one call) is the only thing drawn.
