#!/bin/bash
# Rebuild tools/third_party/zx02 and tools/third_party/dzx02 from upstream ZX02 (github.com/dmsc/zx02,
# MIT, by Daniel Serpell; THIRD_PARTY.md).  See README.md here.
#
# Needs git, make and a C compiler.  A rebuilt binary is not byte-identical to
# the committed one (that depends on the compiler); what must match is its
# OUTPUT, because the compressed bytes go into every cart.  --check compresses
# a corpus with both and compares.
#
#   bash tools/third_party/zx02_build/build.sh            # writes tools/third_party/zx02, tools/third_party/dzx02
#   bash tools/third_party/zx02_build/build.sh --check    # builds to a temp dir, compares output
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
REPO=https://github.com/dmsc/zx02.git
COMMIT=7ffa0e782c9f5718a8d77ba021c6babc78c7fe19
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

git clone --quiet "$REPO" "$WORK/src"
git -C "$WORK/src" checkout --quiet "$COMMIT"
# upstream rules.mak needs GNU make >= 3.82 (macOS ships 3.81; Homebrew installs gmake)
MAKE_BIN="$(command -v gmake || echo make)"
"$MAKE_BIN" -s -C "$WORK/src" >/dev/null
BUILT="$WORK/src/build"

if [ "${1:-}" = "--check" ]; then
    # The corpus: the repo's own sources and docs (tracked text, always
    # present), concatenated into a few sizes like the room data the build
    # compresses (a few hundred bytes to ~10 KB).
    mkdir -p "$WORK/corpus"
    i=0
    for f in $(cd "$ROOT" && git ls-files 'src/*.s' 'src/*.c' 'docs/*.md' | sort | head -60); do
        head -c $(( (i % 12 + 1) * 800 )) "$ROOT/$f" > "$WORK/corpus/$i.bin"
        i=$((i + 1))
    done
    bad=0
    for f in "$WORK"/corpus/*.bin; do
        "$ROOT/tools/third_party/zx02" -f "$f" "$f.ref" >/dev/null 2>&1
        "$BUILT/zx02" -f "$f" "$f.new" >/dev/null 2>&1
        cmp -s "$f.ref" "$f.new" || { echo "DIFFERS: $(basename "$f")"; bad=$((bad + 1)); }
        "$BUILT/dzx02" "$f.new" "$f.back" >/dev/null 2>&1
        cmp -s "$f" "$f.back" || { echo "ROUND TRIP FAILS: $(basename "$f")"; bad=$((bad + 1)); }
    done
    [ "$bad" -eq 0 ] && echo "OK: the build compresses $i files exactly like tools/third_party/zx02" || exit 1
else
    install -m 755 "$BUILT/zx02" "$ROOT/tools/third_party/zx02"
    install -m 755 "$BUILT/dzx02" "$ROOT/tools/third_party/dzx02"
    echo "wrote tools/third_party/zx02 and tools/third_party/dzx02 (upstream $COMMIT)"
fi
