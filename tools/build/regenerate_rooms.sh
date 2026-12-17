#!/bin/bash
# Dispatcher: run the active game's room-asset regeneration recipe
# (data/<game-id>/regenerate_rooms.sh). See regenerate_scripts.sh for the
# game-selection convention.
set -e
cd "$(dirname "$0")/../.."
GAME="${GAME:-${SCUMM64_GAME:-${MI64_GAME:-mi1-ega}}}"
RECIPE="data/$GAME/regenerate_rooms.sh"
if [ ! -f "$RECIPE" ]; then
    echo "regenerate_rooms: no recipe for game '$GAME' ($RECIPE missing)" >&2
    exit 1
fi
exec bash "$RECIPE" "$@"
