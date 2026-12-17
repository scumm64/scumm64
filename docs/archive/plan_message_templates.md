# Plan — runtime message templates (getName / getInt / getString in text)

Status: shipped.  T1-T3 done (verified in play: the menu line and the echo
read "pearly-white bra"); T5 (getString) built and scripted-verified on the
sea map.  Not separately verified when this was written: T4 (the library
requests) and the getString sites on the Phatt/Booty carts, and the "clean,
white shirt" rename.

The motivating case (MI2 part 1): the voodoo lady's
fourth ingredient option reads `I have this {getNameVar(global:300)}.`,
both in the menu and in Guybrush's echo of it.

## 1. The gap

SCUMM v5 message text carries escapes that the engine fills in when it
draws the text (ScummVM `convertMessageToString`):

| code      | meaning                         | SCUMM64 IR token              |
|-----------|---------------------------------|----------------------------|
| `FF 04 v` | Var[v] as a decimal number      | `$01 g`, remapped (§3)     |
| `FF 05 v` | label of the verb in Var[v]     | `{getVerbVar(global:v)}`   |
| `FF 06 v` | name of the object in Var[v]    | `{getNameVar(global:v)}`   |
| `FF 07 n` | string resource n               | `{getString(n)}`           |

SCUMM64 expands getVerb/getName only inside VERB LABELS (verb_labels.s
template escapes `$02`/`$03` + global index, expanded by the personality's
ui_sentence.s at draw time).  Everywhere else the converter writes the IR
token into the message as literal text (or, for verb labels on a
non-label verb, drops it), and one narrow case — a print whose WHOLE text is
one `getString` — goes through `OP_PRINT_DYN_VAR`.

Census of the converted corpus:

| game | sites | where |
|------|-------|-------|
| MI2  | 5 getName | room 21 voodoo lady (dialogue choice + its echo); room 30 library, 4 book requests (dialogue choices) |
| MI2  | 15 getString | casino 33 (3), tree base 60 (3), cards 32 (2), library —, alley 34 (3, with the winning NUMBER), map 82 (1, "Forbidden {…}"), … |
| Loom | 2 getStringVar | |
| MI1  | 0 | |

The voodoo text cannot be resolved at build time: the script sets
`Var[300] = 128`, and object 128 is "pearly-white bra" until room 13
renames it "clean, white shirt" (setObjectName).

## 2. Design

Reuse the dynamic-text machinery MI1's insult fight already has:

* `STRING_LOAD_BUF` ($16AA, 96 B) — runtime text;
* `OP_PRINT_DYN_VAR` — actor/narrator speech from it;
* `OP_DIALOGUE_ADD_DYN` — a dialogue choice from it, copied into
  `DLG_DYN_TEXT[i]` with the `MSG_ID_DYNAMIC` sentinel, which the option
  renderer AND the ego echo (`fetch_dialogue_message`) already honour.

New: **template escapes inside `OP_LOADSTR_LIT`'s inline text**, expanded by
its Bank 17 handler while it copies into `STRING_LOAD_BUF`:

| byte | operand | expands to |
|------|---------|------------|
| `$03` | SCUMM64 global index | name of the object in that var (obj_get_name) |
| `$04` | SCUMM64 global index | that var as a signed decimal |
| `$02` | SCUMM64 global index | label of the verb in that var (verb_label_ptr) — only if a site needs it |

`$02`/`$03` are the verb-label template values, so one escape alphabet
serves both.  Message text uses `$FE` (newline) / `$FF` (wait) and printable
bytes only, so the low codes are free (assert it in the converter).

The object name comes from MAIN: **MAINCALL vector 7, Y = 5** (svc_mc7 in
game/obj_class.s is already multiplexed by Y; 0-4 are taken) calls
`obj_get_name(id)` and leaves the name in `OBJ_NAME_BUFFER` ($03C0), the
same buffer the sentence line uses.  ~20 B of MAIN (421 B free on MI2).
Everything else is Bank 17 (842 B free on MI2; the handler change is
estimated at 120-180 B).

### Converter (tools/convert/scumm2mi64/ls.py)

* Message text with `{getNameVar(global:v)}` / `{getVerbVar…}` / a number
  escape becomes a TEMPLATE: literal pieces + escape byte + `_var_global_id(v)`
  (must map to 1..255, as for verb labels; fail loudly otherwise).
* Dialogue choice (legacy `use_legacy_dialogue` path, otherwise
  `OP_VERB_SETNAME verb msg`): when the text is a template, emit
  `OP_LOADSTR_LIT <template>` + push choice id + `OP_DIALOGUE_ADD_DYN`
  instead.  The choice id is the same either way:
  VERB_SETNAME's inline `119 + choice` and ADD_DYN's popped id both land in
  VM_DIALOGUE_CHOICE_ID ($CF8E) — push `119 + choice`.
