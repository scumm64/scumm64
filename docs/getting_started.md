# Getting started: from your original disks to a cartridge

This guide builds SCUMM64 EasyFlash cartridges from your own copy of a
supported game. SCUMM64 ships no game data: everything game-specific is
extracted from your files and converted at build time.

Which games are supported, and how far each one plays: the
[Status table](../README.md#status). Section 6 has each game's files,
releases, cartridges and recipes.

Every game goes through the same three stages:

1. **Unpack**: `make GAME=<id> unpack` extracts your original files into
   `data/<id>/unpacked/`.
2. **Convert**: `make GAME=<id> derived` turns them into the rooms, scripts,
   object images and sounds the cartridge builder reads (section 4).
3. **Build**: `make GAME=<id> CART=<cart>`, once per cartridge.

Sections 1 to 5 are common to every game; section 6 has what differs per
game (files, releases, cartridges, recipes).

## 1. Prerequisites

Run `make check-prereqs` (from `src/`, add `GAME=<id>`) at any time: it lists
what is missing and how to install it. It checks:

| Tool | For | Install |
|---|---|---|
| cc65 (`cl65`, `ca65`, `ld65`) | the engine | `apt install cc65` |
| `descumm` (ScummVM tools) | script disassembly cross-checks | `apt install scummvm-tools` |
| ImageMagick (`convert`) | image conversion | `apt install imagemagick` |
| Python 3 with Pillow, numpy and py65 | every converter (py65: the sound effects) | `pip install pillow numpy py65` |
| retropixels (Node.js) | room, object and actor image conversion | `cd tools && npm install` |
| `tools/third_party/png2prg` | C64 bitmap encoding | `bash tools/third_party/png2prg_build/build.sh` (needs docker; png2prg 1.12 with a determinism patch) |
| `tools/third_party/zx02` | compression | committed (x86-64 Linux build of [dmsc/zx02](https://github.com/dmsc/zx02)); elsewhere `bash tools/third_party/zx02_build/build.sh` (needs a C compiler) |

It also checks that `data/<id>/unpacked/` exists, and tells you what to
unpack if it does not.

### macOS

Tested on Apple Silicon with Homebrew:

```bash
brew install make cc65 scummvm-tools imagemagick node vice
python3 -m venv .venv && .venv/bin/pip install pillow numpy   # Homebrew's Python refuses a global pip install
export PATH="$PWD/.venv/bin:$PATH"                            # in every shell you build from
(cd tools && npm install)
bash tools/third_party/png2prg_build/build.sh                 # needs Docker (Docker Desktop or colima)
bash tools/third_party/zx02_build/build.sh                    # the committed zx02 is a Linux binary
```

Then use `gmake` wherever this guide says `make`: macOS ships GNU Make 3.81,
and the Makefile needs 4.3 or later.

To play the result you need a C64 emulator with EasyFlash support (VICE 3.x,
`x64sc`) or a real C64 with an EasyFlash cartridge, plus a disk drive (or a
disk image) for saves and cartridge changes.

## 2. Your original files

Put the files of your copy in one directory, any name. Section 6 lists, per
game, which files the unpacker reads and the releases it knows.

The unpacker identifies a release by its file checksums (`game.json`
`extract.inputs`). A release it does not know is refused, with the checksum
it saw. You can still try it with `--input-id NAME`: every patch that does
not fit it is then reported, one by one (section 7).

To avoid typing `--src` every time, create `data/<id>/local.json` (it is
git-ignored):

```json
{"source_local": "/path/to/your/files"}
```

The unpacker uses it whenever `--src` is not given.

## 3. Unpack

All `make` commands run from `src/`. `GAME` defaults to `mi1-ega`.

```bash
cd src
make GAME=<id> check-prereqs
make GAME=<id> unpack UNPACK_ARGS="--src /path/to/your/files"
```

`check-prereqs` lists `data/<id>/unpacked/` as missing until you have
unpacked; everything else it lists must be there.

`make unpack` picks the game's unpacker (`game.json` `extract.tool`), writes
`data/<id>/unpacked/` and records which release it was in
`data/<id>/unpacked/unpack_report.json`. It is deterministic: unpacking the
same files twice gives the same tree. Other options go into `UNPACK_ARGS`
too, for example `UNPACK_ARGS="--src DIR --input-id my-release"`.

## 4. Convert and build

The same two commands for every game, from `src/`:

```bash
make GAME=<id> derived      # convert: rooms, scripts, object images, sound effects
make GAME=<id>              # the game's default cartridge
make GAME=<id> CART=<cart>  # any other cartridge (section 6 lists them)
```

`make derived` runs the game's conversion steps in order and logs each one to
`build/<id>/derived_logs/`; on a failure it stops and prints the end of that
step's log. `python3 tools/build/rebuild_derived.py --game <id> --list` prints
the steps and why each sits where it does. Every game converts its rooms, then
its scripts, then its sound effects; Monkey Island 1 and Loom add the steps
their recipes need (fonts, music, the animation catalog, re-baked object
images), listed in `data/<id>/provenance.json`. Run it again after a new
unpack or a recipe change; `make` alone rebuilds only what changed in the
cartridge build, and reruns the script conversion after a converter change.

How long `make derived` took on a 12-core machine (four conversion jobs at
a time): Monkey Island 1 about 18 minutes, Loom 10, Monkey Island 2 8, Zak
7, Indiana Jones 3 4, Indiana Jones 4 1. The first cartridge of a game then
takes 1 to 5 minutes; the others build in seconds. Disk
space: about 300 MB for the repository and one game's derived files.

Without `CART=`, `make` builds the game's default cart (`game.json`
`default_cart`, else its first cart): Monkey Island 1 `cart1`, Loom `cart1`,
Monkey Island 2 `part1`, Zak `sanfran`, Indiana Jones 4 `boot`; Indiana
Jones 3 has only its viewer and tour carts.

## 5. Play

```bash
x64sc -cartcrt build/<id>/<cart>.crt -8 saves.d64
```

Attach a disk image (or, on real hardware, a drive with a formatted disk as
device 8) from the start: saving, loading and every cartridge change go
through it. An empty image can be made with VICE's `c1541`:
`c1541 -format "saves,01" d64 saves.d64`. The project's own VICE command line,
with the KERNAL trap drive it uses for save tests, is in `CONTRIBUTING.md`
("Building and testing").

**Changing cartridges.** An EasyFlash cannot be swapped while the C64 is
running, so a game that spans several cartridges saves your progress to the
disk at the seam ("Please put a formatted save disk in drive 8." if there is
none), then asks you to insert the next cartridge and switch the C64 off and
on. The next cartridge loads that save when it boots. If it boots without
the disk it asks for the save disk and waits. How each game uses this is in
section 6. Design and details:
`docs/archive/plan_save_load_and_cart_handoff.md`.

## 6. The games

### Monkey Island 1 (`mi1-ega`)

**Files** (any letter case):

```
000.LFL                 the index
901.LFL .. 904.LFL      the character sets
DISK01.LEC .. DISK04.LEC
```

**Releases:**

| Input id | Release | `000.LFL` md5 |
|---|---|---|
| `mi1-ega-en` | English, EGA, 4 disks | `1d05cd189e4908f79b57e78a4402f292` |
| `mi1-ega-it` | Italian, EGA, 4 disks | `477dbafbd66a53c98416dc01aef019ad` |

**Build:** section 4: `make GAME=mi1-ega derived`, then `make`, `make CART=cart2`,
`make CART=cart3`. (`cart2min` is a small test cart for the cart-2 hand-off;
you do not need it.)

**Cartridges:** three, played in order. Cart 1 is Part One; at its end the
game saves and asks for cartridge two (Parts Two and Three), which loads the
save. Cart 2 hands over to cart 3 (Part Four) the same way ("Part Three is
complete! Insert cartridge three, then switch your C64 off and on to
continue.").

**Recipes:** none in this repository for now. The project's curation
(`reference`, and `it` for Italian on top of it) is finished but held back
([README](../README.md#monkey-island-1-the-curation-is-held-back)), so
`make` builds the vanilla version.

### Loom (`loom-ega`)

**Files** (all upper case or all lower case):

```
00.LFL                  the index
01.LFL ..               one file per room
99.LFL                  the character set
```

**Releases:**

| Input id | Release | `00.LFL` md5 |
|---|---|---|
| `loom-ega-en` | English, EGA | `37f56ceb13e401a7ac7d9e6b37fecaf7` |
| `loom-ega-de` | German, EGA | `fa127d7c4bb47d05bb1c33ddcaa9f767` |

**Build:** section 4: `make GAME=loom-ega derived`, then:

```bash
make GAME=loom-ega CART=cart1
make GAME=loom-ega CART=cart2
```

(`viewer` and `tour` are test carts.)

**Cartridges:** two, in order. Cart 1 runs from the start through the
dragon to the hole in the dragon's lair; there the game saves ("The first
part of Loom is complete! Insert cartridge two, then switch your C64 off and
on to continue."). Cart 2 loads that save and plays to the end ("Insert your
Loom save disk in drive 8, then wait a moment." if the disk is missing).

**Recipes:** `reference` (the default) and `de` (German, on top of
`reference`: the umlauts and ß in the panel font, and the German versions of
the patches that touch text). Build the German release with
`RECIPES="reference de"` on every command, and set
`SCUMM64_RECIPES="reference de"` for the scripts in section 4.

### Monkey Island 2 (`mi2-dos`)

**Files** (upper or lower case):

```
MONKEY2.000             the index
MONKEY2.001             the data
```

**Releases:**

| Input id | Release | `MONKEY2.000` md5 |
|---|---|---|
| `mi2-dos-en` | English, DOS floppy (ScummVM `monkey2`) | `3686cf8f89e102ececf4366e1d2c8126` |

**Build:** section 4: `make GAME=mi2-dos derived`, then:

```bash
make GAME=mi2-dos CART=part1      # Scabb Island (the boot cartridge)
make GAME=mi2-dos CART=phatt      # Phatt Island
make GAME=mi2-dos CART=booty      # Booty Island
make GAME=mi2-dos CART=finale     # Parts III and IV: LeChuck's fortress, Dinky Island, the ending
```

**Cartridges:** one per island plus the finale, used as a hub, not in a
fixed order. `part1` starts the game. Sailing to another island saves a
travel save to the disk and asks for that island's cartridge; switch the C64
off, change cartridge and switch on, and the destination cartridge loads the
trip and deletes it. Entering Part III from Scabb works the same way into
`finale`. Ordinary saves (the F5 menu, slots 1 to 8) load only on the
cartridge that wrote them: an island cartridge booted with no trip on the
disk opens a load menu, and a save from another cartridge is refused
("Saved with another cartridge."). Details: `docs/plans/plan_mi2_hub_carts.md`.

**Recipes:** `reference` (music curation and the panel font).

### Zak McKracken (`zak-towns`)

**Files** (any letter case):

```
00.LFL                  the index
01.LFL .. 59.LFL        the rooms and resources
98.LFL, 99.LFL          the character sets
```

The `Track*.fla` CD audio files are not read.

**Releases:**

| Input id | Release | `00.LFL` md5 |
|---|---|---|
| `zak-towns-en` | English, FM-Towns | `2d4536a56e01da4b02eb021e7770afa2` |

**Build:** section 4: `make GAME=zak-towns derived`, then:

```bash
make GAME=zak-towns CART=sanfran  # San Francisco, Seattle, London, Bermuda (the boot cartridge)
make GAME=zak-towns CART=world    # Katmandu, Mexico, Peru, Kinshasa, Egypt
make GAME=zak-towns CART=mars     # Mars
```

(`viewer` is a test cart.)

**Cartridges:** three, used as hubs like Monkey Island 2. `sanfran` starts
the game. A flight, a teleport, the parachute jump or switching to a kid
whose region is on another cartridge saves a travel save and asks for that
cartridge ("Insert the World cartridge, then switch your C64 off and on.");
the destination cartridge loads it at boot.

**Recipes:** `reference` (the default).

### Indiana Jones and the Last Crusade (`indy3-ega`)

**Files** (all upper case or all lower case; the copy the port was made from
has lower-case names):

```
00.lfl                  the index
nn.lfl                  one file per room
98.lfl, 99.lfl          the character sets
```

**Releases:**

| Input id | Release | `00.LFL` md5 |
|---|---|---|
| `indy3-ega-en` | English, EGA DOS v1.0 (ScummVM `indy3`, EGA) | `5fbe557049892eb4b709d90916ec97ca` |

The VGA release is a different container and does not unpack.

**Build:** section 4: `make GAME=indy3-ega derived`, then
`make GAME=indy3-ega CART=viewer` or `CART=tour`.

**Cartridges:** test carts only. `viewer` boots into the first room (the
locker room); `tour` cycles through the eight rooms of the first act.

**Recipes:** `reference` (the default).

### Indiana Jones and the Fate of Atlantis (`indy4-dos`)

**Files** (upper or lower case):

```
ATLANTIS.000            the index
ATLANTIS.001            the data
```

The `*.IMS` sound-driver files are not read.

**Releases:**

| Input id | Release | `ATLANTIS.000` md5 |
|---|---|---|
| `indy4-dos-en` | English, DOS floppy (V1.0) | `c63ee46143ba65f9ce14cf539ca51bd7` |

**Build:** section 4: `make GAME=indy4-dos derived`, then
`make GAME=indy4-dos CART=boot` (or `CART=ny`, or `CART=tour`).

**Cartridges:** test carts only. `boot` plays the LucasArts logo and the
opening as far as the college basement; `ny` starts directly in New York
with the verb panel and the inventory; `tour` cycles through the twelve
converted rooms.

**Recipes:** `reference` (the default).

## 7. Which version you build: vanilla and recipes

What ends up on the cartridge is your input, plus SCUMM64's port profile,
plus a stack of **recipes**:

- The **port profile** (`data/<id>/game.json`, `patches.json`) is what
  SCUMM64 needs to run the game at all: memory layout, engine gaps worked
  around in the game's own scripts. It applies to every build.
- A **recipe** is a named set of curation decisions: which animations become
  planted figures, the hand-drawn panel font, background colours, music
  arrangements, and so on. `data/<id>/recipes/reference/` is the project's
  own curation and is the default. Section 6 lists each game's recipes.

```bash
make derived && make                                 # the reference recipe (default)
make VANILLA=1 derived && make VANILLA=1             # no recipe: converter defaults only
make RECIPES="reference de" derived && make RECIPES="reference de"   # German, see below
make WITHOUT=<item> derived && make WITHOUT=<item>
```

(These are Loom commands: add `GAME=loom-ega`, or `GAME=<id>` for another
game.)

- `VANILLA=1` builds the game as the converters see it, with no curation:
  a drafted panel font, uncurated palettes and plain sprites. A recipe
  named in `RECIPES=` that the game does not have is skipped, so Monkey
  Island 1, whose recipes are held back for now, builds the vanilla
  version either way.
- `WITHOUT=<item>` leaves out one curation item (a planted figure, say) and
  everything it spans. `python3 tools/lib/recipe.py items` lists them.
- Each setting can also come from the environment (`SCUMM64_VANILLA`,
  `SCUMM64_RECIPES`, `SCUMM64_WITHOUT`).

**The derived data belongs to one stack.** `make derived` records the stack
it was built for in `data/<id>/.derived_stack`, and `make` refuses to build
carts for a different one:

```
derived data in ../data/mi1-ega was built for "VANILLA=0 RECIPES=reference WITHOUT=",
this build is "VANILLA=1 RECIPES=reference WITHOUT=": run make VANILLA=1 ... derived first
```

Run `make derived` again with the new settings, then `make`. The animation
catalog carries its stack too, and a cartridge build stops if it does not
match; `make derived` rebuilds it.

## 8. Language versions

### Monkey Island 1 in Italian

Unpack the Italian files and build as usual:

```bash
make unpack UNPACK_ARGS="--src /path/to/italian/files"
make derived
make
```

The Italian text builds with its accents folded to plain letters. The `it`
recipe, which adds the accented letters to the panel font and verb wording
that fits the C64 panel, is held back with the rest of the Monkey Island 1
curation ([README](../README.md#monkey-island-1-the-curation-is-held-back)).

### Loom in German

```bash
make GAME=loom-ega unpack UNPACK_ARGS="--src /path/to/german/files"
make GAME=loom-ega RECIPES="reference de" derived
make GAME=loom-ega CART=cart1 RECIPES="reference de"
```

This is a test build (section 6). `docs/plans/plan_loom_german.md` records
how it was made, and that a fresh rooms regeneration did not reproduce every
curated room image: expect differences in the planted figures until that
pipeline is settled.

## 9. Checking a build

```bash
SCUMM64_GAME=<id> python3 tools/lib/recipe.py check          # does every patch fit this input?
SCUMM64_GAME=<id> python3 tools/checks/validate_recipe.py all   # glyphs, verb panel, SID sidecars, cart space
```

(Run from the repository root. Without `SCUMM64_GAME` both check Monkey
Island 1.)

### When something does not apply

`recipe.py check` reports every patch, the port profile's and each recipe's,
as one of:

- **applies**: it fits your input.
- **not applicable**: your input lacks what it edits, or it is marked for
  another release (`applies_to`). The build skips it.
- **stale**: the file is there but its bytes differ. The build stops: the
  patch was written for another release and needs an equivalent for yours.
  `docs/recipes.md` explains how to write one.

## 10. Making your own changes

- **Curation** (planted figures, palettes, music) is edited with
  `tools/curation/curate.py` and `tools/curation/music_curate.py`, which write into the top
  recipe of the stack. Its **Placeholders** tab lists every place the
  outline placeholder sprite can still show (an NPC whose costume is not
  pooled, planted or hidden), per cart, and every costume the scripts put
  the player character in that is not pooled for it (status `ego`: the
  default figure shows instead; the costume's sprite row's Enable adds it to
  `ego.pool_costumes`). The same audit runs from the command line as
  `python3 tools/curation/placeholder_audit.py --game <id>`.
- **A room's background**: `make GAME=<id> export-slot SLOT=room/33/view`
  writes the current view to `build/<id>/export/`; edit it in any paint
  program and bring it back with `python3 tools/graphics/import_view.py 33
  edited.png` (with `SCUMM64_GAME=<id>` for a game other than Monkey
  Island 1), which checks the C64's colour rules first.
- **Your own recipe**: see `docs/recipes.md`.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `check_prereqs: 1 missing ... data/<id>/unpacked/` | Run `make GAME=<id> unpack` first. |
| `... is not a release this port profile knows` | Your files differ from the known releases; see section 2. |
| `unpack_v5: no MONKEY2.000 in ...` (or `ATLANTIS.000`) | The v5 unpacker needs the upper-case file names; rename the files. |
| `unpack_v3: no 00.LFL in ...` | Wrong directory, or mixed-case names (`00.Lfl`); use all upper or all lower case. |
| `FATAL: data/<id>/rooms missing` | The scripts step ran without the rooms step: run `make GAME=<id> derived`, which runs them in order. |
| `No rule to make target '../data/<id>/object_defs.json'` | The game is not converted yet: run `make GAME=<id> derived` before `make`. |
| `derived data ... was built for "...", this build is "..."` | Settings changed since `make derived`; see section 7. |
| `source_patches: ... expected 1 hit(s) ... found 0 -- re-derive` | A stale patch for your input; see section 9. |
| A cart build fails on space (`No free banks`, objimg `SKIPPED`) | A recipe asks for more than fits; `validate_recipe.py budget` shows each cart's free space. |
| The cartridge boots a test room instead of the game | It was built without `CART=`; rebuild with the cart id from section 6. |
