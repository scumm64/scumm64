#!/bin/bash
# Regenerate scripts.json for all rooms.
# Run from mi64/ project root: bash tools/build/regenerate_scripts.sh [room_number]
# Without arguments, regenerates ALL rooms.

set -e
cd "$(dirname "$0")/../.."  # data/<game-id>/ -> repo root


# Derive the pseudo-room (metaroom) alias map from SC_001's pseudoRoom opcodes
# BEFORE converting any script: the converter's known_room_ids() reads
# data/mi1-ega/pseudorooms.json so the forest's loadRoom(201..220) emits LDROOM instead
# of being dropped. See tools/unpack/extract_pseudorooms.py.
python3 tools/unpack/extract_pseudorooms.py \
    data/mi1-ega/unpacked/DISK01 data/mi1-ega/unpacked/DISK02 \
    data/mi1-ega/unpacked/DISK03 data/mi1-ega/unpacked/DISK04 \
    -o data/mi1-ega/pseudorooms.json

# Derive the set of objects whose RUNTIME POSITION a script ever reads
# (walkActorToObject / faceActor / putActorAtObject / startObject /
# loadRoomWithEgo / getDist / doSentence).  build_room.py consults it to decide
# which room objects may ship a 5-byte v8 "scenery" short row instead of the
# full 11-byte RoomObject row: drawObject shifts walk_x/walk_y by the draw
# delta and getObjectXYPos returns it unclamped, so shortening a position
# target would silently kill puzzles like the forest crossing (obj 668).
# Scans the IR, which is the decompiled ORIGINAL bytecode -- conservative,
# since an op the converter later drops still counts as a reference.
python3 tools/unpack/extract_position_targets.py \
    -o data/mi1-ega/position_targets.json

# Derive the rooms whose scripts call createBoxMatrix().  Those are the ONLY
# rooms where a setBoxFlags lock also gates pathfinding: SCUMM v4/v5 walks the
# static BOXM matrix and consults kBoxInvisible only in adjustXYToBeInBox (i.e.
# when choosing a destination), so a lock is not a wall unless a script rebuilt
# the matrix.  Feeds GAME_BOXMATRIX_ROOMS in game_limits.inc, read by the
# walkbox BFS (gfx/walkbox_asm.s box_locked_path).
python3 tools/unpack/extract_box_matrix_rooms.py \
    -o data/mi1-ega/box_matrix_rooms.json

# Regenerate the runtime class-bit map (auto-allocating pre-pass).
# Scans every .dmp for mutable+tested
# object classes and assigns each a packed Var-bit; every conversion below
# (and build_global_scripts.py) consumes the SAME file, so setClass writers
# and classOfIs readers agree by construction. Manual pins live in
# scumm2mi64/class_alloc.py PINS, not here.
(cd tools/convert && python3 -m scumm2mi64.class_alloc)

# Regenerate the sentence-preposition overlay map (SCUMM classes 1-4).
# Assigns each object the
# game setClass'es on that tier a slot in the overlay globals, and records its
# static tier bits so the converter can emit a DELTA. Must run BEFORE any
# conversion below: ls.py/oc.py load the map at import time, and
# gen_game_limits.py turns it into the engine's id table.
(cd tools/convert && python3 -m scumm2mi64.prep_overlay)

# The per-room conversions: converter arguments in data/mi1-ega/convert.json,
# post-conversion steps in data/mi1-ega/post_patches/ (plan_vanilla_and_recipes.md
# M4; they were 81 shell functions here).  Arguments: room numbers, or none for all.
python3 tools/convert/regenerate_room_scripts.py --game mi1-ega "$@"
