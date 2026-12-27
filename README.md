# SCUMM64

**LucasArts adventure games from the PC, ported to the Commodore 64.**

*Loom*, *The Secret of Monkey Island*, *Monkey Island 2* and the two
*Indiana Jones* adventures came out for PCs and 16-bit computers between
1989 and 1992. None of them was ever released for the C64. SCUMM64 brings
them to it: a machine from 1982 with a 1 MHz processor and 64 KB of memory,
plus a cartridge. Some already play from start to finish, others are in
progress: see [Status](#status).

<p align="center">
  <img src="https://github.com/scumm64/scumm64/releases/download/media/mi1-ega.gif" width="380" alt="The Secret of Monkey Island running on a Commodore 64: the intro and the Scumm Bar">
  <img src="https://github.com/scumm64/scumm64/releases/download/media/loom-ega.gif" width="380" alt="Loom running on a Commodore 64: the opening, to the Elders leaving as swans">
</p>
<p align="center">
  <img src="https://github.com/scumm64/scumm64/releases/download/media/mi2-dos.png" width="188" alt="Monkey Island 2 on a Commodore 64: the Woodtick bridge">
  <img src="https://github.com/scumm64/scumm64/releases/download/media/zak-towns.png" width="188" alt="Zak McKracken on a Commodore 64: Zak's apartment">
  <img src="https://github.com/scumm64/scumm64/releases/download/media/indy3-ega.png" width="188" alt="Indiana Jones and the Last Crusade on a Commodore 64">
  <img src="https://github.com/scumm64/scumm64/releases/download/media/indy4-dos.png" width="188" alt="Indiana Jones and the Fate of Atlantis on a Commodore 64: the opening">
</p>

## What it does

LucasArts wrote these games in **SCUMM**, its own scripting system: a game
is a set of data files (rooms, characters, scripts, music), and a small
program, the interpreter, plays them. That is how
[ScummVM](https://www.scummvm.org) runs them on modern computers. SCUMM64
brings the same idea to the C64, in two parts:

- **An engine for the C64**, written for this project, that runs the
  games' scripts: walking, dialogue, puzzles, inventory, cutscenes, saving.
- **Converters**, run on your own computer, that read your copy of the
  original PC game and turn it into C64 cartridge images.

So these are not remakes. The puzzles, dialogue and rooms
come from the original game files, re-encoded for the C64.
A game is too big for one cartridge, so it is spread over several. When you
reach the end of one, the game saves to disk and asks for the next.

**The exception is Zak McKracken**, which did come out on the C64, in 1988.
The version here is the later FM-Towns one, a 256-colour remake for a
Japanese computer, which the C64 never had.

**What you need:** your own copy of a game (none is included, see
[below](#no-game-data-here)), a Linux, Windows (WSL2) or macOS computer to
convert it, and a C64 with an [EasyFlash](docs/easyflash.md) cartridge, or
an emulator such as [VICE](https://vice-emu.sourceforge.io).

## Status

This table is the one place that says how far each game is; the other
documents link here. "Vanilla" is the converter-defaults build
(`make VANILLA=1`); a "recipe" is the curated layer on top of it (see
[Vanilla and recipes](#vanilla-and-recipes)).

| Game | `GAME=` | SCUMM | Vanilla playable | Recipe (curated) | Carts | Notes |
|---|---|---|---|---|---|---|
| Loom (EGA) | `loom-ega` | v3 | yes, end to end | complete (`reference`); German `de`: a test build ([plan](docs/plans/plan_loom_german.md)) | 2 | **Content-complete.** |
| Monkey Island 2: LeChuck's Revenge (DOS) | `mi2-dos` | v5 | yes, end to end | partial (`reference`) | 4 (Scabb, Phatt, Booty, Finale) | Only the Scabb cart plays music, still to be curated. Open: two Part III light effects, Look at on some carried items. [Plan](docs/plans/plan_mi2_hub_carts.md). |
| Zak McKracken (FM-Towns) | `zak-towns` | v3 | yes, in playtest | started (`reference`: backgrounds, the C64 sound table) | 3 (San Francisco, world, Mars) | Silent for now: the sounds will come from the C64 original ([plan](docs/plans/plan_zak_sound_table.md)). [Plan](docs/plans/plan_zak_fmtowns_v3.md). |
| Indiana Jones and the Last Crusade (EGA) | `indy3-ega` | v3 | no: test carts show the first act's rooms | started (`reference`: one background) | test carts only | [Plan](docs/plans/plan_indy3_ega_v3.md). |
| Indiana Jones and the Fate of Atlantis (DOS floppy) | `indy4-dos` | v5 | no: the opening, and New York on a test cart | started (`reference`: panel font, backgrounds) | test carts only | [Plan](docs/plans/plan_indy4_dos_v5.md). |
| The Secret of Monkey Island (EGA) | `mi1-ega` | v4 | yes, end to end | complete, [held back for now](#monkey-island-1-the-curation-is-held-back) | 3 | **Content-complete.** |

Known, deliberate differences from the original games are listed in
[docs/known_limitations.md](docs/known_limitations.md).

## No game data here

Like ScummVM, this repository ships only the engine, the converters and the
toolchain. To build a cartridge you need **your own copy** of the original
game. Everything game-specific is extracted from it at build time.

The unpacker recognises the supported releases by checksum
(`extract.inputs` in `data/<game>/game.json`) and refuses others, with the
checksum it saw; [docs/getting_started.md](docs/getting_started.md) lists
them per game.

## Quick start

On Linux, or on Windows under WSL2 (Ubuntu 24.04), from the repository
root, the same for every game (`GAME=` from the table above):

```bash
cd src
make GAME=mi1-ega check-prereqs                                   # what to install
make GAME=mi1-ega unpack UNPACK_ARGS="--src /path/to/your/files"  # your original disks
make GAME=mi1-ega derived                                         # convert
make GAME=mi1-ega                                                 # -> build/mi1-ega/cart1.crt
make GAME=mi1-ega CART=cart2                                      # the other cartridges
```

Each game's files, releases and cartridges are in
[docs/getting_started.md](docs/getting_started.md), section 6.

To skip `--src` on every unpack, put `{"source_local": "/path/to/your/files"}`
in `data/<game>/local.json` (git-ignored).

Full walk-through, prerequisites and troubleshooting:
**[docs/getting_started.md](docs/getting_started.md)**.

## Playing

- **Emulator:** VICE 3.x (`x64sc`) with EasyFlash support:
  `x64sc -cartcrt build/mi1-ega/cart1.crt`. For saving and for the
  cartridge changes, attach a disk image: `-8 saves.d64`.
- **Real hardware:** a PAL or NTSC C64 with an EasyFlash cartridge and a
  disk drive for saves. Write each `.crt` to its EasyFlash with your usual
  flashing tool.

## Vanilla and recipes

A build is your input, plus SCUMM64's port profile (what it needs to run the
game at all), plus a stack of **recipes**: curation such as hand-drawn fonts,
sprite animations planted into backgrounds, palettes and music arrangements.

```bash
make GAME=loom-ega VANILLA=1 derived && make GAME=loom-ega VANILLA=1       # converter defaults only
make GAME=loom-ega RECIPES="reference de" derived && make GAME=loom-ega RECIPES="reference de"   # German
make GAME=loom-ega WITHOUT=<item> derived && make GAME=loom-ega WITHOUT=<item>   # leave out one item
```

A recipe is a directory of decision files and assets; the format is in
**[docs/recipes.md](docs/recipes.md)**.

### Monkey Island 1: the curation is held back

The Monkey Island 1 EGA curation (the `reference` recipe and the Italian
`it` recipe on top of it) is finished, but it is not in this repository
for now. Another team is preparing their own Commodore 64 version of
Monkey Island, and we agreed to wait for it. The recipe will be published
here after their release.

Until then, Monkey Island 1 builds as the vanilla version: the whole game
plays from start to end, but only with the converters' own font, palettes,
default sprites, non-curated music, and none of the planted animations.

The story behind this decision is in
[Ask me about Loom on the C64](https://jamez.it/blog/2026/12/21/ask-me-about-loom-on-the-c64/).

## Documentation

[docs/getting_started.md](docs/getting_started.md) takes you from your
original disks to a cartridge; [CONTRIBUTING.md](CONTRIBUTING.md) has the
project rules. [docs/README.md](docs/README.md) indexes every document.

## How it was made

SCUMM64 was written with extensive help from AI coding assistants, under
the author's direction and testing: design decisions, curation and every
playtest are human.

## License

SCUMM64 is free software, licensed under the
[GNU General Public License v3.0 or later](LICENSE). Parts come from other
projects (ScummVM, zx02, png2prg); see [THIRD_PARTY.md](THIRD_PARTY.md).

SCUMM64 is a fan project. It is not affiliated with or endorsed by
LucasArts, Lucasfilm, Disney or the ScummVM project. The game titles and
characters are trademarks of their respective owners.
