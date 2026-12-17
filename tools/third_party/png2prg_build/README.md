# tools/third_party/png2prg: patched for deterministic output

`tools/third_party/png2prg` is png2prg 1.12 by Burglar
(<https://github.com/staD020/png2prg>, tag `v1.12`, commit `4cf8d5b0`), built
with `png2prg-1.12-deterministic.patch`.

## Why the patch

Stock png2prg ranges over Go maps, and Go randomises map iteration order.

The one path that changed our output was `findBgCandidates`. On an image with
no 4-colour 8×8 cell, every colour is a valid background, and png2prg took the
first colour of a map-ordered list. The census (2026-11-15, 111 MI1 view
chunks, 8–30 runs each) found this on rooms 096 and 088:

- **Room 096 (the Part One card):** got background 0, 6 or 14 at random.
- **Room 088:** got 11 or 0.

Every other chunk was already stable.

On a legacy room (`build_room.py` stores black as $D021), a non-black pick
draws that colour's pixels **black**. So the nondeterminism was a visible art
bug, not only byte noise. It also changed the compressed sizes, and therefore
the bank packing of every cart.

The patch:

- returns `Palette.Colors()` in C64-colour order;
- visits `bitpairs.bitpair2color` in bitpair order 0–3 (`bpcCache` keeps the
  last slot visited when a colour sits in two slots).

## Effect

- Every output is byte-identical over repeated runs.
- On the 109 chunks that were already stable, the patched build produces
  exactly the stock binary's bytes.
- Room 096 is now always the black-background variant.
- Room 088 is never packed into a cart.

## Rebuild

```bash
bash tools/third_party/png2prg_build/build.sh          # clone v1.12, patch, build in docker, install
bash tools/third_party/png2prg_build/build.sh --check  # rebuild and compare with tools/third_party/png2prg
```

The build is reproducible: `golang:1.22.12-alpine`, `-trimpath -ldflags="-s -w"`,
`CGO_ENABLED=0`.

| Binary | sha256 |
|---|---|
| patched (current `tools/third_party/png2prg`) | `034c437911dbebd149e6b280ce5a00bd1fbf26488063e1a8a6ff113b99a4fcf4` |
| stock binary it replaces | `c83ff58ed2c9e401c733e4ca6ac5aea207b28ed7b6918ce0335a079b3f318609` |
