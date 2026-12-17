#!/bin/bash
# Dispatcher: run the active game's per-room script-regeneration recipe.
# The recipe itself is game data — it lives at
# data/<game-id>/regenerate_scripts.sh (per-room converter invocations +
# PATCH_EOF byte-patch blocks are game knowledge, not tooling).
# Game selection: $GAME, else $SCUMM64_GAME (exported by src/Makefile), else
# mi1-ega.
set -e
cd "$(dirname "$0")/../.."
GAME="${GAME:-${SCUMM64_GAME:-${MI64_GAME:-mi1-ega}}}"
RECIPE="data/$GAME/regenerate_scripts.sh"
if [ ! -f "$RECIPE" ]; then
    echo "regenerate_scripts: no recipe for game '$GAME' ($RECIPE missing)" >&2
    exit 1
fi
# patches.json "source_patches" (tools/lib/source_patches.py): fail before any
# conversion if a pattern selects nothing or an original changed.
SCUMM64_GAME="$GAME" python3 tools/lib/source_patches.py
exec bash "$RECIPE" "$@"
