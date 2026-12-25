# tools/third_party/zx02: the ZX02 compressor

`tools/third_party/zx02` (compressor) and `tools/third_party/dzx02`
(decompressor) are ZX02 by Daniel Serpell (<https://github.com/dmsc/zx02>,
MIT; see THIRD_PARTY.md). The engine's 6502 decompressor, `src/util/dzx0.s`,
is based on the same project's `zx02-optim.asm`.

The source is vendored, unmodified, in `tools/third_party/zx02_src/`
(upstream commit `7ffa0e78`). `make` builds both binaries the first time it
needs them, so you only need a C compiler. By hand:

```bash
bash tools/third_party/zx02_build/build.sh            # build both
bash tools/third_party/zx02_build/build.sh --check    # build, then check the output
```

`CC` and `CFLAGS` are honoured (default `cc -O2`).

## What must match

The compressed bytes go into every cart (room views, masks, object images,
global scripts), so every build of zx02 must compress exactly like the one
the carts were made with. ZX02's optimal compressor is deterministic, so this
holds unless a compiler miscompiles it.

`--check` compresses a fixed 48-file corpus (`corpus.py`: the same bytes on
every platform) and compares each result with `expected.sha256`. Those hashes
were recorded with the x86-64 Linux binary the repository used to ship, and
the check also round-trips every file through `dzx02`. Before that binary was
retired, upstream commits `af53aeb7` and `7ffa0e78` both compressed 300 MI1,
Loom, MI2, Zak and Indy room files exactly like it.

The build calls the compressor with no options (`tools/third_party/zx02 in out`), from
`tools/build/build_room.py`, `tools/graphics/gen_object_patches.py` and `tools/build/build_crt.py`.