* print / printEgo with a template: `OP_LOADSTR_LIT <template>` + actor push
  + `OP_PRINT_DYN_VAR`, keeping the text-slot / colour handling the
  whole-line getString branch already does.  Wait markers inside a template
  print: split like the literal path does, one LOADSTR per segment.
  NOT BUILT in T1: no converted print has a getName/getVerb placeholder
  (all five MI2 sites are dialogue choices).  `_parse_text` warns
  ("runtime placeholder printed as literal text") if one ever appears.
* `OPCODE_SIZES` is unchanged (LOADSTR_LIT stays op + slot + len + bytes);
  the escape bytes are payload.  Re-check `adjust_message_ids()` does not
  scan inside LOADSTR payloads (it must already skip them).

### Engine

* vm_fetch.s `_vm_op_loadstr_lit`: on `$03`/`$04`/`$02`, read the next
  byte as a global index, fetch Var[], expand, continue; clamp the output at
  the buffer's 95 bytes as the literal copy does.
* game/obj_class.s `svc_mc7`: `cpy #5` → `obj_get_name` on the staged id
  (STARTOBJ_OBJ_LO/HI staging is free outside a startObject call; or a
  dedicated 2-byte stage), result in OBJ_NAME_BUFFER.
* Name semantics: ScummVM expands a verb's name at draw time, a print at
  print time.  Expanding a dialogue choice when it is ADDED differs only if
  the object is renamed while the menu is up — no known site does.

## 3. getString (phase 2) — BUILT

Census (descumm over the whole MI2 corpus): getString reads slots 34, 39,
41-43, 45, 47, 48; every cart site writes its slot in the SAME room (map
82's LS_209 picks one of 25 shape names into 41; casino 34/35; alley 34 and
39 = copy of 34; tree 47 = copy of 48; cards 41/42), so the strings are
room-local working sets of at most ~90 bytes.

* **String store** (`GAME_STRING_STORE`, from patches.json
  `string_slots.store`; only for a game with `byte_array_slot` null): 112 B
  in MAIN after VMSTATE's globals (`GAME_STR_STORE_ADDR`, vm_main_state.s
  `vm_str_store`; it once reused str29_buf at $1900, which MI2's global map
  also gives saved globals) as `[used][slot,len,text]...`, oldest
  dropped first when full.  `OP_LOADSTR_LIT` with a non-zero slot also keeps
  it (the converter writes 0 for slots outside the list); `$05 slot` in a
  template appends it; `copyString(dst, src)` is `OP_STR_COPY` ($BC dst
  src).  vm_fetch.s; cleared in _vm_init_impl.  NOT in the save vector:
  a string loaded before a save is gone after the
  load -- ScummVM saves strings.  Harmless for the cart sites (each room
  writes its slot before reading it).
* **Templates as room messages**: `OP_LOADSTR_MSG` ($BD msg, OP_MSGHI for
  >= 256) -- Bank 17 has MAIN fetch room message `msg` into MSG_BUFFER
  (MAINCALL 7, Y = 6, obj_class.s svc_roommsg -> get_room_message) and runs
  the LOADSTR body over it up to its NUL.  A template print costs 2 bytes;
  inline (OP_LOADSTR_LIT) it overflowed room 60's 16 KB script bank (the
  bones song prints its two lines 48 times).  The template message is stored
  raw (`add_raw_message`: no build-time wrap; the dynamic print wraps at run
  time).  Global scripts (no room message table) keep the inline form, as
  does a template whose escape operand is $5E (build_room turns '^' into a
  wait marker).
* **Prints** (narrator with text position, actor, printEgo) with a template:
  `LOADSTR_MSG` + the TEXT_SLOT record + speaker + `OP_PRINT_DYN_VAR`, one
  per wait segment.  The LOADSTR goes before OP_TEXT_SLOT (which stages in
  the name buffer a getName escape also uses).  Dialogue choices too.
  loadString's own text can be a template (SC_128: "RECIPE FOR " +
  getString(43) + ":").
* getInt (`$01 var`): bmptext expands it at draw time on every path,
  dynamic text included.  The reader used to write the SCUMM var's
  low byte as the operand, never remapped: all 66 MI2 sites read the wrong
  variable (the alley's winning number Var[268] = SCUMM64 Var[15] printed
  Var[12]).  Now the reader emits `{getIntVar(global|local:n)}` and
  `util.resolve_getint` maps it like any global, last in `_parse_text` (the
  operand is any byte; `util.wait_markers` keeps '^' = Var[94] out of the
  page-break rewrite, and a control-byte operand is refused).  A Local
  cannot be read at draw time, so with `global_space.int_scratch` (MI2:
  248, 249) the converter stores it into the k-th scratch global just
  before the print (`util.flush_int_stores`, run by `add_message` /
  `add_raw_message` / `_emit_template`) and the text names that slot: the
  casino's spin result, room 48's prices, room 82's "NN N MM W".  No engine
  code.  Without int_scratch (MI1) a Local names `print_capture`, the
  PRINT handlers' snapshot of the last stored value.  MI1: SC_058's "you've won only N fights" now reads
  Var[281] (SCUMM64 234), not Var[25].
