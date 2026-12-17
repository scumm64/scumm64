#!/bin/bash
# Rebuild tools/third_party/png2prg: upstream png2prg 1.12 (github.com/staD020/png2prg,
# tag v1.12 = 4cf8d5b065e0f737097d254dc177711cf7107da5) + the SCUMM64
# determinism patch next to this script.  See README.md here.
#
# Needs git and docker (no local Go toolchain).  The build is reproducible:
# the same patch + image must give the sha256 recorded in README.md.
#
#   bash tools/third_party/png2prg_build/build.sh            # writes tools/third_party/png2prg
#   bash tools/third_party/png2prg_build/build.sh --check    # builds to a temp dir, compares
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
TAG=v1.12
COMMIT=4cf8d5b065e0f737097d254dc177711cf7107da5
IMAGE=golang:1.22.12-alpine
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

git clone --quiet --depth 1 --branch "$TAG" https://github.com/staD020/png2prg.git "$WORK/src"
[ "$(git -C "$WORK/src" rev-parse HEAD)" = "$COMMIT" ] || { echo "FATAL: $TAG is not $COMMIT" >&2; exit 1; }
git -C "$WORK/src" apply "$HERE/png2prg-1.12-deterministic.patch"
mkdir -p "$WORK/cache"
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/cache -e GOCACHE=/cache/go -e GOPATH=/cache/path \
    -e CGO_ENABLED=0 -e GOFLAGS=-modcacherw -v "$WORK/src":/src -v "$WORK/cache":/cache -w /src "$IMAGE" \
    go build -trimpath -ldflags="-s -w" -o png2prg ./cmd/png2prg
sha256sum "$WORK/src/png2prg"
if [ "${1:-}" = "--check" ]; then
    cmp "$WORK/src/png2prg" "$ROOT/tools/third_party/png2prg" && echo "OK: tools/third_party/png2prg matches the build"
else
    install -m 755 "$WORK/src/png2prg" "$ROOT/tools/third_party/png2prg"
    echo "wrote tools/third_party/png2prg"
fi
