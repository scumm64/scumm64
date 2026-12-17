#!/bin/bash
# Export the committed tree of this (private, full-history) SCUMM64 repo into a NEW repository
# with a single commit and no history.  Usage:
#   bash tools/build/release_export.sh /path/to/new/dir [--commit]
# Without --commit it only exports and checks; with it, it also runs git init
# and makes the first commit (using the git identity configured in DEST).
set -euo pipefail
SRC=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
DEST=${1:?usage: release_export.sh DEST_DIR [--commit]}
COMMIT=${2:-}

[ -e "$DEST" ] && { echo "export: $DEST already exists; pick a new directory"; exit 1; }
cd "$SRC"
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "export: the private repo has uncommitted changes to tracked files; commit or stash them first"
    exit 1
fi
REV=$(git rev-parse --short HEAD)
mkdir -p "$DEST"
git archive --format=tar HEAD | tar -x -C "$DEST"
echo "exported $SRC @ $REV -> $DEST ($(find "$DEST" -type f | wc -l) files, $(du -sh "$DEST" | cut -f1))"

# --- safety checks: anything here blocks the first commit ---
cd "$DEST"
bad=0
check() {  # check "what" <command producing offending paths>
    local what=$1; shift
    local out; out=$("$@" || true)
    if [ -n "$out" ]; then echo "BLOCKER: $what"; echo "$out" | head -20 | sed 's/^/    /'; bad=1; fi
}
check "cartridge, disk or snapshot images"  find . -type f \( -iname '*.crt' -o -iname '*.d64' -o -iname '*.vsf' -o -iname '*.prg' -o -iname '*.sav*' \)
check "original game files"                 find . -type f \( -iname '*.lfl' -o -iname '*.lec' -o -iname '*.000' -o -iname '*.001' -o -iname '*.ppm' \)
check "unpacked/derived game data dirs"     find ./data -type d \( -name unpacked -o -name rooms -o -name global_scripts -o -name orphan -o -name ir \)
check "home-directory paths"                grep -rIlF "$HOME/" .
check "decompiled scripts"                  grep -rIl --include='*.txt' -E '^\[[0-9A-F]{4}\] \([0-9A-F]{2}\) ' .
check "files over 1 MB"                     find . -type f -size +1M
check "private files (.gitattributes export-ignore)"  find . -maxdepth 2 \( -name CLAUDE.md -o -path ./docs/history \)
check "links into the private docs/history"         grep -rIl "docs/history/" --exclude=release_export.sh .
echo "binaries (expected: tools/third_party/zx02, tools/third_party/dzx02):"
find . -type f -exec sh -c 'for f; do grep -Iq . "$f" 2>/dev/null || [ ! -s "$f" ] || echo "    $f"; done' _ {} +

if [ $bad -ne 0 ]; then echo "export: fix the blockers in the private repo, commit, and export again"; exit 1; fi
echo "checks: clean"

if [ "$COMMIT" = "--commit" ]; then
    git init -q -b main
    git add -A
    git commit -q -m "SCUMM64: initial public release"
    echo "committed: $(git log --oneline -1) as $(git log -1 --format='%an <%ae>')"
    echo "next: git remote add origin git@github.com:scumm64/scumm64.git && git push -u origin main"
else
    echo "dry run: no git repo created (pass --commit to create it)"
fi
