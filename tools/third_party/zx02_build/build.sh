#!/bin/bash
# Build tools/third_party/zx02 and tools/third_party/dzx02 from the vendored
# ZX02 source in tools/third_party/zx02_src (github.com/dmsc/zx02, MIT, by
# Daniel Serpell; THIRD_PARTY.md).  src/Makefile runs this when the binaries
# are missing, so a build needs nothing but a C compiler.  See README.md here.
#
#   bash tools/third_party/zx02_build/build.sh            # build both
#   bash tools/third_party/zx02_build/build.sh --check    # build, then compare with expected.sha256
#
# The compressed bytes go into every cart, so what must not change is the
# output: --check compresses a fixed corpus (corpus.py) and compares each
# result with the hashes recorded from the binary the carts were made with.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
SRC="$ROOT/tools/third_party/zx02_src"
OUT="$ROOT/tools/third_party"
CC="${CC:-cc}"
CFLAGS="${CFLAGS:--O2}"

$CC $CFLAGS -DNDEBUG -o "$OUT/zx02" "$SRC/zx02.c" "$SRC/compress.c" "$SRC/optimize.c" "$SRC/memory.c"
$CC $CFLAGS -DNDEBUG -o "$OUT/dzx02" "$SRC/dzx02.c"
echo "built tools/third_party/zx02 and tools/third_party/dzx02"

if [ "${1:-}" = "--check" ]; then
    WORK="$(mktemp -d)"
    trap 'rm -rf "$WORK"' EXIT
    python3 "$HERE/corpus.py" "$WORK"
    bad=0
    while read -r want name; do
        f="$WORK/$name"
        "$OUT/zx02" -f "$f" "$f.zx2" >/dev/null 2>&1
        got="$(python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$f.zx2")"
        [ "$got" = "$want" ] || { echo "DIFFERS: $name"; bad=$((bad + 1)); }
        "$OUT/dzx02" "$f.zx2" "$f.back" >/dev/null 2>&1
        cmp -s "$f" "$f.back" || { echo "ROUND TRIP FAILS: $name"; bad=$((bad + 1)); }
    done < "$HERE/expected.sha256"
    [ "$bad" -eq 0 ] && echo "OK: $(wc -l < "$HERE/expected.sha256" | tr -d ' ') files compress as expected and round-trip" || exit 1
fi
