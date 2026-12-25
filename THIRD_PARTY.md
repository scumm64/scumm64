# Third-party code and tools

SCUMM64 is licensed under the GNU General Public License, version 3 or (at
your option) any later version; see [LICENSE](LICENSE). The parts below come
from other projects and keep their own licenses.

## Code in this repository

| Path | Origin | License |
|---|---|---|
| `src/util/dzx0.s` | 6502 ZX02 decompressor, based on `zx02-optim.asm` from [dmsc/zx02](https://github.com/dmsc/zx02) by Daniel Serpell | MIT |
| `tools/third_party/zx02_src/` | ZX02 compressor and decompressor source from [dmsc/zx02](https://github.com/dmsc/zx02) by Daniel Serpell (commit `7ffa0e78`), unmodified; `make` builds `tools/third_party/zx02` and `dzx02` from it | MIT; the parts from ZX0 by Einar Saukas are BSD-3-Clause (`LICENSE.zx0`) |
| `tools/audio/imuse_player/` | iMUSE sequencer ported from [ScummVM](https://www.scummvm.org/) (`engines/scumm/imuse/`) | GPL-3.0-or-later |
| `tools/audio/adlib_music_render.py` | port of ScummVM's `engines/scumm/players/player_ad.cpp` | GPL-3.0-or-later |
| `calc_movement_factor` in `src/gfx/walkbox_asm.s` | port of ScummVM's `Actor::calcMovementFactor()` (`engines/scumm/actor.cpp`) | GPL-3.0-or-later |
| `tools/third_party/png2prg_build/png2prg-1.12-deterministic.patch` | patch against [png2prg](https://github.com/staD020/png2prg) by Burglar | MIT (same as png2prg) |

Much of the engine follows the behaviour of ScummVM's SCUMM engine, which
was read as the reference for how the original games work. Thanks to the
ScummVM team.

## Tools installed or built at setup (not in the repository)

`make check-prereqs` lists them and how to get each one.

| Tool | Where it comes from | License |
|---|---|---|
| cc65 (`cl65`, `ca65`, `ld65`) | <https://cc65.github.io/> | zlib |
| descumm (ScummVM tools) | <https://github.com/scummvm/scummvm-tools> | GPL-3.0-or-later |
| png2prg | `bash tools/third_party/png2prg_build/build.sh` | MIT |
| retropixels | `cd tools && npm install` | MIT |
| ImageMagick | system package | ImageMagick License |
| Nuked OPL3 (optional, host-side reference audio) | compiled from a local ScummVM checkout by `tools/audio/opl_nuked.py` | GPL / LGPL-2.1 |
| VICE (testing) | <https://vice-emu.sourceforge.io/> | GPL-2.0-or-later |

## Game data

None. SCUMM64 ships no game data. You need your own copy of each original
game; see [README.md](README.md). LucasArts, the game titles and their
characters are trademarks of their respective owners. SCUMM64 is not
affiliated with or endorsed by LucasArts, Lucasfilm or Disney.
