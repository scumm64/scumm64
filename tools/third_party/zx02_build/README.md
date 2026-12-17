# tools/third_party/zx02: the ZX02 compressor

`tools/third_party/zx02` (compressor) and `tools/third_party/dzx02` (decompressor) are ZX02 by
Daniel Serpell (<https://github.com/dmsc/zx02>, MIT; see THIRD_PARTY.md),
unmodified. The engine's 6502 decompressor, `src/util/dzx0.s`, is based on the
same project's `zx02-optim.asm`.

The repository ships both as x86-64 Linux binaries, so a build needs no extra
step. On another platform, or to rebuild them from source:

```bash
bash tools/third_party/zx02_build/build.sh            # clone, build, install tools/third_party/zx02 + tools/third_party/dzx02
bash tools/third_party/zx02_build/build.sh --check    # build to a temp dir and compare, install nothing
```

The script needs git, make and a C compiler, and builds upstream commit
`7ffa0e78` (the upstream build, `make`, with its default flags).

## What must match

A rebuilt binary is not byte-identical to the committed one: that depends on
the compiler. What has to match is the compressed output, because it goes
into every cart (room views, masks, object images, global scripts). ZX02's
optimal compressor is deterministic, so the same input gives the same bytes
on any build of the same code.

`--check` compresses 60 files cut from the repository's own sources with
both binaries, compares the results, and round-trips each through the built
`dzx02`. When the committed binaries were last checked, upstream commits
`af53aeb7` and `7ffa0e78` both compressed 300 MI1, Loom, MI2, Zak and Indy
room files (bundles, masks, object images) exactly like them.

The build calls the compressor with no options (`tools/third_party/zx02 in out`), from
`tools/build/build_room.py`, `tools/graphics/gen_object_patches.py` and `tools/build/build_crt.py`.