* Left: room 108's SC_128/SC_130 (slots 33/46 and a var-source copyString;
  room 108 is on no cart) still warn; the cards' setStringChar slot 42 is
  not modelled (byte arrays on non-29 slots are still dropped).

Verified (MI2 part1 debug cart, scripted): the sea map (Var[492] = 4,
sailing), a click on empty sea -> "We can't go there, mon. / That's the
Forbidden Circle." on screen, store holding slot 41 = "Square" /
"Pentagon"... (Var[549] advances the shape); the voodoo choice still reads
"I have this pearly-white bra." through OP_LOADSTR_MSG.  Regression: MI2
take-2 replay from boot reached 272/298 (further than ever: through the
laundry and the voodoo handover); MI1 rooms + cart-1 globals convert
byte-identical, MI1 swordmaster replay PASS 38/38.  Cost: MI2 debug part1
MAIN 302 free, Bank 17 356 free; MI1 debug MAIN 809, Bank 17 486.

## 4. Milestones

1. **T1** converter — DONE.  `ls.py _message_template` (getName /
   getVerb -> `$03`/`$02` + SCUMM64 global), the legacy dialogue-choice path
   emits `LOADSTR_LIT <template>` + push `119+choice` + `DIALOGUE_ADD_DYN`;
   both loadString emitters (ls.py, oc.py) refuse literal `$02-$04` bytes;
   disasm_mi64 shows the escapes as `{getName(Var[n])}`.  MI2: room 21
   (voodoo, Var[300] -> SCUMM64 47) and room 30 (four library requests, Var
   160-163).  MI1: all 81 rooms and the three global blobs byte-identical.
2. **T2** engine — DONE.  vm_fetch.s `_vm_op_loadstr_lit`
   expands `$03 g` (name of the object in Var[g]) while it copies; `$02` /
   `$04` are reserved (operand eaten, nothing appended).  The name comes
   from obj_class.s `svc_objname` (MAINCALL 7, Y = 5, tested first in
   svc_mc7: on label-font games every Y > 1 falls to svc_box), which
   normalises obj_get_name's result into OBJ_NAME_BUFFER.  The name buffer
   holds the font's PETSCII-shifted text, so the expander turns it back to
   ASCII ($41-$5A lower case, $C1-$DA capitals) and drops `_` (SCUMM's `@`
   name padding, never drawn): without that the choice read "I have this
   PEARLY-WHITE BRA   .".  Cost: MAIN -65 B, Bank 17 -83 B (MI2 debug part1:
   356 / ~750 free; MI1 debug: 863 / 577 free).
   Verified: MI2 part1 debug cart, scripted (take-2 anchor moved into the hut
   with the four ingredients, Var[517] = 1): the menu's 4th line is a
   DLG_DYN_TEXT choice "I have this pearly-white bra." and choosing it
   advances Var[517].  Regression: MI2 take-2 replay reaches the same
   event (173/298) as before; MI1 swordmaster.jsonl PASS 38/38 (insult
   menus = LOADSTR + DIALOGUE_ADD_DYN).
   NOT verified: the ego echo of the line (the scripted setup leaves the ego
   off-screen), and the "clean, white shirt" rename (obj_get_name honours
   the override table, untested here).
3. **T3** verify — DONE in play on the MI2 part1 debug cart (take 3,
   scenarios/mi2/part_1_take3.jsonl event 208: the choice is MSG_ID_DYNAMIC):
   the menu line and Guybrush's echo both read "I have this pearly-white
   bra.".  Still untested: the "clean, white shirt" rename.  Original T3 text: MI2 part1, the voodoo lady with the ingredients — menu
   and echo show the current name (bra / shirt both, via a save before and
   after the rename).  MI1 regen byte-identical; MI1 part-1 replay.
4. **T4** library (Phatt cart): the four book requests.
5. **T5** phase 2 getString (§3) — BUILT (map scripted-verified;
   casino, alley, tree, cards on the Phatt/Booty carts not yet run).

## 5. Open questions

* Does any template exceed STRING_LOAD_BUF's 95 bytes once expanded?
  (Names are short; assert at build time on the literal part.)
