#!/usr/bin/env python3
"""
replay_play.py — replay a recorded JSONL log into a running SCUMM64 session.

Reads the JSONL produced by tools/emulator/replay_record.py and dispatches each
event through the existing C-side debug hooks in game.c:

    scene    — poke Var[107..110] from snapshot, then $0277=$40 ($C6=1) → ui_debug_scene_commit()
    verb     — poke $0278=verb_id,  then $0277=$24 ($C6=1)              → ui_debug_verb_click(verb)
    dialogue — poke $0278=opt_index, then $0277=$25 ($C6=1)             → ui_commit_dialogue_choice(idx)

The dialogue hook reads verb_id/msg_id from the live dlg tables (like a real
click).

Sync between events (default, state-gated): for each event, wait until the
game state matches what the event was recorded under (room, interactivity,
and for dialogue the live option set), firing the '&' skip hook whenever a
cutscene blocks input, then fire and verify the result. On the first event
whose precondition never arrives within --event-timeout, stop and print a
located divergence report. This is what lets a recording replay correctly
across walks / room transitions unattended.

--step-gate (engine built with `make DEBUG_STEP=1`) FREEZES the game between
events and runs the OUTCOME-DRIVEN dispatcher: restore the
recording's state anchor (<input>.state.json, build-portable), fire each event
from an engine park, wait for its effect, retry a group of identical clicks
within a game-frame budget, and score the live GAME STATE (room, inventory,
touched objects) against the recording at every event -- the RNG stream is
reported, not scored.  Ends with `RESULT: PASS|FAIL`.  This is the tool for
"does a small engine change alter a recorded play?"; see
docs/debugging.md "Replaying a scenario".  `--launch` makes it
self-contained (its own VICE + proxy).

--time-anchor selects the legacy behaviour: fire events on recorded
music_timer offsets (brittle across room transitions; kept as a fallback).

Usage:
    # terminal 1
    python3 tools/emulator/vice_proxy.py
    # terminal 2 — boot x64sc with the cart and -remotemonitor
    # terminal 3
    python3 tools/emulator/replay_play.py scenarios/foo.jsonl [--warp]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import shutil
import json
import os
import re
import socket
import sys
import time
from typing import Optional

# Reuse the recorder's proxy client + symbol/mem helpers.
sys.path.insert(0, str(TOOLS))
from replay_record import (
    ProxyClient, parse_mem, lookup_addr, u16le, resolve_cursor_addrs,
    halt, resume, write_bytes, read_block, read_frame_counter,
    verify_build_matches, romcall_addr_macro, event_model,
    ROMCALL_H_DEFAULT, MAIN_PRG_DEFAULT,
    GLOBALS_BASE, VAR_TIMER, VAR_107, VAR_108, VAR_109, VAR_110, VAR_134,
    VAR_CURSORSTATE, VAR_USERPUT, VAR_VERB_SCRIPT, refcount_on, VISIBLE_INV,
    DLG_STATE_LO, DLG_STATE_HI, VAR_VMX, VAR_VMY, cpath_ring,
    PROXY_DEFAULT, LBL_DEFAULT, ANY_HIT_RE, PROMPT_RE,
)
import replay_state as rs

# Dialogue msg ids that are not an identity: 255 = empty slot, 254 =
# MSG_ID_DYNAMIC (the option's text lives in DLG_DYN_TEXT -- the insult
# fight's learned-insult pages).  A recorded choice with one of these can only
# be replayed by its index.
DLG_MSG_SENTINELS = (254, 255)

# Debug-hook kernel-keybuf channel (game.c debug-agent hooks).
KBD_KEYNUM = 0xC6     # byte count of keys in buffer
KBD_BUF_0  = 0x0277   # first key code (PETSCII)
KBD_ARG    = 0x0278   # auxiliary 1-byte payload for $, # and %
KEY_SCENE  = 0x40     # '@'  scene-click commit
KEY_INV    = 0x23     # '#'  inventory-slot click
KEY_VERB   = 0x24     # '$'  verb-button click
KEY_DLG    = 0x25     # '%'  dialogue-option click (arg = option index)
KEY_SKIP   = 0x26     # '&'  cutscene skip (no arg)
KEY_WALK   = 0x2A     # '*'  walk ego to (x,y): $0278 x_lo, $0279 x_hi, $027A y
KEY_INPUT  = 0x5E     # '^'  ui_send_scumm_input($0278 area, $0279/$027A code, $027B mode)
KBD_ARG2   = 0x0279   # walk x_hi
KBD_ARG3   = 0x027A   # walk y

# Engine state the player polls to reach interactive gameplay before
# dispatching. Cutscene/override flags are low RAM (read fine via any bank);
# current_room sits under the $A000-$BFFF cart shadow, so it must be read
# with the monitor's 'ram' bank selected (see set_bank_ram / vice_drive.py).
# scroll_x (romcall.h): VAR_VIRT_MOUSE_X = (cursor_x - 24) + 2*scroll_x, so the
# cursor that reproduces a recorded world position depends on the live camera.
SCROLL_X_ADDR = 0xCFEA          # fallback; resolved from romcall.h at startup
CURSOR_X_MIN, CURSOR_X_MAX = 24, 343

VM_CUTSCENE_ACTIVE = 0xCFA5
VM_OVERRIDE_ACTIVE = 0xCFA6
CURRENT_ROOM       = 0xBEDF   # default; resolved by name from the .lbl at startup
VAR_181            = 0xCD8A   # GLOBALS_BASE + 181*2 — verb post-verify
VAR_HAVE_MSG       = 0xCC26   # Var[3] — non-zero while speech/message is on screen
DLG_MODE           = DLG_STATE_LO  # $02DA
# Ego position + cursor (under cart shadow → bank ram). Resolved by name at
# startup; these are fallback defaults only. Cursor must be restored before a
# scene commit because handle_input recomputes VAR_VIRT_MOUSE_X/Y (Var[72]/Var[112])
# from the cursor each tick, and position-gated verb scripts (e.g. room 57's
# LS_201 troll-talk: `if VAR_VIRT_MOUSE_X >= 132`) read those.
ACTOR_X_ADDR = 0xBEFC
ACTOR_Y_ADDR = 0xBEFE
WALKING_ADDR = 0          # game.c `walking` (ego walk in flight); 0 = unresolved
# Frame-indexed runs: re-park ONE pass after a pre-walk ends instead of waiting
# out the 30-pass settle debounce (set from --frame-indexed / --settle-commit).
FAST_COMMIT = False
# NOT fallbacks any more: resolved at startup from game.lbl (actor) and
# romcall.h (cursor).  The old hardcoded cursor pair ($BF40/$BF42) was the
# pre-relocation MAIN DATA address; `_cursor_x` stopped existing when the
# cursor moved to fixed low RAM, the lookup started throwing, the except
# branch kept the stale value, and dispatch_scene then wrote four bytes of
# recorded coords into what is now MAIN's CODE segment on every scene event.
# Resolution is hard-failed instead of defaulted -- see resolve_cursor_addrs.
CURSOR_X_ADDR = 0
CURSOR_Y_ADDR = 0
# DEBUG_STEP cursor-path ring (_dbg_cpath_count, _dbg_cpath), resolved in
# main(): its newest entry is the cursor the mouse globals were last
# refreshed from (dispatch_input's world-click aim).  None = not available.
CPATH_LIVE = None
# Inventory window state: resolved from game.lbl at startup, 0 = unknown
# (dispatch_inv then cannot scroll).  The scroll arrows are NOT recorded, so
# an "inv" event whose item sits outside the live window has to be scrolled
# into it by the replayer -- see dispatch_inv.  MI1's own SC_009 owns the
# window: the scroll is SCUMM Var[118] and
# setting VM_INV_DIRTY makes the engine rerun the inventory script.
VAR_INV_SCROLL = GLOBALS_BASE + 2 * 118   # MI1 SC_009's scroll offset
VM_INV_DIRTY = 0xCF96                     # romcall.h: rerun VAR_INVENTORY_SCRIPT
INV_COUNT_ADDR = 0           # u8 inv_count
INVENTORY_ADDR = 0           # u8 inventory[MAX_INVENTORY]
UI_RESTORE_DELAY_ADDR = 0    # u8 ui_restore_delay: 1 = redraw the command UI next frame


# ---------- low-level monitor helpers --------------------------------------
# halt / resume / write_bytes / read_block live in replay_record.py (shared
# with replay_state.py and park_probe.py); re-exported here by the import.


# DEBUG_RNG's xorshift8 state (vm_rom.c, Makefile "Deterministic RNG").  The
# triple is full-period 255 and never yields 0, so this byte IS the position in
# the random stream: two runs that agree here have drawn the same number of
# times since boot, and two that disagree never will again.
DEBUG_RNG_STATE = 0xDFEF


def read_rng_state(client: ProxyClient) -> Optional[int]:
    """Read $DFEF.  Needs the monitor's `io` bank and nothing else will do:
    with `bank ram` this address reads the RAM *underneath* I/O2, a constant
    $FF.  The
    caller is responsible for being inside a begin_tx/halt window; the bank is
    put back to `ram`, which is what every other read here assumes.
    """
    try:
        client.cmd_collect("bank io", prompts=1, timeout=2.0)
        b = read_block(client, DEBUG_RNG_STATE, DEBUG_RNG_STATE)
    finally:
        client.cmd_collect("bank ram", prompts=1, timeout=2.0)
    return b[0] if b else None


def write_rng_state(client: ProxyClient, value: int) -> Optional[int]:
    """Stamp $DFEF and read it back; returns what stuck, or None.

    Read-back is not paranoia: a monitor write to EasyFlash I/O space does not
    always do what it looks like (a monitor write to $DE00 does NOT switch the
    EF bank -- feedback_vice_monitor_harness_traps_2026_09_16), so the one
    thing that settles whether this works is whether the byte comes back.
    Caller supplies the halted begin_tx window.
    """
    try:
        client.cmd_collect("bank io", prompts=1, timeout=2.0)
        write_bytes(client, DEBUG_RNG_STATE, value & 0xFF)
        b = read_block(client, DEBUG_RNG_STATE, DEBUG_RNG_STATE)
    finally:
        client.cmd_collect("bank ram", prompts=1, timeout=2.0)
    return b[0] if b else None


def write_rng_state_halted(client: ProxyClient, value: int) -> Optional[int]:
    client.begin_tx()
    try:
        halt(client)
        v = write_rng_state(client, value)
        resume(client)
    finally:
        client.end_tx()
    return v


def read_rng_state_halted(client: ProxyClient) -> Optional[int]:
    client.begin_tx()
    try:
        halt(client)
        v = read_rng_state(client)
        resume(client)
    finally:
        client.end_tx()
    return v


def read_timer_halted(client: ProxyClient) -> int:
    b = read_block(client, VAR_TIMER, VAR_TIMER + 1)
    return u16le(b, 0)


# ---------- dispatch primitives --------------------------------------------


INPUT_CLICK_PENDING_ADDR = 0x1BE2     # romcall.h; resolved by name at startup


def compact_events(events: list, keep: list) -> list:
    """Drop the events whose `keep` flag is False WITHOUT losing their state
    deltas: `obj_changes` (and `obj_base`) of a dropped event are merged
    forward into the next kept one, so expected_obj_tables() still sees every
    recorded change.  Dropping an event outright did lose them -- the Scumm
    Bar door's open-state landed on a dropped object click, the next kept
    event then "expected" the door shut, and the replay failed on a door it
    had just opened correctly."""
    out = []
    pending_changes: dict = {}
    pending_base = None
    for ev, k in zip(events, keep):
        if not k:
            if ev.get("obj_base") and pending_base is None:
                pending_base = ev["obj_base"]
                pending_changes = {}
            pending_changes.update(ev.get("obj_changes") or {})
            continue
        if pending_changes or pending_base is not None:
            ev = dict(ev)
            if pending_base is not None and not ev.get("obj_base"):
                ev["obj_base"] = pending_base
            merged = dict(pending_changes)
            merged.update(ev.get("obj_changes") or {})
            ev["obj_changes"] = merged
            pending_changes, pending_base = {}, None
        out.append(ev)
    return out


def _known_object_ids():
    ids = rs.known_object_ids()
    if ids is None:
        print("[replay] WARNING: object directory unavailable; scene ids are not "
              "sanity-checked", flush=True)
    return ids


def resolve_click_events(events: list) -> list:
    """Fold the recorder's `click` events (every game-area click) into the
    event stream:

      click -> scene(obj != 0)   object click: the commit event carries it
                                 (recorded ego = arrival point before
                                 2026-10-15, the click-time spot after: the
                                 click commits at once and SC_002 walks);
                                 DROP the click
      click -> scene(obj == 0)   empty-space click (every room since
                                 2026-10-15; before, only rooms with their own
                                 verb script): synthesising the click does
                                 both the walk and the commit(0); DROP the
                                 scene event
      click -> anything else     a plain WALK click (recordings before
                                 2026-10-15); KEEP, replayed as a synthesised
                                 click

    Known limit (recordings before 2026-10-15): an object click the player
    cancelled by clicking elsewhere mid-walk looks like a walk click and is
    replayed as one -- the pending sentence then commits on arrival where the
    player had cancelled it.  Later recordings carry the object commit at
    click time and the cancelling click's commit(0) runs SC_004's
    doSentence(STOP), as in the game.
    """
    keep = [True] * len(events)
    # An object id the game's directory does not know is a RECORDING
    # artifact, not a click target: one commit was recorded as obj 57353
    # (0xE009) because the recorder read a torn register line -- a shortcut
    # object commits on the click's own frame, so the click and commit
    # breakpoints fire back to back (the recorder now checks and
    # falls back to the engine's pending_object).  Replaying it had the ego
    # say "I can't reach it" with Var[3] never clearing.  The player's intent
    # was the WALK, which the preceding click event carries: keep that.
    known = _known_object_ids()
    for i, ev in enumerate(events):
        if ev["kind"] == "scene" and ev.get("obj") and known is not None \
                and ev["obj"] not in known:
            prev_click = i >= 1 and events[i - 1]["kind"] == "click"
            print(f"[replay] event {i+1}: scene obj={ev['obj']} is no known object "
                  f"or actor id; " + ("replaying the player's click as a walk"
                                      if prev_click else "dropping it"), flush=True)
            keep[i] = False
            ev["_garbage_obj"] = True
            if prev_click:
                # ... and remember what it committed: when the walk click
                # is lost (an NPC standing on the spot takes the click --
                # the monkey that follows the ego, chain run 12, event 276),
                # the retry commits "walk to <that object>" by id instead.
                events[i - 1]["commit_obj"] = ev["obj"]
    for i, ev in enumerate(events):
        if ev["kind"] != "click":
            continue
        nxt = events[i + 1] if i + 1 < len(events) else None
        if nxt is not None and nxt.get("_garbage_obj"):
            continue                     # the walk stands in for the commit
        # A MISS: the click was made with a sentence awaiting its target
        # ("Give banana to ..."), committed nothing, and the player chose the
        # verb again.  The target was an actor that had moved (the jungle
        # monkey): three such misses are recorded before the banana lands.
        # Replayed at the recorded spot the click can HIT the actor the
        # recording missed, hand the banana over early, and leave the state
        # ahead of every later recorded one (chain run 9, event 307).
        # A miss carries no intent: drop it.
        prev = events[i - 1] if i >= 1 else None
        if (prev is not None and prev["kind"] == "inv" and ev.get("v108")
                and ev.get("v107") == prev.get("v107")
                and nxt is not None and nxt["kind"] in ("verb", "inv")):
            keep[i] = False
            print(f"[replay] event {i+1}: click with the sentence (verb {ev['v107']}, "
                  f"object {ev['v108']}) still awaiting its target, then the verb "
                  f"again: a miss, dropped", flush=True)
            continue
        # A walk click REDIRECTED within a few dozen frames: the player
        # changed their mind mid-walk and the ego never reached the first
        # spot, so the first click is not an intent of its own.  Replayed
        # as recorded, the first walk completes before the gate parks, and
        # on the Melee map it carried the ego through the lookout's
        # proximity trigger into room 38 (clicks 73 frames
        # apart, the recorded ego had moved 3 pixels).  Keep the last one.
        if (nxt is not None and nxt["kind"] == "click" and nxt["room"] == ev["room"]
                and ev.get("frames") is not None and nxt.get("frames") is not None
                and 0 <= ((nxt["frames"] - ev["frames"]) & 0xFFFF) < REDIRECT_FRAMES):
            keep[i] = False
            print(f"[replay] event {i+1}: walk click redirected after "
                  f"{(nxt['frames'] - ev['frames']) & 0xFFFF} frames; keeping the "
                  f"later click only", flush=True)
            continue
        if nxt is not None and nxt["kind"] == "scene":
            if nxt.get("obj"):
                keep[i] = False          # object click: the commit carries it
                # ... but keep WHERE the player clicked: a fast retry unit
                # replays the commit as a real click at this spot.
                nxt["click_vm"] = [ev.get("vmx"), ev.get("vmy")]
                nxt["click_cur"] = ev.get("cur")
                # The commit's own flags can already show its EFFECT: the
                # click on LeChuck at the wedding (part 4, room 35) started a
                # cutscene on the commit's frame, so the scene event reads
                # cut=1, cursor off, verb script 14 -- a state that never
                # precedes the click, and the replayer waited 300 s for it.
                # The click is the player's input moment:
                # its flags are the precondition.
                for fk in ("cut", "ovr", "cursor_on", "userput_on", "verb_script"):
                    if fk in ev:
                        nxt[fk] = ev[fk]
            else:
                keep[i + 1] = False      # empty-space commit: the click does it
                ev["commit_obj"] = 0     # (an actor, when the room then changed)
    return compact_events(events, keep)


def wait_key_consumed(client: ProxyClient, timeout: float = 3.0,
                      poll: float = 0.02) -> bool:
    """Poll until the debug key channel is empty ($C6 == 0): handle_input has
    taken the poked event.  One or two passes, no settle debounce -- the fast
    path for the members INSIDE a timed retry unit."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        client.begin_tx()
        try:
            halt(client)
            n = read_block(client, KBD_KEYNUM, KBD_KEYNUM)[0]
            resume(client)
        finally:
            client.end_tx()
        if n == 0:
            return True
        time.sleep(poll)
    return False


def dispatch_click(client: ProxyClient, ev: dict) -> str:
    """Synthesise a REAL click at the recorded world position: cursor from
    vmx + the live scroll_x (see dispatch_scene), y from the recorded cursor
    (it does not scroll), then the IRQ's click latch.  handle_input routes
    it through the personality's ui_scene_click exactly like a joystick
    press, so the engine's own snap / edge nudge / walk run."""
    cur = ev.get("cur") or [0, 0]
    cx, cy = cur[0], cur[1]
    note = ""
    client.begin_tx()
    try:
        halt(client)
        vmx = ev.get("vmx")
        if vmx is not None:
            sx = u16le(read_block(client, SCROLL_X_ADDR, SCROLL_X_ADDR + 1), 0)
            want = vmx - 2 * sx + 24
            if CURSOR_X_MIN <= want <= CURSOR_X_MAX:
                cx = want
            else:
                # The recorded spot is not on screen at the live camera (the
                # ego came out of the kitchen with the Scumm Bar scrolled the
                # other way).  A click at the raw cursor walked to the wrong
                # place and cost the next commit a 1,500-frame retry;
                # the walk hook takes the WORLD position, so
                # walk there directly (x in engine units = SCUMM x / 2).
                wx, wy = vmx // 2, ev.get("vmy") or cy
                write_bytes(client, KBD_BUF_0, KEY_WALK, wx & 0xff, (wx >> 8) & 0xff, wy & 0xff)
                write_bytes(client, KBD_KEYNUM, 1)
                resume(client)
                ev["_offscreen"] = True      # a walk commits nothing: retry as a click
                return (f"click world=({vmx},{ev.get('vmy')}) off-screen at "
                        f"scroll_x={sx}: walk hook to ({wx},{wy}) instead")
        write_bytes(client, CURSOR_X_ADDR, cx & 0xff, (cx >> 8) & 0xff)
        write_bytes(client, CURSOR_Y_ADDR, cy & 0xff, (cy >> 8) & 0xff)
        write_bytes(client, INPUT_CLICK_PENDING_ADDR, 1)
        resume(client)
    finally:
        client.end_tx()
    return f"click world=({ev.get('vmx')},{ev.get('vmy')}) cursor=({cx},{cy}){note}"


def dispatch_input(client: ProxyClient, ev: dict) -> str:
    """Replay one `input` event (game.json replay.event_model "input"): the
    recorded cursor, then the '^' key with the recorded (area, code, mode).
    The engine hands exactly those to ui_send_scumm_input, so the game's own
    input script decides what they mean -- a distaff note, a key, a scene
    click (whose position the script reads from the mouse globals, which
    handle_input refreshes from the cursor before the key hooks run)."""
    cur = ev.get("cur") or [None, None]
    cx, cy = cur[0], cur[1]
    area, code, mode = int(ev["area"]), int(ev["code"]), int(ev["mode"] or 0)
    aimed = ""
    client.begin_tx()
    try:
        halt(client)
        if (cx is not None and cy is not None and ev.get("vmx") is not None
                and ev.get("vmy") is not None
                and area in (rs.replay_facts().get("world_click_areas") or [])):
            # A scene click means a ROOM position (the game reads the mouse
            # globals), and the camera is not part of a state anchor: after a
            # restore it follows the ego from where the anchor put it, so the
            # recorded screen position can name another spot.  MI2 part 1:
            # the first click, at the cartographer's door
            # (room x 244), landed at room x 348 and the replay never left
            # room 7.  Aim at the recorded room position through the LIVE
            # camera: the mouse globals are the cursor plus the camera offset
            # (handle_input refreshes them from the cursor every pass).
            lc = read_block(client, CURSOR_X_ADDR, CURSOR_X_ADDR + 3)
            lm = read_block(client, VAR_VMX, VAR_VMX + 1) + read_block(client, VAR_VMY, VAR_VMY + 1)
            gx, gy = lc[0] | (lc[1] << 8), lc[2] | (lc[3] << 8)
            if CPATH_LIVE is not None:
                # The globals were refreshed from the cursor the game saw on
                # its last pass, not from the one in RAM now: run_path pokes
                # the recorded mouse path one pass at a time, so right before
                # a click the cursor has just moved.  The ring's newest entry
                # is that cursor.  Measured against the live one, Loom's
                # Unmaking click on the Loom (room 66) aimed 22 px off, the
                # distance of the last path step, and the ending never
                # started.
                cnt = u16le(read_block(client, CPATH_LIVE[0], CPATH_LIVE[0] + 1), 0)
                if cnt:
                    i = ((cnt - 1) & 0xFFFF) % CPATH_LIVE[2]
                    e = read_block(client, CPATH_LIVE[1] + 5 * i, CPATH_LIVE[1] + 5 * i + 4)
                    gx, gy = e[2] | (e[3] << 8), e[4]
            ox = (lm[0] | (lm[1] << 8)) - gx
            oy = (lm[2] | (lm[3] << 8)) - gy
            nx, ny = ev["vmx"] - ox, ev["vmy"] - oy
            # The globals are refreshed from the cursor once a pass; right
            # after a room load they still hold the old room's values (MI2
            # inn 13->12: offset -20 for a recorded 50, and the exit click
            # landed off the door).  The view never scrolls vertically, so a
            # live y offset that disagrees with the recorded one means the
            # globals are stale: keep the recorded cursor then.
            if oy != ev["vmy"] - cy:
                nx, ny = cx, cy
            # The live camera can lag the recorded one (Loom room 24: the
            # fence climb leaves Bobbin left of the view): the room spot is
            # then off screen, and a negative cursor wraps to the far right.
            # A player can only click the screen edge nearest the spot
            # (cursor x is in sprite coordinates: the screen is 24..343).
            nx = max(24, min(343, nx))
            if (nx, ny) != (cx, cy):
                aimed = f" aimed=({nx},{ny}) for room ({ev['vmx']},{ev['vmy']})"
                cx, cy = nx, ny
        if cx is not None and cy is not None:
            write_bytes(client, CURSOR_X_ADDR, cx & 0xff, (cx >> 8) & 0xff)
            write_bytes(client, CURSOR_Y_ADDR, cy & 0xff, (cy >> 8) & 0xff)
        write_bytes(client, KBD_BUF_0, KEY_INPUT, area & 0xff, code & 0xff,
                    (code >> 8) & 0xff, mode & 0xff)
        write_bytes(client, KBD_KEYNUM, 1)
        resume(client)
    finally:
        client.end_tx()
    return f"area={area} code={code} mode={mode} cursor=({cx},{cy}){aimed}"


def dispatch_verb(client: ProxyClient, verb: int) -> None:
    if not (1 <= verb <= 12):
        raise ValueError(f"verb id must be 1..12, got {verb}")
    client.begin_tx()
    try:
        halt(client)
        write_bytes(client, KBD_BUF_0, KEY_VERB, verb)   # $0277,$0278
        write_bytes(client, KBD_KEYNUM, 1)
        resume(client)
    finally:
        client.end_tx()


def dispatch_inv(client: ProxyClient, ev: dict) -> str:
    """Reproduce an inventory-slot click via the '#' debug hook (KEY_INV →
    ui_debug_inv_click → ui_commit_inv_click). This runs the real SC_004/SC_008
    sentence state machine, setting Var[108]/Var[110] (the USE_WITH awaiting-
    target sentinel) authentically — which is exactly what an inventory→scene
    combine needs and what poking the sentence vars couldn't reproduce.

    Re-resolves the visible-window row by scanning the live inv window
    (Var[134..139]) for the recorded obj, so a different scroll offset or
    inventory order doesn't click the wrong item.  If the item is in the
    inventory but NOT in the window, the recording scrolled the panel between
    two clicks (the arrows are not recorded): scroll the live window to it the
    way an arrow click would have -- set SC_009's scroll Var[118], write the
    window it would lay out into Var[134..139] (the engine may be parked by
    the step gate), and raise VM_INV_DIRTY so the engine reruns the inventory
    script on resume, which redraws the panel and the inventory verbs.  The
    recorded row is kept when the offset allows it.  Falls back to the recorded slot only when the
    item is not in the live inventory at all (that is a real divergence the
    yardstick will report).  Returns a note for the log ("" when nothing
    special happened)."""
    slot = ev["slot"]
    obj = ev.get("obj")
    note = ""
    client.begin_tx()
    try:
        halt(client)
        if obj:
            raw = read_block(client, VAR_134, VAR_134 + 2 * VISIBLE_INV - 1)
            window = [raw[2 * i] | (raw[2 * i + 1] << 8) for i in range(VISIBLE_INV)]
            if obj in window:
                slot = window.index(obj)
            elif INV_COUNT_ADDR and INVENTORY_ADDR:
                count = read_block(client, INV_COUNT_ADDR, INV_COUNT_ADDR)[0]
                items = (list(read_block(client, INVENTORY_ADDR,
                                         INVENTORY_ADDR + count - 1))
                         if count else [])
                if obj in items:
                    idx = items.index(obj)
                    max_scroll = max(0, count - VISIBLE_INV)
                    want = idx - slot                 # keep the recorded row
                    if not (0 <= want <= max_scroll and 0 <= idx - want < VISIBLE_INV):
                        want = min(idx, max_scroll)
                    # Write the window as SC_009 would lay it out: the click
                    # commit reads Var[134+row] at once, and under
                    # --step-gate the engine is parked, so it cannot rerun
                    # the script before the click.  VM_INV_DIRTY makes it
                    # rerun SC_009 on resume (same Var[118], same list: the
                    # same window), which redraws the panel and the verbs.
                    write_bytes(client, VAR_INV_SCROLL, want, 0)
                    mirror = []
                    for i in range(VISIBLE_INV):
                        mirror += [items[want + i] if want + i < count else 0, 0]
                    write_bytes(client, VAR_134, *mirror)
                    write_bytes(client, VM_INV_DIRTY, 1)
                    slot = idx - want
                    note = f" (scrolled inventory to offset {want})"
                else:
                    note = " (item not in the live inventory; recorded slot used)"
            else:
                note = " (item not visible and inv symbols unresolved; recorded slot used)"
        write_bytes(client, KBD_BUF_0, KEY_INV, slot)   # $0277='#', $0278=row
        write_bytes(client, KBD_KEYNUM, 1)
        resume(client)
    finally:
        client.end_tx()
    return note


def _read_actor(client: ProxyClient):
    """Return the ego (x, y) — read via the 'ram' bank (under cart shadow)."""
    client.begin_tx()
    try:
        halt(client)
        x = u16le(read_block(client, ACTOR_X_ADDR, ACTOR_X_ADDR + 1), 0)
        y = u16le(read_block(client, ACTOR_Y_ADDR, ACTOR_Y_ADDR + 1), 0)
        resume(client)
    finally:
        client.end_tx()
    return x, y


def wait_walk_done(client: ProxyClient, timeout: float = 15.0, poll: float = 0.05):
    """Poll until the ego stops moving (position stable across two reads), or
    timeout. Returns the final (x, y)."""
    deadline = time.time() + timeout
    prev, stable = None, 0
    while time.time() < deadline:
        pos = _read_actor(client)
        if pos == prev:
            stable += 1
            if stable >= 2:
                return pos
        else:
            prev, stable = pos, 0
        time.sleep(poll)
    return prev


def dispatch_scene(client: ProxyClient, ev: dict, step=None,
                   commit_grace: Optional[int] = None, walk: bool = True) -> None:
    """Reproduce a scene click. The real click first walks the ego to a
    reachable approach point (rom_walk_start snaps to a reachable box) and only
    commits the sentence on arrival; the bare debug commit skips that, so
    walkActorToObject to an exit's exact walk point can fail ("I can't reach
    that") from the room's entry spawn. So: walk the ego to the recorded ego
    position (where the original click committed — a reachable, object-adjacent
    spot) via the snap-aware '*' hook, wait for arrival, THEN commit.

    Then restore the pre-click Var[107..110] and fire @ (branching on v110 to
    place obj into Var[108]/Var[109], mirroring ui_commit_scene_click)."""
    ego = ev.get("ego")
    if walk and ego and ego[0] < 0x8000:   # skip not-yet-placed ego (-100 = $FF9C)
        dispatch_walk(client, ego[0], ego[1])
        wait_walk_done(client)
        # Re-park before committing.  The walk needs a running machine, but the
        # COMMIT does not, and leaving it on a running machine is what made a
        # step-gated replay nondeterministic: _dispatch_step_gated releases the
        # gate before firing a scene event, so the halt below landed on
        # whichever main-loop pass the socket happened to reach, and the commit
        # key was consumed on a wall-clock-chosen frame.  Everything downstream
        # inherits that.
        #
        # The gate is still armed from that release and the walk reloads its
        # debounce (dbg_step_settled is false while walk_active), so once the
        # ego arrives the engine parks itself again -- at a pass that
        # tools/emulator/park_probe.py measures as deterministic (12/12 identical).
        # Committing from there puts the click on that pass instead.
        #
        # Do NOT shorten the debounce for this park.  It looks like it should
        # help -- --step-grace is 30 frames, so the commit lands ~30 passes
        # later than the recording's click did, and the 30 is documented as
        # anti-swallow protection for an INJECTED event, which is not what is
        # happening here.  Measured, 3 runs per value, one build, one anchor:
        #
        #   no re-park (control)        agreed prefix  1/10   pairwise 1,3,1
        #   re-park, gate's own 30      agreed prefix  8/11   pairwise 9,9,10
        #   re-park, commit-grace 8     agreed prefix  1/11   pairwise 1,2,1
        #   re-park, commit-grace 2     agreed prefix  1/11   pairwise 3,1,1
        #
        # A short debounce throws the whole gain away, and the reason is the
        # point of the debounce that the anti-swallow story misses: parking
        # requires `grace` CONSECUTIVE idle frames, so it happens at a moment
        # the GAME chooses.  Shorten it and the park can fire in the first gap
        # after wait_walk_done's socket poll happened to see walk_active==0 --
        # i.e. the park point goes back to being observer-determined, which is
        # exactly the thing being fixed.  The long debounce absorbs that
        # jitter.  So: re-arm only if a caller explicitly asks for it
        # (--commit-grace), and otherwise wait for the park the scene release
        # already armed.
        if step is not None:
            if FAST_COMMIT and step.frame_indexed:
                # Frame-indexed run: the settle debounce above buys
                # determinism at 30 idle passes per pre-walk, and a
                # pass-counted timer (SC_065's mug) does not care about
                # determinism -- the kitchen-to-jail stretch spent 403
                # passes where the player spent 273, mostly in these
                # parks (run 37).  Park one pass on.
                step.arm_at(step.read_loop() + 1)
            elif commit_grace is not None:
                step.arm(grace=commit_grace)
            if not step.wait_parked(timeout=30.0):
                print("[replay]   NOTE: gate did not re-park after the walk; "
                      "committing on a running machine (not reproducible)",
                      flush=True)

    v107 = ev["v107"]
    v108 = ev["v108"]
    v109 = ev["v109"]
    v110 = ev["v110"]
    obj  = ev["obj"]
    if v110 != 0:
        v109 = obj
    else:
        v108 = obj

    cur = ev.get("cur")
    client.begin_tx()
    try:
        halt(client)
        # Restore the click position so handle_input's per-tick recompute of
        # VAR_VIRT_MOUSE_X/Y (read by position-gated verb scripts) matches the
        # recording. The '@' hook runs after that recompute in the same tick.
        #
        # The cursor is a SCREEN position, and game.c computes
        #   VAR_VIRT_MOUSE_X = (cursor_x - 24) + 2*scroll_x
        # so in a scrolling room the same world spot has a different cursor_x
        # at every camera position.  Restoring the recorded cursor verbatim
        # therefore puts the world position wherever the live camera happens to
        # put it: room 28's curtain (obj 334) was clicked at cur=343 with
        # scroll_x=0 and at cur=24 with scroll_x=160, both world x 319-320.
        # So derive the cursor from the recorded WORLD position (vmx) and the
        # LIVE scroll_x instead, and only fall back to the raw cursor for
        # recordings made before vmx was captured.
        if cur:
            cx, cy = cur[0], cur[1]
            vmx = ev.get("vmx")
            if vmx is not None:
                sx = u16le(read_block(client, SCROLL_X_ADDR,
                                      SCROLL_X_ADDR + 1), 0)
                want = vmx - 2 * sx + 24
                if CURSOR_X_MIN <= want <= CURSOR_X_MAX:
                    cx = want
                else:
                    # The recorded world spot is off-screen at this camera
                    # position; clamping would click somewhere else entirely,
                    # so keep the recorded cursor and say so.
                    print(f"[replay]   NOTE: world x={vmx} is off-screen at "
                          f"scroll_x={sx} (cursor would be {want}); using the "
                          f"recorded cursor {cur[0]}", flush=True)
            write_bytes(client, CURSOR_X_ADDR, cx & 0xff, (cx >> 8) & 0xff)
            write_bytes(client, CURSOR_Y_ADDR, cy & 0xff, (cy >> 8) & 0xff)
        write_bytes(client, VAR_107, v107 & 0xff, (v107 >> 8) & 0xff)
        write_bytes(client, VAR_108, v108 & 0xff, (v108 >> 8) & 0xff)
        write_bytes(client, VAR_109, v109 & 0xff, (v109 >> 8) & 0xff)
        write_bytes(client, VAR_110, v110 & 0xff, (v110 >> 8) & 0xff)
        write_bytes(client, KBD_BUF_0, KEY_SCENE)
        write_bytes(client, KBD_KEYNUM, 1)
        resume(client)
    finally:
        client.end_tx()


def remap_dialogue_msg_ids(chunk: list, path: str) -> None:
    """Translate a recording's dialogue message ids to the CURRENT conversion.

    A dialogue event names the chosen line by its converted message id, which
    is the converter's numbering of the room's message table, not the game's:
    any converter change that adds or drops a message renumbers everything
    after it.  Room 053 lost its two "Hypnotize" messages when verb 60 became
    an inline label (2026-10-19), every later id moved down by two, and the
    sheriff's "I was just going to borrow it!" (recorded 37) became 35 -- the
    replay waited for 37, now "The pirate leaders told me to do it!", which
    the menu rightly did not offer.

    The recording's .state.json names the commit it was made on; the room's
    scripts.json at that commit gives each recorded id its text, and the
    current table gives the text its id (the k-th occurrence of a repeated
    text maps to the k-th).  An event is rewritten only when every id of its
    menu translates; a room whose table is unchanged is left alone.

    A recording whose ids were patched to a later numbering says so with
    `msg_ids_head` (the commit whose tables its ids use), which wins over
    `git_head` — without it the patched ids would be translated twice.
    The old tables come from git.  From a plain copy of the tree (a
    git-archive scratch build) the copy's own `git show` fails, so the lookup
    falls back to the checkout named by $SCUMM64_REPO; with neither, a warning
    says the ids were NOT translated (that silent skip cost the part-1 chain
    its event 109 from 2026-10-30 to 2026-11-09).  Recordings whose ids are
    already patched (`msg_ids_head`) only need it after a later renumbering."""
    import glob
    import subprocess
    try:
        anchor = json.load(open(re.sub(r"\.jsonl$", ".state.json", path)))
        head = anchor.get("msg_ids_head") or anchor.get("git_head")
    except (OSError, ValueError):
        return
    if not head:
        return
    from game_paths import GamePaths
    rooms_dir = str(GamePaths().rooms)
    tree = str(ROOT)
    repo = tree
    if subprocess.run(["git", "-C", tree, "rev-parse", "--git-dir"],
                      capture_output=True).returncode != 0:
        repo = os.environ.get("SCUMM64_REPO", os.environ.get("MI64_REPO")) or ""
    git_failed = []
    tables = {}

    def ids_by_text(msgs):
        out, seen = {}, {}
        for i, t in enumerate(msgs):
            k = seen.get(t, 0)
            seen[t] = k + 1
            out[(t, k)] = i
        return out

    def table(room):
        if room in tables:
            return tables[room]
        tables[room] = None
        hits = glob.glob(os.path.join(rooms_dir, f"room_{room:03d}_*", "scripts.json"))
        if len(hits) != 1:
            return None
        rel = os.path.relpath(hits[0], tree)
        try:
            new = json.load(open(hits[0])).get("messages") or []
        except (OSError, ValueError):
            return None
        try:
            if not repo:
                raise OSError("no git checkout")
            old = json.loads(subprocess.run(
                ["git", "-C", repo, "show", f"{head}:{rel}"], capture_output=True,
                check=True).stdout).get("messages") or []
        except (OSError, ValueError, subprocess.CalledProcessError):
            git_failed.append(room)
            return None
        if old == new:
            return None
        occ, seen = [], {}
        for t in old:
            k = seen.get(t, 0)
            seen[t] = k + 1
            occ.append((t, k))
        new_ids = ids_by_text(new)
        tables[room] = {i: new_ids.get(key) for i, key in enumerate(occ)}
        return tables[room]

    fixed = 0
    for ev in chunk:
        if ev.get("kind") != "dialogue" or not isinstance(ev.get("room"), int):
            continue
        mid = ev.get("msg_id")
        if mid is None or mid in DLG_MSG_SENTINELS:
            continue
        m = table(ev["room"])
        if not m:
            continue
        ids = [x for x in ev.get("dlg_msg_ids") or [] if x not in DLG_MSG_SENTINELS]
        if any(m.get(x) is None for x in ids + [mid]):
            continue
        if m[mid] == mid and all(m[x] == x for x in ids):
            continue
        ev["msg_id"] = m[mid]
        if ev.get("dlg_msg_ids"):
            ev["dlg_msg_ids"] = [x if x in DLG_MSG_SENTINELS else m[x]
                                 for x in ev["dlg_msg_ids"]]
        fixed += 1
    if fixed:
        print(f"[replay] {os.path.basename(path)}: {fixed} dialogue event(s) re-numbered "
              f"to the current message tables (recorded on {head})", flush=True)
    if git_failed:
        print(f"[replay] WARNING {os.path.basename(path)}: dialogue ids NOT translated "
              f"for room(s) {sorted(set(git_failed))}: no {head} tables "
              f"({'git show failed in ' + repo if repo else 'not a git checkout; set SCUMM64_REPO'}). "
              f"A renumbered menu will then look like a different branch.", flush=True)


def dispatch_dialogue(client: ProxyClient, ev: dict) -> None:
    """Fire a recorded dialogue-option selection via the '%' debug hook.
    Pokes the option index to $0278 and '%' to $0277 (the engine then calls
    ui_commit_dialogue_choice(idx), which reads verb_id/msg_id from the LIVE
    dlg tables — exactly as a real click would).

    Before firing, read the live dlg-state block and compare it to what was
    recorded.  A mismatch means the conversation hasn't reached the same state
    at this point in the replay (timing drift / different branch), which would
    otherwise commit silently against the wrong option set."""
    idx = ev["dlg_index"]
    rec_verb = ev.get("verb")
    rec_msg = ev.get("msg_id")
    client.begin_tx()
    try:
        halt(client)
        dlg = read_block(client, DLG_STATE_LO, DLG_STATE_HI)
        live_count = dlg[1]
        live_msgs = list(dlg[8:8 + min(live_count, 6)])
        # Select the recorded LINE, wherever the live menu lists it: a menu
        # built from state (the insult fight's learned insults) orders its
        # options differently from one run to the next.
        # ...but only when the live menu holds the recorded menu's lines.
        # Another input of the game (a translation, plan_vanilla_and_recipes
        # M8) numbers its messages differently (MI1 IT room 35: every id
        # +1), so a recorded id can name a DIFFERENT line there; the option
        # position is what carries over then.
        rec_menu = [m for m in (ev.get("dlg_msg_ids") or []) if m not in DLG_MSG_SENTINELS]
        live_menu = [m for m in live_msgs if m not in DLG_MSG_SENTINELS]
        renumbered = menu_renumbered(ev, dlg)
        if renumbered and rec_msg in live_msgs and live_msgs.index(rec_msg) != idx:
            print(f"[replay]   dialogue: live menu {live_menu} is not the recorded "
                  f"{rec_menu} (another input's numbering?); keeping option {idx}",
                  flush=True)
        if renumbered:
            pass
        elif rec_msg is not None and rec_msg not in DLG_MSG_SENTINELS and rec_msg in live_msgs:
            at = live_msgs.index(rec_msg)
            if at != idx:
                print(f"[replay]   dialogue: msg {rec_msg} is option {at} here "
                      f"(recorded {idx}); selecting it", flush=True)
                idx = at
        elif rec_msg is not None and rec_msg not in DLG_MSG_SENTINELS and live_count:
            print(f"[replay]   WARN dialogue: recorded msg {rec_msg} not in the live "
                  f"menu {live_msgs}; firing idx={idx}", flush=True)
        live_verb = dlg[2 + idx] if idx < 6 else None
        if live_count == 0:
            print(f"[replay]   WARN dialogue: live dlg_count=0 — options not "
                  f"shown yet? firing idx={idx} anyway (engine will drop if "
                  f"idx>=count)", flush=True)
        elif rec_verb is not None and live_verb != rec_verb:
            print(f"[replay]   WARN dialogue: idx={idx} live verb_id={live_verb} "
                  f"!= recorded {rec_verb} (table drift; choice may differ)",
                  flush=True)
        write_bytes(client, KBD_BUF_0, KEY_DLG, idx)   # $0277='%', $0278=idx
        write_bytes(client, KBD_KEYNUM, 1)
        resume(client)
    finally:
        client.end_tx()


def dispatch_skip(client: ProxyClient) -> None:
    """Fire a cutscene skip via the '&' debug hook (engine sets
    vm_skip_requested iff a cutscene+override is active — same guard as the
    real SPACE skip, so this is a no-op outside a skippable cutscene)."""
    client.begin_tx()
    try:
        halt(client)
        write_bytes(client, KBD_BUF_0, KEY_SKIP)   # $0277='&'
        write_bytes(client, KBD_KEYNUM, 1)
        resume(client)
    finally:
        client.end_tx()


NPC_SLOT_ACTOR_ADDR = 0x02D8   # romcall.h NPC_SLOT0_ACTOR, +1 = slot 1
NPC_SLOT_POS_ADDR = 0x0C00     # scene_click.h npc1_x: {x lo, x hi, y lo, y hi}, slot 1 at +4
NPC_SLOT_WALK_ADDR = 0x02D6    # romcall.h VM_NPC0_WALK_ACTIVE, +1 = slot 1


ACTOR_ROOM_ADDR = 0xCEE6         # romcall.h actor room table: 16 B, room per actor id


def _actor_room_x(client: ProxyClient, actor: int) -> tuple:
    """(room, SCUMM x or None) of `actor`: its room from the actor room
    table, its x from the NPC sprite slot it is bound to (None when it has
    no slot or the slot is parked)."""
    client.begin_tx()
    try:
        halt(client)
        room = read_block(client, ACTOR_ROOM_ADDR + actor, ACTOR_ROOM_ADDR + actor)[0]
        ids = read_block(client, NPC_SLOT_ACTOR_ADDR, NPC_SLOT_ACTOR_ADDR + 1)
        pos = read_block(client, NPC_SLOT_POS_ADDR, NPC_SLOT_POS_ADDR + 7)
        resume(client)
    finally:
        client.end_tx()
    for sl in range(2):
        if ids[sl] == actor:
            x = u16le(pos, 4 * sl)
            return room, (2 * x if x <= 511 else None)
    return room, None


def _npc_live_positions(client: ProxyClient) -> list:
    """(actor id, x, y) of every NPC the engine shows in the room: the two
    sprite slots' actor ids and live positions, engine units (x = SCUMM x/2,
    like the recorded ego).  A parked slot (-100,-100) or an empty one is
    left out."""
    client.begin_tx()
    try:
        halt(client)
        ids = read_block(client, NPC_SLOT_ACTOR_ADDR, NPC_SLOT_ACTOR_ADDR + 1)
        pos = read_block(client, NPC_SLOT_POS_ADDR, NPC_SLOT_POS_ADDR + 7)
        wlk = read_block(client, NPC_SLOT_WALK_ADDR, NPC_SLOT_WALK_ADDR + 1)
        resume(client)
    finally:
        client.end_tx()
    out, slots = [], []
    for sl in range(2):
        a, x, y = ids[sl], u16le(pos, 4 * sl), u16le(pos, 4 * sl + 2)
        if a in (0, 0xFF):
            continue
        slots.append((a, x, y, wlk[sl]))
        if x > 511 or y > 199 or wlk[sl]:
            continue       # off-screen (parked), or still walking in
        out.append((a, x, y))
    return out, slots


def _click_on_screen(client: ProxyClient, vmx: int) -> bool:
    """Would a click at SCUMM world x `vmx` land on screen at the live
    camera?  (The off-screen fallback of dispatch_click is a plain walk,
    which commits nothing.)"""
    client.begin_tx()
    try:
        halt(client)
        sx = u16le(read_block(client, SCROLL_X_ADDR, SCROLL_X_ADDR + 1), 0)
        resume(client)
    finally:
        client.end_tx()
    return CURSOR_X_MIN <= vmx - 2 * sx + 24 <= CURSOR_X_MAX


def dispatch_walk(client: ProxyClient, x: int, y: int) -> None:
    """Walk the ego to (x,y) via the '*' debug hook — starts a real C-side
    walk. Used to reproduce a proximity-intercepted room load: re-walk the ego
    into the trigger zone so the poller fires the load mid-walk (the original
    click never committed, so there's no scene event to replay)."""
    client.begin_tx()
    try:
        halt(client)
        # $0277='*', $0278 x_lo, $0279 x_hi, $027A y, then count=1.
        write_bytes(client, KBD_BUF_0, KEY_WALK, x & 0xff, (x >> 8) & 0xff, y & 0xff)
        write_bytes(client, KBD_KEYNUM, 1)
        resume(client)
    finally:
        client.end_tx()


# ---------- timing ---------------------------------------------------------


def wait_for_tick_advance(client: ProxyClient, since: int, delta: int,
                          timeout: float = 30.0, poll: float = 0.05) -> Optional[int]:
    """Poll music_timer until it has advanced by at least `delta` from `since`,
    or until `timeout` seconds elapse.  Returns the latest timer value, or
    None on timeout."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        client.begin_tx()
        try:
            halt(client)
            cur = read_timer_halted(client)
            resume(client)
        finally:
            client.end_tx()
        if ((cur - since) & 0xffff) >= delta:
            return cur
        time.sleep(poll)
    return None


def wait_for_target_timer(client: ProxyClient, target: int,
                          timeout: float = 120.0, poll: float = 0.02) -> Optional[int]:
    """Poll music_timer until ((cur - target) & 0xFFFF) is small AND non-negative
    in mod-65536 sense — i.e. we've reached or just passed `target`.  Returns
    the live timer at exit, or None on timeout.  If already past target on
    entry, returns immediately."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        client.begin_tx()
        try:
            halt(client)
            cur = read_timer_halted(client)
            resume(client)
        finally:
            client.end_tx()
        # mod-65536 distance from cur to target; if "behind" target by more
        # than half the range, treat as already past (handles wraparound).
        delta = (target - cur) & 0xFFFF
        if delta == 0 or delta > 0x8000:
            return cur
        time.sleep(poll)
    return None


def wait_for_boot(client: ProxyClient, timeout: float = 60.0,
                  required_advance: int = 5, loop_addr: int = 0) -> Optional[int]:
    """Wait until the main loop is running.  Prefers `_perf_loop_count`: the
    music timer (Var[14]) is FROZEN on current builds (handoff_replay_
    recorder_ring.md, traps), so the timer form below times out every time."""
    if loop_addr:
        def rd():
            client.begin_tx()
            try:
                halt(client)
                v = u16le(read_block(client, loop_addr, loop_addr + 1), 0)
                resume(client)
            finally:
                client.end_tx()
            return v
        t0 = rd()
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(0.5)
            cur = rd()
            if ((cur - t0) & 0xFFFF) >= required_advance:
                return cur
        return None
    client.begin_tx()
    try:
        halt(client)
        t0 = read_timer_halted(client)
        resume(client)
    finally:
        client.end_tx()
    return wait_for_tick_advance(client, t0, required_advance, timeout=timeout)


# ---------- warp -----------------------------------------------------------


def set_warp(client: ProxyClient, on: bool) -> None:
    """VICE 3.10 text monitor: `warp on|off|toggle` (no numeric form).
    Source of truth: vice-3.10/src/monitor/mon_command.c:315-320."""
    client.begin_tx()
    try:
        halt(client)
        client.cmd_collect(f"warp {'on' if on else 'off'}",
                           prompts=1, timeout=2.0)
        resume(client)
    finally:
        client.end_tx()


# ---------- boot / cutscene-skip setup phase -------------------------------


def set_bank_ram(client: ProxyClient) -> None:
    """Select the monitor's 'ram' bank so reads of $4000-$BFFF return the
    underlying RAM rather than cart ROM when the cart is mapped in. The
    player only ever reads RAM/low-RAM (timer, dlg tables, flags, room), so
    leaving it on 'ram' for the whole session is safe. Mirrors
    vice_drive.py._select_bank_for; needed for current_room ($BEDF)."""
    client.begin_tx()
    try:
        halt(client)
        client.cmd_collect("bank ram", prompts=1, timeout=2.0)
        resume(client)
    finally:
        client.end_tx()


def skip_to_interactive(client: ProxyClient, target_room: int, room_addr: int,
                        timeout: float = 60.0, poll: float = 0.25) -> Optional[int]:
    """Drive the game to interactive gameplay in `target_room` before any
    events are dispatched. Polls the cutscene flag ($CFA5) + current_room
    ($BEDF); whenever a cutscene is active it fires the '&' skip hook. This
    clears the intro (and any chained cutscenes) deterministically instead of
    depending on a recorded, human-timed SPACE press.

    Returns the room once interactive there, or None on timeout (caller
    proceeds anyway — the recorded scene events will still drive navigation)."""
    deadline = time.time() + timeout
    fired = 0
    while time.time() < deadline:
        client.begin_tx()
        try:
            halt(client)
            cut  = read_block(client, VM_CUTSCENE_ACTIVE, VM_CUTSCENE_ACTIVE)[0]
            room = read_block(client, room_addr, room_addr)[0]
            resume(client)
        finally:
            client.end_tx()
        if room == target_room and not cut:
            print(f"[replay] interactive in room {room} (skipped {fired} cutscene(s))", flush=True)
            return room
        if cut:
            dispatch_skip(client)
            fired += 1
        time.sleep(poll)
    print(f"[replay] WARNING: didn't reach interactive room {target_room} in "
          f"{timeout:.0f}s (fired {fired} skips); dispatching anyway", flush=True)
    return None


# ---------- state-gated dispatch -------------------------------------------


def _read_state(client: ProxyClient, room_addr: int, want_dlg: bool):
    """One halted read of (room, cutscene flag, [dlg block])."""
    client.begin_tx()
    try:
        halt(client)
        room = read_block(client, room_addr, room_addr)[0]
        cut  = read_block(client, VM_CUTSCENE_ACTIVE, VM_CUTSCENE_ACTIVE)[0]
        dlg  = read_block(client, DLG_STATE_LO, DLG_STATE_HI) if want_dlg else None
        resume(client)
    finally:
        client.end_tx()
    return room, cut, dlg


def wait_precondition(client: ProxyClient, ev: dict, room_addr: int,
                      timeout: float = 30.0, poll: float = 0.1):
    """Wait until the game state matches what `ev` was recorded under, firing
    the skip hook whenever a cutscene blocks input. Returns (ok, room, cut)."""
    kind = ev["kind"]
    is_dlg = (kind == "dialogue")
    deadline = time.time() + timeout
    room, cut = -1, -1
    fired = 0
    while time.time() < deadline:
        room, cut, dlg = _read_state(client, room_addr, is_dlg)
        if is_dlg:
            want = ev.get("dlg_choice_ids", [])
            n = len(want)
            ready = (room == ev["room"] and dlg[1] > 0
                     and list(dlg[2:2 + n]) == want)
        else:
            # interactive, unless this event was itself recorded in a cutscene
            ready = room == ev["room"] and (not cut or ev.get("cut"))
        if ready:
            return True, room, cut
        if cut and not ev.get("cut"):     # a cutscene is blocking input
            dispatch_skip(client)
            fired += 1
        time.sleep(poll)
    return False, room, cut


def wait_speech_done(client: ProxyClient, settle: float = 0.5,
                     timeout: float = 30.0, poll: float = 0.05) -> bool:
    """Wait until no message/speech (VAR_HAVE_MSG, $CC26) has been active for
    `settle` seconds — riding over the brief gaps between consecutive lines, so
    we don't fire the next event mid-conversation. Returns True once settled,
    False on timeout. Assumes speech may be active at entry, so it always waits
    at least `settle`."""
    deadline = time.time() + timeout
    last_active = time.time()
    while time.time() < deadline:
        client.begin_tx()
        try:
            halt(client)
            msg = read_block(client, VAR_HAVE_MSG, VAR_HAVE_MSG)[0]
            resume(client)
        finally:
            client.end_tx()
        now = time.time()
        if msg:
            last_active = now
        elif now - last_active >= settle:
            return True
        time.sleep(poll)
    return False


def verify_post(client: ProxyClient, ev: dict, timeout: float = 5.0,
                poll: float = 0.1) -> bool:
    """After firing, confirm the expected observable effect (verb sets Var[181];
    dialogue clears dlg_mode; scene has no universal post-state), THEN let any
    resulting speech play out before the next event fires — otherwise the next
    event (e.g. a walk-away) lands mid-conversation."""
    kind = ev["kind"]
    ok = True
    if kind in ("verb", "dialogue"):
        ok = False
        deadline = time.time() + timeout
        while time.time() < deadline:
            client.begin_tx()
            try:
                halt(client)
                if kind == "verb":
                    val = u16le(read_block(client, VAR_181, VAR_181 + 1), 0)
                else:  # dialogue
                    val = read_block(client, DLG_MODE, DLG_MODE)[0]
                resume(client)
            finally:
                client.end_tx()
            if (kind == "verb" and val == ev["verb"]) or \
               (kind == "dialogue" and val == 0):   # dlg_mode cleared
                ok = True
                break
            time.sleep(poll)
    # Let the ego/NPC finish speaking (the selected dialogue line, a look-at
    # description, etc.) before advancing — mirrors the human pause in the
    # recording. Cheap no-op for events that produce no speech.
    wait_speech_done(client)
    return ok


def fire_event(client: ProxyClient, ev: dict, step=None,
               commit_grace: Optional[int] = None, walk: bool = True) -> Optional[str]:
    """Dispatch one event; return a human-readable detail string (or None for
    an unknown kind)."""
    kind = ev["kind"]
    if kind == "verb":
        dispatch_verb(client, ev["verb"])
        return f"verb={ev['verb']}"
    if kind == "inv":
        note = dispatch_inv(client, ev)
        return f"inv slot={ev['slot']} obj={ev.get('obj')}{note}"
    if kind == "scene":
        dispatch_scene(client, ev, step, commit_grace, walk=walk)
        return (f"obj={ev['obj']} v107={ev['v107']} v110={ev['v110']}"
                + ("" if walk else " (no pre-walk: ego already there)"))
    if kind == "dialogue":
        dispatch_dialogue(client, ev)
        return f"dlg_index={ev['dlg_index']} verb={ev.get('verb')} msg={ev.get('msg_id')}"
    if kind == "room":
        ex, ey = ev["ego"]
        dispatch_walk(client, ex, ey)
        return f"walk→({ex},{ey}) expect room {ev['room']} (from {ev.get('from')})"
    if kind == "click":
        return dispatch_click(client, ev)
    if kind == "input":
        return dispatch_input(client, ev)
    return None


# ---------- harness: launch, anchor restore -------------------------------

KEEP_LAUNCHED = False        # --keep: do not kill the launched VICE/proxy at exit
VICE_DEFAULT = (os.environ.get("VICE") or shutil.which("x64sc") or "x64sc")
# The active game's first cart ($SCUMM64_GAME, as every tool resolves it).
CRT_DEFAULT = os.path.join(str(ROOT),
                           "build", os.environ.get("SCUMM64_GAME", os.environ.get("MI64_GAME")) or "mi1-ega", "cart1.crt")
LAUNCH_PORTS = (7111, 7112)        # VICE monitor, proxy (park_probe uses 7101/2)


def free_launch_ports():
    """(monitor, proxy) starting at LAUNCH_PORTS, stepping by 10 past any pair
    in use -- a --keep session, or another replay, may still hold the first."""
    import socket
    mon, prx = LAUNCH_PORTS
    for _ in range(8):         # = the emulator cap: 8
        ok = True
        for port in (mon, prx):
            with socket.socket() as sk:
                try:
                    sk.bind(("127.0.0.1", port))
                except OSError:
                    ok = False
        if ok:
            return mon, prx
        mon, prx = mon + 10, prx + 10
    raise RuntimeError("no free launch ports")


def launch_vice(crt: str, vice: str = VICE_DEFAULT, extra: str = ""):
    """Start x64sc with the cart + a private proxy; killed at exit.  Returns
    (host, proxy_port).  The canonical launch line from CONTRIBUTING.md, plus the
    remote monitor; `extra` appends raw VICE args (e.g. the trap-drive set
    for --load-slot)."""
    import atexit, shlex, subprocess
    vice_port, proxy_port = free_launch_ports()
    crt = os.path.abspath(crt)
    if not os.path.exists(crt):
        sys.exit(f"[replay] ABORT: no cart at {crt} (build it: cd src && make "
                 f"GAME={os.environ.get('SCUMM64_GAME', os.environ.get('MI64_GAME')) or 'mi1-ega'} DEBUG_RNG=1 DEBUG_STEP=1)")
    if not os.path.exists(vice):
        sys.exit(f"[replay] ABORT: no x64sc at {vice} (--vice)")
    # DISPLAY: the caller's, else $SCUMM64_DISPLAY (a session without a
    # display of its own: an Xvfb, an agent's shell); neither stops here.
    from vice_env import require_display
    display = require_display("replay")
    if not os.environ.get("DISPLAY"):
        print(f"[replay] NOTE: $DISPLAY unset; VICE goes to SCUMM64_DISPLAY={display}",
              flush=True)
    env = dict(os.environ, DISPLAY=display)
    # -console (headless) logs ~20 MB/s: that log would fill the disk.
    vice_log = (os.devnull if "-console" in shlex.split(extra) else
                os.path.join(os.environ.get("TMPDIR", "/tmp"),
                             f"replay_vice_{os.getpid()}.log"))
    procs = []
    atexit.register(lambda: None if KEEP_LAUNCHED
                    else [p.kill() for p in procs if p.poll() is None])
    procs.append(subprocess.Popen(
        [vice, "+easyflashcrtwrite", "-drive8type", "0", "+drive8truedrive",
         "-remotemonitor", "-remotemonitoraddress", f"127.0.0.1:{vice_port}"]
        + shlex.split(extra) + [crt],
        stdout=open(vice_log, "w"), stderr=subprocess.STDOUT, env=env))
    procs.append(subprocess.Popen(
        [sys.executable, os.path.join(str(TOOLS),
                                      "emulator/vice_proxy.py"),
         "--listen", str(proxy_port), "--upstream", f"127.0.0.1:{vice_port}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    print(f"[replay] launched {os.path.basename(vice)} {crt} on DISPLAY={display} "
          f"(monitor :{vice_port}, proxy :{proxy_port}; VICE log {vice_log})",
          flush=True)
    # An early death (bad cart, no display) must not look like a slow boot.
    time.sleep(1.5)
    if procs[0].poll() is not None:
        tail = open(vice_log).read()[-600:]
        sys.exit(f"[replay] ABORT: x64sc exited at once (code {procs[0].returncode}). "
                 f"Last output:\n{tail}")
    return "127.0.0.1", proxy_port


def connect_retry(host: str, port: int, debug: bool, timeout: float = 90.0) -> ProxyClient:
    """The proxy accepts only once VICE's monitor is up (~10-20 s cold)."""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            c = ProxyClient(host, port, debug=debug)
            # Prove the chain is live end to end, not just the listener.
            if PROMPT_OK_RE.search(c.cmd_collect("r", prompts=2, timeout=5.0)):
                c.cmd_collect("x", prompts=0, timeout=0.2)
                return c
            c.close()
        except OSError as e:
            last = e
        time.sleep(1.0)
    raise RuntimeError(f"could not reach VICE through {host}:{port} in {timeout:.0f}s "
                       f"({last}) -- is x64sc alive on the right DISPLAY?  See the "
                       f"VICE log path printed above")


PROMPT_OK_RE = re.compile(rb"\(C:\$[0-9a-fA-F]{4}\)")


def reach_interactive(client: ProxyClient, room_addr: int, timeout: float = 120.0,
                      poll: float = 0.25, stable: int = 3,
                      target_room: Optional[int] = None,
                      step: Optional["StepGate"] = None,
                      boot_wait_ok: bool = True) -> Optional[int]:
    """Skip the intro (and any chained cutscene) and wait for interactive
    gameplay: no cutscene, no override, no message, the same room for
    `stable` consecutive polls -- and, with a step-gate, two consecutive
    engine PARKS outside any cutscene in that room.  The intro has gaps
    between its chained cutscenes that pass a wall-clock poll (room 10 read
    as interactive for 0.75 s under warp); a settle park needs
    30 idle frames with nothing pending, and two of them are not a gap.
    `target_room`, when known (the first event's room), is required, and
    so are the game's declared replay.json "boot_ready" conditions (MI2: the
    credits leave the UI off between overrides; replay_state.boot_ready_halted).
    Game-agnostic otherwise.  Returns the room, or None on timeout."""
    deadline = time.time() + timeout
    fired = 0
    seen = 0
    last_room = None
    while time.time() < deadline:
        client.begin_tx()
        try:
            halt(client)
            room = read_block(client, room_addr, room_addr)[0]
            flags = read_block(client, VM_CUTSCENE_ACTIVE, VM_OVERRIDE_ACTIVE)
            msg = read_block(client, VAR_HAVE_MSG, VAR_HAVE_MSG)[0]
            cs = read_block(client, VAR_CURSORSTATE, VAR_CURSORSTATE)[0]
            ready = rs.boot_ready_halted(client)
            resume(client)
        finally:
            client.end_tx()
        # game.json replay.boot_wait_rooms: rooms the boot itself waits in
        # for the player (Loom's proficiency screen, room 69), with their
        # prompt up as a message for good -- interactive regardless.
        boot_wait = room in rs.replay_facts().get("boot_wait_rooms", [])
        if boot_wait and not boot_wait_ok:
            idle = False
        else:
            idle = (room and not flags[0] and not flags[1]
                    and (not msg or boot_wait) and refcount_on(cs) and ready)
        if idle and (target_room is None or room == target_room):
            seen = seen + 1 if room == last_room else 1
            last_room = room
            if seen >= stable:
                if step is not None:
                    ok = True
                    for _ in range(2):
                        step.arm()
                        if not step.wait_parked(timeout=30.0):
                            ok = False
                            break
                        r2, c2, _ = _read_state(client, room_addr, want_dlg=False)
                        o2 = read_block_halted(client, VM_OVERRIDE_ACTIVE)
                        client.begin_tx()
                        try:
                            halt(client)
                            ready = rs.boot_ready_halted(client)
                            resume(client)
                        finally:
                            client.end_tx()
                        if r2 != room or c2 or o2 or not ready:
                            ok = False
                            break
                    if not ok:
                        step.disable()
                        seen = 0
                        continue          # a gap, not gameplay: keep skipping
                print(f"[replay] interactive in room {room} (skipped {fired} "
                      f"cutscene(s))", flush=True)
                return room
        else:
            seen = 0
            if flags[0] or flags[1]:
                dispatch_skip(client)
                fired += 1
        time.sleep(poll)
    print(f"[replay] WARNING: no interactive gameplay within {timeout:.0f}s "
          f"(fired {fired} skips; last seen room={room} cut={flags[0]} "
          f"ovr={flags[1]} msg={msg})", flush=True)
    return None


def read_block_halted(client: ProxyClient, addr: int) -> int:
    client.begin_tx()
    try:
        halt(client)
        v = read_block(client, addr, addr)[0]
        resume(client)
    finally:
        client.end_tx()
    return v


def restore_state(client: ProxyClient, anchor: dict, inv_reload_addr: Optional[int],
                  step: Optional["StepGate"], grace: int,
                  rng: Optional[int] = None) -> bool:
    """Poke the anchor and queue the room re-entry in ONE halted window, and
    arm the step-gate in the same one so the first park is game-determined.
    Returns whether the gate was armed."""
    armed = False
    client.begin_tx()
    try:
        halt(client)
        client.cmd_collect("bank ram", prompts=1, timeout=2.0)
        stopped = rs.restore_anchor_halted(client, anchor, inv_reload_addr)
        if rng is not None:
            # --rng-sync on a recording that opens with its room load: the
            # entry scripts draw on the re-entry this window queues, before
            # any input could sync the stream.
            write_rng_state(client, rng)
        if step is not None:
            step.mark_release()
            if step.mode_addr:
                write_bytes(client, step.mode_addr, 0)
            write_bytes(client, step.grace_addr, grace)
            write_bytes(client, step.gate, 3)          # arm fresh (and release)
            armed = True
        resume(client)
    finally:
        client.end_tx()
    if stopped:
        print(f"[replay] restore stopped script(s) {stopped}: running live, "
              f"not when the anchor was taken", flush=True)
    return armed


def request_load_slot(client: ProxyClient, slot: int, lbl: str,
                      step: Optional["StepGate"], grace: int,
                      timeout: float = 60.0) -> Optional[int]:
    """Ask the ENGINE to load savegame slot `slot` through its own mailbox
    (`save_request = $40|slot`, saveload.h) -- the production load path,
    for a VICE launched with the trap drive.  Returns save_result."""
    req = lookup_addr(lbl, "_save_request")
    res = lookup_addr(lbl, "_save_result")
    client.begin_tx()
    try:
        halt(client)
        write_bytes(client, res, 0xEE)                # sentinel vs a stale 0
        write_bytes(client, req, 0x40 | (slot & 0x0F))
        if step is not None:
            step.mark_release()
            if step.mode_addr:
                write_bytes(client, step.mode_addr, 0)
            write_bytes(client, step.grace_addr, grace)
            write_bytes(client, step.gate, 3)
        resume(client)
    finally:
        client.end_tx()
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.25)
        client.begin_tx()
        try:
            halt(client)
            r = read_block(client, req, req)[0]
            v = read_block(client, res, res)[0]
            resume(client)
        finally:
            client.end_tx()
        if r == 0 and v != 0xEE:
            return v
    return None


# ---------- main -----------------------------------------------------------


def _seed_rng(client: ProxyClient, args) -> None:
    """Stamp the RNG state once the boot/intro phase is behind us.

    This is the only point where it can be done usefully: everything before it
    -- boot, the cutscene skips -- runs free, and the number of getRandomNr
    draws it burns is a function of how fast the socket answered.  Measured on
    two runs of scenarios/swordfight2.jsonl: the live state at event 1 was
    $11 on one and $80 on the other, so from event 1 on the two runs disagreed
    about every random decision in the game.  That is the reproducibility
    DEBUG_RNG was supposed to buy and did not, because nothing ever set the
    state to a known value.
    """
    if args.rng_seed is None:
        return
    got = write_rng_state_halted(client, args.rng_seed)
    if got == (args.rng_seed & 0xFF):
        print(f"[replay] RNG state seeded to ${got:02x}", flush=True)
    else:
        print(f"[replay] WARNING: RNG seed did not stick (wrote "
              f"${args.rng_seed:02x}, read back "
              f"{'$%02x' % got if got is not None else 'nothing'}) — replay is "
              f"NOT reproducible.  Is this a DEBUG_RNG build?", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("input", nargs="+",
                    help="JSONL log(s) from tools/emulator/replay_record.py.  Several, in "
                         "order, replay as a CHAIN: one anchor (the first's), each "
                         "earlier recording's end state becomes a checkpoint, and "
                         "the next continues from the LIVE state -- which also "
                         "tests that one chunk really ends where the next begins")
    ap.add_argument("--host", default=PROXY_DEFAULT[0])
    ap.add_argument("--port", type=int, default=PROXY_DEFAULT[1])
    ap.add_argument("--lbl", default=LBL_DEFAULT,
                    help=f"cc65 label file, for current_room (default {LBL_DEFAULT})")
    ap.add_argument("--warp", action="store_true",
                    help="enable VICE warp mode for the duration of the replay")
    ap.add_argument("--frame-indexed", action="store_true",
                    help="(step-gate) pace events on the recorded perf_loop_count "
                         "deltas instead of settle-based parks.  Reproduces the "
                         "recording's frame timing on the SAME build; wrong "
                         "across builds, where the timing is the thing under test")
    ap.add_argument("--keep-empty-inv", action="store_true",
                    help="keep inventory clicks that landed on an empty slot "
                         "(they commit nothing; dropped by default)")
    ap.add_argument("--main-prg", default=MAIN_PRG_DEFAULT,
                    help=f"linked MAIN image, compared against the running cart "
                         f"to catch a stale VICE (default {MAIN_PRG_DEFAULT})")
    ap.add_argument("--romcall-h", default=ROMCALL_H_DEFAULT,
                    help=f"engine header holding the fixed-address #defines "
                         f"(default {ROMCALL_H_DEFAULT})")
    ap.add_argument("--step-gate", action="store_true",
                    help="freeze the game between events (needs an engine built with "
                         "`make DEBUG_STEP=1`). Removes the idle-frame drift that "
                         "desynchronises scenarios whose scripts branch on getRandomNr")
    ap.add_argument("--step-grace", type=int, default=8,
                    help="(--step-gate only) frames the engine waits after a release "
                         "before it believes the game has settled again (default 8)")
    ap.add_argument("--time-anchor", action="store_true",
                    help="legacy: fire events on recorded music_timer offsets instead "
                         "of waiting for each event's game-state precondition")
    ap.add_argument("--event-timeout", type=float, default=60.0,
                    help="state-gated mode: seconds to wait for an event's precondition "
                         "before reporting divergence (default 30)")
    ap.add_argument("--tick-wait", type=int, default=10,
                    help="(--time-anchor only) music-timer ticks between events")
    ap.add_argument("--no-boot-wait", action="store_true",
                    help="skip the boot-readiness probe and start dispatching immediately")
    ap.add_argument("--no-skip-intro", action="store_true",
                    help="don't auto-skip cutscenes to reach the first event's room "
                         "(by default the player skips the intro before dispatching)")
    ap.add_argument("--dedupe", action="store_true",
                    help="collapse consecutive events with identical (kind, key "
                         "fields) that are also within --dedupe-loops of each "
                         "other.  Largely superseded by the recorder's own "
                         "coalescing (replay_record.py --coalesce-ms), which "
                         "was broken until 2026-10-06 and is why this exists")
    ap.add_argument("--dedupe-loops", type=int, default=8,
                    help="(--dedupe only) maximum perf_loop_count gap for two "
                         "identical events to count as one user action "
                         "(default 8).  A DELIBERATE repeat must survive: the "
                         "Scumm Bar cook leaves the kitchen at a random time, "
                         "and the recording of sneaking past him is four clicks "
                         "on the same door 40-186 loops apart.  A time-blind "
                         "dedupe collapsed them to one and the replay never got "
                         "in -- the retries ARE the scenario")
    ap.add_argument("--from-snapshot", nargs="?", const="", default=None,
                    metavar="FILE",
                    help="restore a VICE snapshot (.vsf) before dispatching, "
                         "instead of booting and skipping the intro.  Defaults "
                         "to <input>.vsf, which is what "
                         "`replay_record.py --snapshot` writes.  THIS is what "
                         "makes a replay reproducible -- see the comment at the "
                         "restore site; --rng-seed alone is measurably not "
                         "enough.  Implies --no-boot-wait and --no-skip-intro")
    ap.add_argument("--commit-grace", type=int, default=None,
                    help="re-arm the gate with this debounce before the "
                         "post-walk commit park, instead of waiting for the "
                         "park the scene release already armed.  MEASURED "
                         "HARMFUL: 8/11 agreed prefix without it, 1/11 at "
                         "either 8 or 2 frames -- a short debounce can fire in "
                         "the first gap after the socket saw the walk end, so "
                         "the park goes back to being observer-determined.  "
                         "Kept as a knob, not a tuning suggestion")
    ap.add_argument("--no-repark-commit", action="store_true",
                    help="commit a scene click on a RUNNING machine, the way "
                         "this worked before 2026-10-06.  A scene event has to "
                         "release the gate so the ego can walk; by default the "
                         "replayer then waits for the engine to park itself "
                         "again before poking the sentence vars and the commit "
                         "key, so the click lands on a pass "
                         "tools/emulator/park_probe.py measures as deterministic rather "
                         "than on whichever pass the socket reached.  This is "
                         "the A/B control for that")
    ap.add_argument("--rng-seed", type=lambda v: int(v, 0), default=None,
                    help="stamp the DEBUG_RNG state ($DFEF) with this byte once, "
                         "after the intro skip and before the first event.  The "
                         "boot/intro phase is NOT step-gated, so how many "
                         "getRandomNr draws happen before event 1 depends on "
                         "socket latency: measured 0x11 and 0x80 at event 1 on "
                         "two runs of one scenario, and every random decision in "
                         "the game differs from there on.  Stamping makes "
                         "successive REPLAYS agree with each other (1..255; 0 is "
                         "not a valid xorshift8 state)")
    ap.add_argument("--rng-sync", action="store_true",
                    help="before each event, restore the `rng` byte the RECORDER "
                         "captured for it, so the replay agrees with the "
                         "recording and not merely with itself.  Needs a "
                         "recording made after 2026-10-06 (older ones carry no "
                         "`rng` field) on a DEBUG_RNG build.  Drift is reported "
                         "either way, so a sync that corrects a lot is itself "
                         "the signal that something upstream is nondeterministic")
    ap.add_argument("--from-state", nargs="?", const="", default=None,
                    metavar="FILE",
                    help="restore this story-state anchor (.state.json from "
                         "replay_record.py, a progress_snapshot .json, or an "
                         "on-cart .sav) before dispatching.  BUILD-PORTABLE: it "
                         "carries no code.  Default: <input minus .jsonl>"
                         ".state.json if it exists")
    ap.add_argument("--no-state", action="store_true",
                    help="ignore a default .state.json; replay from boot")
    ap.add_argument("--force-state", action="store_true",
                    help="restore an anchor whose SAVE_MAP_HASH differs from the "
                         "build's (only safe if the object id space merely grew)")
    ap.add_argument("--load-slot", type=int, default=None, metavar="N",
                    help="instead of poking an anchor, have the ENGINE load "
                         "savegame slot N (save_request=$40|N).  VICE must run "
                         "with -trapdevice8 -drive8type 1541 +drive8truedrive "
                         "and mi64.savN in its cwd")
    ap.add_argument("--launch", nargs="?", const="", default=None, metavar="CRT",
                    help=f"launch x64sc + vice_proxy.py on private ports for this "
                         f"run (default cart {CRT_DEFAULT}); killed at exit")
    ap.add_argument("--vice", default=VICE_DEFAULT, help="x64sc binary for --launch")
    ap.add_argument("--keep", action="store_true",
                    help="with --launch: leave VICE and the proxy running at exit "
                         "(step-gate released, warp off) so you can keep playing "
                         "from the replay's end state or record the next chunk "
                         "with replay_record.py --port <proxy port>")
    ap.add_argument("--launch-args", default="",
                    help="extra raw VICE args for --launch (quoted string)")
    ap.add_argument("--split-at", type=int, default=None, metavar="N",
                    help="(step-gate) at the park before event N (as numbered in "
                         "the log), capture a state anchor and write events N.. "
                         "as a new scenario to --split-out; the replay then "
                         "continues.  Cuts a long recording into chunks")
    ap.add_argument("--split-out", default=None, metavar="FILE",
                    help="output .jsonl for --split-at (anchor goes beside it)")
    ap.add_argument("--save-as", default=None, metavar="FILE",
                    help="(step-gate) write the events as actually fired, with "
                         "the LIVE state at each, as a new recording (+ the "
                         "anchor copied alongside) -- upgrades an old recording "
                         "to the state-scored schema")
    ap.add_argument("--retry-extra", type=int, default=100,
                    help="(step-gate) hard cap on attempts beyond the recorded "
                         "count for a group of identical clicks (default 100); "
                         "the real limit is the frame budget below")
    ap.add_argument("--retry-factor", type=float, default=3.0,
                    help="(step-gate) a retry group may run for this many times "
                         "the GAME FRAMES the recording spent on it (default 3)")
    ap.add_argument("--retry-margin", type=int, default=6000,
                    help="(step-gate) game frames added to every group's budget "
                         "(default 6000 = 2 min: a randomly scheduled NPC whose "
                         "window the player clicked on SIGHT may need several "
                         "cycles of blind retries)")
    ap.add_argument("--trigger-timeout", type=float, default=300.0,
                    help="seconds to wait for an event whose room the previous "
                         "(intercepted) room load tried to trigger -- a random "
                         "encounter on the Melee map (default 300; the first lost "
                         "one took over 60 s of wall clock under warp)")
    ap.add_argument("--watch", default=None, metavar="EXPR[,EXPR]",
                    help="print these SCUMM globals/bits whenever they change at a park, "
                         "e.g. 'Bit[76],Bit[447],Var[4]' (vars resolve through the "
                         "converter's remap; bits are the packed layout)")
    ap.add_argument("--drop-events", default=None, metavar="[FILE:]A-B[,C-D]",
                    help="skip these recorded events (1-based, in the numbering the "
                         "log prints; in a chain, FILE:A-B counts in that recording's "
                         "own numbering), merging their state deltas forward -- for a "
                         "failed attempt whose failure was luck (a mug poured too "
                         "late): the replay may succeed where the player failed, "
                         "and the recorded recovery then no longer fits")
    ap.add_argument("--fight-extra", type=int, default=8, metavar="N",
                    help="state-built menus (game.json replay.dynamic_menu): take up to "
                         "N encounters beyond the recording while the live run has "
                         "learned less than the recording had at that point (default 8; "
                         "needs a recording that carries `progress`)")
    ap.add_argument("--trace-event", type=int, default=0,
                    help="(frame-indexed) after event N fires, park every 8 passes until "
                         "the next event's recorded delta and print the running scripts, "
                         "ego and sentence vars at each park")
    ap.add_argument("--settle-commit", action="store_true",
                    help="(frame-indexed) keep the 30-pass settle park between a scene "
                         "click's pre-walk and its commit (the deterministic-commit "
                         "behaviour); by default a frame-indexed run re-parks one pass "
                         "after the walk ends, which is what keeps SC_065-style "
                         "pass-counted timers honest")
    ap.add_argument("--no-click-first", action="store_true",
                    help="never replay a scene commit's FIRST try as the recorded "
                         "real click; always pre-walk to the recorded spot and commit "
                         "by object id (the pre-2026-10-12 behaviour)")
    ap.add_argument("--no-early-walk", action="store_true",
                    help="do not start a scene click's pre-walk right after the "
                         "preceding verb/inv event (frame-indexed runs only)")
    ap.add_argument("--no-policy", action="store_true",
                    help="replay state-built menus by recorded index instead of "
                         "playing them (the pre-2026-10-08 behaviour)")
    ap.add_argument("--strict-objs", action="store_true",
                    help="score EVERY object's state, not just the ones the "
                         "player clicked (ambient toggles then fail the run)")
    ap.add_argument("--wait-state", type=int, default=0, metavar="N",
                    help="input model: before an input, step up to N passes until "
                         "the objects it changes are in their recorded state "
                         "(timer-driven puzzles, e.g. MI2's cartographer)")
    ap.add_argument("--gated-boot", action="store_true",
                    help="replay from the deterministic boot (replay_boot.py) with "
                         "state waits (replay_transcribe.py): every input fires once "
                         "the objects the next event changes are in their recorded "
                         "state, room + inventory checked first.  Survives engine "
                         "changes, timer puzzles included.  Automatic for a gated "
                         "recording; with this flag a recording made after a "
                         "free-running boot replays the same way (see --prefix)")
    ap.add_argument("--prefix", default="",
                    help="--gated-boot: inputs the player made before the recorder "
                         "attached, e.g. \"input:2,0,0,174,120;dialogue:2\"")
    ap.add_argument("--no-boot-skip", action="store_true",
                    help="--gated-boot: boot without skipping the intro")
    ap.add_argument("--transcribe-out", default=None, metavar="JSONL",
                    help="--gated-boot: also write the run as a gated recording")
    ap.add_argument("--disk", default=None, metavar="D64",
                    help="--gated-boot: drive 8 = a per-run COPY of this disk image "
                         "(KERNAL traps); a hub cart boots from the travel save on it")
    ap.add_argument("--saves", nargs="+", default=[], metavar="FILE",
                    help="--gated-boot: copy these save files into the run's own "
                         "directory and serve it as drive 8 (KERNAL traps)")
    ap.add_argument("--exact", action="store_true",
                    help="a gated recording: replay it pass-exact under a full "
                         "machine stop (same cart only: MI2's timers count IRQ "
                         "ticks, so a code change moves them against the passes)")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    _in0 = args.input[0].split(":")[0] if args.input else ""
    _st = os.path.splitext(_in0)[0] + ".state.json"
    try:
        _boot = (json.load(open(_st)).get("boot") or {}) if os.path.exists(_st) else {}
    except (OSError, ValueError):
        _boot = {}
    if args.gated_boot or (_boot.get("gated") and args.from_snapshot is None
                           and args.load_slot is None and not args.no_state):
        # Gated boot: the build-robust replay.
        import replay_transcribe
        if len(args.input) != 1 or ":" in args.input[0]:
            print("[replay] ABORT: a gated-boot replay takes ONE whole recording "
                  "(no chaining, no FILE:A-B ranges)", flush=True)
            return 2
        argv = [_in0] + ([args.transcribe_out] if args.transcribe_out else [])
        argv += ["--crt", args.launch or CRT_DEFAULT, "--lbl", args.lbl,
                 "--main-prg", args.main_prg, "--romcall-h", args.romcall_h,
                 "--vice", args.vice]
        if args.prefix:
            argv += ["--prefix", args.prefix]
        if args.no_boot_skip:
            argv += ["--no-boot-skip"]
        if args.exact:
            argv += ["--verify"]
        if args.keep:
            argv += ["--keep"]
        if args.disk:
            argv += ["--disk", args.disk]
        if args.saves:
            argv += ["--saves", *args.saves]
        if args.launch_args:
            argv += [f"--launch-args={args.launch_args}"]   # "=": a value starting with "-" is not a flag
        print(f"[replay] gated-boot replay with state waits: replay_transcribe "
              f"{' '.join(argv)}", flush=True)
        return replay_transcribe.main(argv)
    if args.rng_seed is not None and not (1 <= args.rng_seed <= 255):
        ap.error("--rng-seed must be 1..255 (xorshift8 never yields 0, and a 0 "
                 "state would make the engine re-seed itself to $A5)")

    events = []
    for fi, path in enumerate(args.input):
        chunk = [json.loads(l) for l in open(path)]
        remap_dialogue_msg_ids(chunk, path)
        for ev in chunk:
            ev["_src"] = fi          # spans never cross a recording boundary
        events += chunk
        if len(args.input) > 1:
            print(f"[replay] chain: {path} → events {len(events) - len(chunk) + 1}-"
                  f"{len(events)} (raw)", flush=True)
    inputs = list(args.input)        # kept for FILE:A-B drop ranges
    args.input_paths = inputs        # main collapses args.input to the first path below
    args.input = args.input[0]       # anchor / snapshot defaults follow the first
    n_raw = len(events)
    events = resolve_click_events(events)
    if len(events) != n_raw:
        print(f"[replay] {n_raw} → {len(events)} events after folding object clicks "
              f"into their commits", flush=True)
    if args.dedupe:
        keep = []
        dropped = []
        last_key = None
        last_loop = None
        for ev in events:
            if ev["kind"] == "verb":
                key = ("verb", ev["verb"])
            elif ev["kind"] == "inv":
                key = ("inv", ev["slot"], ev.get("obj"))
            elif ev["kind"] == "scene":
                key = ("scene", ev["obj"], ev["v107"], ev["v110"])
            elif ev["kind"] == "dialogue":
                key = ("dialogue", ev["dlg_index"], ev.get("verb"))
            elif ev["kind"] == "room":
                key = ("room", ev.get("from"), ev["room"])
            elif ev["kind"] == "click":
                key = ("click", ev.get("vmx"), ev.get("vmy"))
            else:
                key = None
            near = (last_loop is not None and ev.get("loop") is not None
                    and 0 <= (ev["loop"] - last_loop) <= args.dedupe_loops)
            if key != last_key or not near:
                keep.append(True)
            else:
                keep.append(False)
                dropped.append((sum(keep), ev.get("loop"), key))
            last_key = key
            last_loop = ev.get("loop")
        kept = compact_events(events, keep)
        print(f"[replay] dedupe: {len(events)} → {len(kept)} events "
              f"(gap <= {args.dedupe_loops} loops)", flush=True)
        for after, loop, key in dropped:
            print(f"[replay]   dropped repeat at loop={loop} after event "
                  f"{after}: {key}", flush=True)
        events = kept

    # Drop inventory clicks that landed on an EMPTY slot. ui_handle_click routes
    # any click in the inventory panel to ui_commit_inv_click(row) whether or not
    # the row holds anything, so a recording picks up every stray click down
    # there as an "inv" event with obj == 0. They committed nothing when
    # recorded (SC_004 gets 101+row and Var[134+row] is 0) and replaying them
    # costs a park cycle each.
    #
    # They are also what blocks a scenario outright: a session recorded from
    # cold boot catches a few of them during the intro, in a room the boot
    # sequence only passes through (room 10), and the setup phase then waits
    # forever for a room the game will never be in again — "skipping to
    # interactive room 10..." with nothing after it.
    if not args.keep_empty_inv:
        kept = compact_events(events, [not (ev["kind"] == "inv" and not ev.get("obj"))
                                       for ev in events])
        if len(kept) != len(events):
            print(f"[replay] dropped {len(events) - len(kept)} empty-slot inv "
                  f"click(s): {len(events)} → {len(kept)} events", flush=True)
            events = kept

    # Drop leading "room" events: these are the boot/intro room loads SC_001
    # runs while settling into the start room (captured because the recorder
    # was attached during boot). They have a not-yet-placed ego and aren't part
    # of the scenario. Anchoring on the first real UI action also gives the
    # setup phase the correct start room (the first room event's `from` is the
    # intro room, which is unreachable by skipping).
    # A room event flagged "anchor_load" stays: a recording cut at a room
    # load whose anchor IS that room (scenarios/mi2/part_1_cut.jsonl) uses it
    # as the start of its timeline (_dispatch_inputs) and its rng for the
    # entry scripts (--rng-sync).
    drop = 0
    while (drop < len(events) and events[drop]["kind"] == "room"
           and not events[drop].get("anchor_load")):
        drop += 1
    if drop:
        events = compact_events(events, [i >= drop for i in range(len(events))])
    # The verb script the next non-dialogue event in the same room was
    # recorded under -- see _pre_ok's transient-value rule.
    for i0, e0 in enumerate(events):
        if e0["kind"] not in UI_KINDS or e0.get("verb_script") is None:
            continue
        for e1 in events[i0 + 1:]:
            if e1["kind"] == "room" or e1.get("room") != e0.get("room"):
                break
            if e1["kind"] in UI_KINDS:
                if e1["kind"] != "dialogue" and e1.get("verb_script") is not None:
                    e0["_next_vs"] = e1["verb_script"]
                break
    if args.watch:
        for part in args.watch.split(","):
            part = part.strip()
            m = re.match(r"(Var|Bit)\[(\d+)\]$", part)
            mb = re.match(r"Byte\[(?:\$|0x)?([0-9A-Fa-f]+)\]$", part)
            if m:
                WATCHES.append((part, "var" if m.group(1) == "Var" else "bit", int(m.group(2))))
            elif mb:
                # A raw RAM byte: engine-side state no SCUMM variable mirrors
                # (the per-mug dynamic class array MUG_DYN_CLASS at $1DF7,
                # romcall.h: bit0 corroded, bit1 has grog, word-indexed by
                # mug id - 24).  Hex with $ or 0x, else decimal.
                txt = mb.group(1)
                addr = int(txt, 16) if ("$" in part or "0x" in part.lower()) else int(txt)
                WATCHES.append((part, "byte", addr))
            else:
                sys.exit(f"[replay] --watch: cannot parse {part!r} "
                         f"(use Var[n] / Bit[n] / Byte[$hhhh])")
        print(f"[replay] watching {', '.join(w[0] for w in WATCHES)}", flush=True)
    if args.drop_events:
        # Replay the INTENT minus a failed attempt whose failure was luck.
        # A timing-dependent failure cannot be reproduced honestly: the
        # grog mug the player lost (poured too late) was poured in time by
        # the replay, which put the live game in a state the recording's
        # recovery (re-take the mug, refill, pour again) never visited.
        # Ranges are 1-based in the numbering this log
        # prints; the dropped events' state deltas merge forward.
        # In a chain a range may be prefixed with the recording it counts
        # in (`part_1_coda.jsonl:17-39`, any unambiguous prefix of the file
        # name): the numbering is then that recording's own, as its
        # standalone replay prints it, so a chunk's recipe carries over to
        # the chain unchanged.
        skip = set()
        src_first = {}
        for idx, e0 in enumerate(events):
            src_first.setdefault(e0.get("_src"), idx)
        for part in args.drop_events.split(","):
            name, sep, rng = part.strip().rpartition(":")
            off = 0
            if sep:
                hits = [fi for fi, p0 in enumerate(inputs)
                        if p0 == name or os.path.basename(p0) == name
                        or os.path.basename(p0).startswith(name)]
                if len(hits) != 1:
                    ap.error(f"--drop-events: '{name}' matches {len(hits)} of the "
                             f"input recordings (want exactly 1)")
                off = src_first.get(hits[0], 0)
            a, _, b = rng.partition("-")
            lo, hi = int(a), int(b or a)
            skip.update(range(lo + off, hi + off + 1))
        keep = [(i + 1) not in skip for i in range(len(events))]
        print(f"[replay] --drop-events {args.drop_events} (= events "
              f"{min(skip) if skip else '-'}-{max(skip) if skip else '-'} of the chain): "
              f"{len(events) - sum(keep)} events dropped (their state deltas merged "
              f"forward); numbering below is the remaining list's", flush=True)
        events = compact_events(events, keep)
        print(f"[replay] dropped {drop} leading boot room-load event(s)", flush=True)
    # Objects whose STATE the recording saw change at verb or dialogue events
    # -- events that commit no sentence -- two or more times are driven by
    # the room's own scripts, not the player: Meathook's door (142) is
    # toggled by room 37's LS_202 on a random delay, and the recording
    # happened to catch it at 0 where runs 40/42 caught it at 1.
    # They stay visible as warnings but never enter the strict set, however
    # often the player clicks them.  Owner changes (inventory moves) are not
    # counted: an inventory click completing a sentence legitimately changes
    # owners at an `inv` event.
    # The hell maze (room 39) flips its 39 cave/decoration objects between
    # states 64 and 65 at nearly every event, walk clicks and segment loads
    # included; a clicked cave scored hard failed the under-Monkey-Island
    # replay at its 21st event.  An object whose state RETURNS
    # to a value it already had, twice, at events that commit nothing
    # (verb, dialogue, click = a walk) or at room loads, is ambient too --
    # a player's one-way change never comes back on its own.
    amb_hits = {}
    amb_prev = {}
    amb_seen = {}
    amb_flip = {}
    for e0 in events:
        for cid, chg in (e0.get("obj_changes") or {}).items():
            st = chg[0]
            if e0["kind"] in ("verb", "dialogue") and amb_prev.get(cid) != st:
                amb_hits[cid] = amb_hits.get(cid, 0) + 1
            if (e0["kind"] in ("verb", "dialogue", "click", "room")
                    and amb_prev.get(cid) != st and st in amb_seen.get(cid, ())):
                amb_flip[cid] = amb_flip.get(cid, 0) + 1
            amb_seen.setdefault(cid, set()).add(st)
            amb_prev[cid] = st
    AMBIENT_OBJS.update(int(c) for c, n in amb_hits.items() if n >= 2)
    AMBIENT_OBJS.update(int(c) for c, n in amb_flip.items() if n >= 2)
    if AMBIENT_OBJS:
        print("[replay] ambient objects (state toggled by room scripts between the "
              "player's actions; scored soft): "
              + ", ".join(f"{c} ({rs.obj_name(c)})" for c in sorted(AMBIENT_OBJS)),
              flush=True)
    if not events:
        print("[replay] no events left after trimming; nothing to do", flush=True)
        return 0
    print(f"[replay] loaded {len(events)} events from {args.input}", flush=True)

    if args.launch is not None:
        args.host, args.port = launch_vice(args.launch or CRT_DEFAULT, args.vice,
                                           args.launch_args)
        args.no_boot_wait = False
        client = connect_retry(args.host, args.port, args.debug, timeout=90.0)
        set_bank_ram(client)
        # The monitor answers before boot0 has copied MAIN out of the cart, so
        # every RAM-side check below (the build match first) would read zeros.
        try:
            la = lookup_addr(args.lbl, "_perf_loop_count")
        except (KeyError, OSError):
            la = 0
        print("[replay] waiting for the cart to boot...", flush=True)
        if wait_for_boot(client, timeout=120.0, loop_addr=la) is None:
            print("[replay] ABORT: no main-loop progress within 120 s of launch",
                  flush=True)
            return 2
        args.no_boot_wait = True
    else:
        from replay_record import connect_proxy
        client = connect_proxy(args.host, args.port, debug=args.debug)
    set_bank_ram(client)   # so current_room (under cart shadow) reads right

    # current_room / actor coords shift every engine rebuild — resolve by name
    # from the .lbl rather than trusting the hardcoded defaults.
    room_addr = CURRENT_ROOM
    try:
        room_addr = lookup_addr(args.lbl, "_current_room")
    except (KeyError, OSError):
        print(f"[replay] WARNING: _current_room not in {args.lbl}; using ${CURRENT_ROOM:04x}", flush=True)
    global ACTOR_X_ADDR, ACTOR_Y_ADDR, CURSOR_X_ADDR, CURSOR_Y_ADDR, WALKING_ADDR, FAST_COMMIT
    try:
        ACTOR_X_ADDR = lookup_addr(args.lbl, "_actor_x")
        ACTOR_Y_ADDR = lookup_addr(args.lbl, "_actor_y")
        WALKING_ADDR = lookup_addr(args.lbl, "_walking")
        FAST_COMMIT = bool(args.frame_indexed and not args.settle_commit)
    except (KeyError, OSError):
        print(f"[replay] ERROR: _actor_x/_actor_y not in {args.lbl} — is it from "
              f"this build?", flush=True)
        return 2
    global INV_COUNT_ADDR, INVENTORY_ADDR, UI_RESTORE_DELAY_ADDR
    try:
        INV_COUNT_ADDR = lookup_addr(args.lbl, "_inv_count")
        INVENTORY_ADDR = lookup_addr(args.lbl, "_inventory")
    except (KeyError, OSError) as e:
        print(f"[replay] WARNING: inventory symbols not in {args.lbl} ({e}); inv "
              f"events cannot scroll the panel to an item outside the window", flush=True)
    try:
        UI_RESTORE_DELAY_ADDR = lookup_addr(args.lbl, "_ui_restore_delay")
    except (KeyError, OSError):
        pass
    global SCROLL_X_ADDR, INPUT_CLICK_PENDING_ADDR
    from replay_record import header_const
    INPUT_CLICK_PENDING_ADDR = int(header_const("INPUT_CLICK_PENDING_ADDR",
                                                args.romcall_h,
                                                INPUT_CLICK_PENDING_ADDR))
    sx = romcall_addr_macro("scroll_x", args.romcall_h)
    if sx is not None:
        SCROLL_X_ADDR = sx
    else:
        print(f"[replay] WARNING: scroll_x not found in {args.romcall_h}; "
              f"using ${SCROLL_X_ADDR:04x}", flush=True)
    try:
        CURSOR_X_ADDR, CURSOR_Y_ADDR = resolve_cursor_addrs(args.lbl, args.romcall_h)
    except (KeyError, OSError) as e:
        print(f"[replay] ERROR: cannot resolve the cursor address ({e}). Scene "
              f"events write the recorded cursor before committing, and guessing "
              f"that address corrupts whatever lives there.", flush=True)
        return 2
    print(f"[replay] current_room=${room_addr:04x} actor=${ACTOR_X_ADDR:04x} cursor=${CURSOR_X_ADDR:04x}", flush=True)
    global CPATH_LIVE
    try:
        CPATH_LIVE = cpath_ring(args.lbl)
    except (KeyError, OSError):
        CPATH_LIVE = None

    # Same stale-VICE guard the recorder runs: every address below comes from
    # game.lbl, so a VICE still running a previous cart image makes all of them
    # point somewhere else.
    try:
        verify_build_matches(client, args.lbl, {
            "scene-click entry": lookup_addr(args.lbl, "_ui_commit_scene_click"),
            "verb entry":        lookup_addr(args.lbl, "_ui_set_verb"),
        }, args.main_prg)
    except (KeyError, OSError) as e:
        print(f"[replay] WARNING: skipping the build-match check ({e})", flush=True)

    if args.warp:
        set_warp(client, True)
        print("[replay] warp ON", flush=True)

    try:
        loop_addr = lookup_addr(args.lbl, "_perf_loop_count")
    except (KeyError, OSError):
        loop_addr = 0
    global ROOM_LOADS_ADDR
    try:
        ROOM_LOADS_ADDR = lookup_addr(args.lbl, "_dbg_room_loads")
    except (KeyError, OSError):
        ROOM_LOADS_ADDR = 0
        print("[replay] WARNING: _dbg_room_loads not in the .lbl (older DEBUG_STEP "
              "build): a load into the SAME room cannot be told from no load",
              flush=True)
    try:
        inv_reload_addr = lookup_addr(args.lbl, "_inv_reload_pending")
    except (KeyError, OSError):
        inv_reload_addr = None

    step = None
    if args.step_gate:
        try:
            gate_addr  = lookup_addr(args.lbl, "_dbg_step_gate")
            grace_addr = lookup_addr(args.lbl, "_dbg_step_grace")
        except (KeyError, OSError):
            print("[replay] ERROR: --step-gate needs an engine built with "
                  "`make DEBUG_STEP=1` (_dbg_step_gate not in "
                  f"{args.lbl}).", flush=True)
            return 2
        tgt = mode = 0
        if args.frame_indexed:
            try:
                tgt  = lookup_addr(args.lbl, "_dbg_step_target")
                mode = lookup_addr(args.lbl, "_dbg_step_mode")
            except (KeyError, OSError):
                print("[replay] NOTE: engine predates the frame-indexed gate; "
                      "falling back to settle-based stepping", flush=True)
                tgt = mode = 0
            if not loop_addr:
                tgt = mode = 0
        try:
            park_tb = lookup_addr(args.lbl, "_dbg_step_park_tb")
        except (KeyError, OSError):
            park_tb = 0
            print("[replay] NOTE: engine predates the park-edge frame latch; the "
                  "frame budget will over-count park time", flush=True)
        step = StepGate(client, gate_addr, grace_addr, grace=args.step_grace,
                        target_addr=tgt, mode_addr=mode, loop_addr=loop_addr,
                        park_tb_addr=park_tb)
        if tgt and not os.environ.get("REPLAY_NO_PARK_BREAK"):
            bp = step.setup_park_break(args.lbl)
            print(f"[replay] park checkpoint {'#%d' % step.bp_id if bp else 'NOT found: mouse paths poll'}",
                  flush=True)
        print(f"[replay] step-gate ON  gate=${gate_addr:04x} grace=${grace_addr:04x} "
              f"({args.step_grace} frames)"
              + (f"  target=${tgt:04x} clock=${loop_addr:04x}" if tgt else ""),
              flush=True)

    # State anchor (build-portable; the default).  A .vsf pins the BUILD --
    # MAIN is a RAM image, so `undump` restores the recording build's code
    # under the current build's ROM banks (docs/handoff_replay_determinism_
    # restart.md).  The story-state anchor carries no code: restoring it is a
    # savegame load, so the same scenario replays on any build until a DATA
    # change renumbers objects (SAVE_MAP_HASH, checked below).
    anchor = anchor_path = None
    if args.load_slot is None and args.from_snapshot is None:
        default_state = os.path.splitext(args.input)[0] + ".state.json"
        if args.from_state is not None:
            anchor_path = args.from_state or default_state
        elif not args.no_state and os.path.exists(default_state):
            anchor_path = default_state
        if anchor_path:
            if not os.path.exists(anchor_path):
                print(f"[replay] ABORT: no state anchor at {anchor_path}.  Record "
                      f"one with replay_record.py (default), or --no-state to "
                      f"replay from boot.", flush=True)
                return 2
            anchor = rs.load_anchor(anchor_path)
            reason = rs.check_anchor(anchor, args.force_state)
            if reason:
                print(f"[replay] ABORT: anchor {anchor_path} unusable: {reason}",
                      flush=True)
                return 2
            print(f"[replay] state anchor {anchor_path}: room {anchor.get('room')}, "
                  f"ego ({anchor.get('ego_x')},{anchor.get('ego_y')}), "
                  f"{len(rs.inv_of(bytes.fromhex(anchor['regions']['obj_state'])))} "
                  f"inventory items, recorded on {anchor.get('git_head')}", flush=True)

    # VICE snapshot anchor (SECONDARY, build-locked: single-build bug repro only).
    armed_at_restore = False
    if args.from_snapshot is not None:
        snap = args.from_snapshot or (os.path.splitext(args.input)[0] + ".vsf")
        snap = os.path.abspath(snap)
        if not os.path.exists(snap):
            print(f"[replay] ABORT: no snapshot at {snap}.  Record one with "
                  f"`replay_record.py --snapshot`, or drop --from-snapshot to "
                  f"start from boot (not reproducible).", flush=True)
            return 2
        # Arm the step-gate INSIDE the restore transaction, before the machine
        # is ever resumed, so no wall-clock-sized free-running window follows
        # the undump (measured: two restores from one snapshot reached event 1
        # at rng $f5 and $50 without this).
        client.begin_tx()
        try:
            halt(client)
            client.cmd_collect(f'undump "{snap}"', prompts=1, timeout=30.0)
            client.cmd_collect("bank ram", prompts=1, timeout=2.0)
            if step is not None:
                write_bytes(client, step.grace_addr, args.step_grace)
                write_bytes(client, step.gate, 3)        # 3 = arm fresh
                armed_at_restore = True
            resume(client)
        finally:
            client.end_tx()
        rng = read_rng_state_halted(client)
        print(f"[replay] restored snapshot {snap} (BUILD-LOCKED: MAIN's code came "
              f"out of the .vsf)"
              + (f" (rng=${rng:02x})" if rng is not None else "")
              + ("  gate armed at restore" if armed_at_restore else ""),
              flush=True)
        args.no_boot_wait = True
        args.no_skip_intro = True

    if not args.no_boot_wait:
        print("[replay] waiting for boot (main loop to advance)...", flush=True)
        t = wait_for_boot(client, timeout=90.0, loop_addr=loop_addr)
        if t is None:
            print("[replay] WARNING: no main-loop progress in 90s; dispatching anyway",
                  flush=True)
        else:
            print(f"[replay] boot OK, loop={t}", flush=True)

    if (anchor is not None and args.load_slot is None
            and anchor.get("room") in rs.replay_facts().get("boot_wait_rooms", [])):
        # The anchor IS the boot's own wait state (a recording started on
        # Loom's proficiency screen, its first event the difficulty click):
        # the boot script that click resumes (SC_1: room 1, the intro) is
        # in no savegame region, so restoring would leave it behind -- the
        # click then went nowhere (pre-flight.jsonl).  Replay
        # from the boot itself: park there and dispatch.
        print(f"[replay] the anchor is the boot's wait state (room {anchor['room']}): "
              f"replaying from the boot, no restore", flush=True)
        # Pass-exact from power-on: perf_loop_count starts at 0 on every boot
        # and nothing before the first recorded pass depends on the socket,
        # so park AT that pass (the first mouse-path point, else the first
        # event) before the boot reaches it, and the run is the recording's.
        now = step.read_loop() if (step is not None and step.frame_indexed) else None
        first = None
        for e0 in events:
            # Path points the live boot has already run past are the boot's
            # own (the cursor's start position, logged at pass 0): the same
            # boot sets them again, nothing to replay.
            cands = [c for c, _, _ in (e0.get("path") or [])
                     if now is None or c > now + 2]
            if e0.get("loop") is not None:
                cands.append((e0["loop"] - 1) & 0xFFFF)
            if cands:
                first = min(cands)
                break
        if first is not None and now is not None and now + 2 < first:
            step.arm_at(first)
            if not step.wait_parked(timeout=args.event_timeout):
                print("[replay] ABORT: the boot never reached the first recorded pass",
                      flush=True)
                return 2
            args.boot_offset = 0
            armed_at_restore = True
            print(f"[replay] parked at pass {first}, the recording's first (pass-exact "
                  f"from boot; the live boot was at {now} when we connected)", flush=True)
        else:
            print(f"[replay] WARNING: the boot is already at pass {now}, past the "
                  f"recording's first ({first}): not pass-exact; syncing the RNG at the "
                  f"first input instead", flush=True)
            r0 = reach_interactive(client, room_addr, timeout=120.0, step=step,
                                   target_room=anchor["room"])
            if r0 != anchor["room"]:
                print(f"[replay] ABORT: the boot never waited in room {anchor['room']}",
                      flush=True)
                return 2
            armed_at_restore = step is not None and step.read() == 2
            args.rng_first = True
    elif anchor is not None or args.load_slot is not None:
        # A savegame load needs a quiescent game: skip the intro first, park
        # the engine on a pass IT chose, and restore from there.
        print("[replay] reaching interactive gameplay before the restore...", flush=True)
        r0 = reach_interactive(client, room_addr, timeout=120.0, step=step)
        boot_inputs = rs.replay_facts().get("boot_inputs") or []
        if r0 in rs.replay_facts().get("boot_wait_rooms", []) and boot_inputs:
            # The boot waits for the player here, and some of what it does
            # next is not in any savegame: Loom's room 1 LS_211 binds the
            # distaff's image verbs, which are not saved (plan_loom_ega_v3.md
            # M10).  Play the game's declared boot inputs and let it reach
            # real gameplay first; the anchor then overwrites the story state.
            for b in boot_inputs:
                print(f"[replay] boot input in room {r0}: "
                      + dispatch_input(client, b), flush=True)
                if step is not None:
                    step.disable()           # free-running: consume the key
                time.sleep(0.5)
            reach_interactive(client, room_addr, timeout=180.0, step=step,
                              boot_wait_ok=False)
        if step is not None:
            # reach_interactive leaves the engine parked when it has a gate;
            # make sure of it (the restore wants a game-chosen pass).
            if step.read() != 2:
                step.arm()
            if not step.wait_parked(timeout=args.event_timeout):
                print("[replay] WARNING: engine did not park before the restore",
                      flush=True)
        if anchor is not None:
            first_rng = (events[0].get("rng") if args.rng_sync and events
                         and events[0]["kind"] == "room" else None)
            armed_at_restore = restore_state(client, anchor, inv_reload_addr,
                                             step, args.step_grace, rng=first_rng)
            if first_rng is not None:
                print(f"[replay] rng set to ${first_rng:02x} for the opening room load",
                      flush=True)
            print(f"[replay] anchor poked; room {anchor['room']} re-entry queued"
                  + ("  gate armed at restore" if armed_at_restore else ""),
                  flush=True)
        else:
            res = request_load_slot(client, args.load_slot, args.lbl, step,
                                    args.step_grace)
            if res != 0:
                print(f"[replay] ABORT: load of slot {args.load_slot} failed, "
                      f"save_result={res if res is None else '$%02x' % res} "
                      f"(needs VICE launched with -trapdevice8 -drive8type 1541 "
                      f"+drive8truedrive and mi64.sav{args.load_slot} in its cwd)",
                      flush=True)
                return 2
            armed_at_restore = step is not None
            print(f"[replay] slot {args.load_slot} loaded by the engine", flush=True)
        if step is not None:
            if not step.wait_parked(timeout=args.event_timeout):
                print("[replay] WARNING: engine did not park after the re-entry",
                      flush=True)
        elif anchor is not None:
            wait_for_room(client, room_addr, anchor["room"], timeout=args.event_timeout)
        room, cut, _ = _read_state(client, room_addr, want_dlg=False)
        if anchor is not None and "vars" in anchor.get("regions", {}):
            # The re-entry's room load resets VAR_VERB_SCRIPT (Var[32]) to
            # the game default (game_change_room.s), while the anchor may
            # hold a room-set value the next click depends on (room 48 sets
            # 206 while the ego stands on a pole; the exit click from there
            # must run LS_206).  Re-apply the anchor's value.
            v = bytes.fromhex(anchor["regions"]["vars"])
            vs_lo, vs_hi = v[64], v[65]
            if (vs_lo | (vs_hi << 8)) not in (0, 4):
                client.begin_tx()
                try:
                    halt(client)
                    write_bytes(client, VAR_VERB_SCRIPT, vs_lo, vs_hi)
                    resume(client)
                finally:
                    client.end_tx()
                print(f"[replay] restored VAR_VERB_SCRIPT={vs_lo | (vs_hi << 8)} from the anchor "
                      f"(the room re-entry had reset it)", flush=True)
        print(f"[replay] restored: live room={room} cutscene={cut}", flush=True)
        if anchor is not None and anchor.get("scripts") is not None:
            # The anchor cannot restart a script (it holds no slot state), so
            # one running when it was taken and missing now means the boot
            # stopped short of the state the recording started from: MI2
            # restored mid-credits had no hover script SC_22 and no inventory
            # verbs, and the replay still scored PASS.  Room
            # scripts count too: MI2's LS_203 (Largo's ambush) runs from the
            # boot's arrival on the bridge, clears its own trigger bit first,
            # so a re-entry with the anchor's bits never starts it again --
            # the dialogue that followed was fired at an empty menu and the
            # replay still passed.  A recording that starts where the boot
            # ends replays with --no-state (the boot itself is the start).
            client.begin_tx()
            try:
                halt(client)
                live_ids = {sid for _, sid in rs.read_running_scripts_halted(client)}
                resume(client)
            finally:
                client.end_tx()
            missing = sorted(set(anchor["scripts"]) - live_ids)
            if missing:
                print(f"[replay] WARNING: script(s) {missing} were running when the "
                      f"anchor was taken and are not now; the restore cannot restart "
                      f"them.  A recording started where the boot ends: replay it "
                      f"with --no-state.  Otherwise: has the boot reached gameplay? "
                      f"(replay.json boot_ready)", flush=True)
    elif not args.no_skip_intro:
        first = events[0]
        start_room = first.get("from") if first["kind"] == "room" else first["room"]
        print(f"[replay] skipping the intro to interactive room {start_room}...",
              flush=True)
        reach_interactive(client, room_addr, timeout=120.0,
                          target_room=start_room, step=step)
        if step is not None and step.read() == 2:
            armed_at_restore = True        # already parked: no opening arm

    rc = 0
    try:
        if args.step_gate:
            _seed_rng(client, args)
            policy = make_policy(args)
            if policy is not None:
                print(f"[replay] policy player ON for state-built menus "
                      f"(answer table at ${policy.str_addr:04x}, dialogue slot "
                      f"${policy.slot_addr:04x}, turn/ego/opponent/prompt at SCUMM64 "
                      f"Var[{policy.turn_var}]/[{policy.ego_var}]/[{policy.opp_var}]"
                      f"/[{policy.prompt_var}], options from Var[{policy.opt_var}]; "
                      f"progress bits: "
                      f"{', '.join(r['name'] for r in rs.progress_ranges()) or 'none'})",
                      flush=True)
            if event_model() == "input":
                rc = _dispatch_inputs(client, events, room_addr, step, args,
                                      pre_armed=armed_at_restore, loop_addr=loop_addr,
                                      anchor_obj=(bytes.fromhex(anchor["regions"]["obj_state"])
                                                  if anchor is not None else None))
                return rc
            rc = _dispatch_outcome(client, events, room_addr, step, args,
                                   pre_armed=armed_at_restore, loop_addr=loop_addr,
                                   anchor_path=anchor_path,
                                   anchor_obj=(bytes.fromhex(anchor["regions"]["obj_state"])
                                               if anchor is not None else None),
                                   policy=policy)
        elif args.time_anchor:
            _seed_rng(client, args)
            rc = _dispatch_time_anchored(client, events)
        else:
            _seed_rng(client, args)
            rc = _dispatch_state_gated(client, events, room_addr, args.event_timeout)
    finally:
        if args.warp:
            set_warp(client, False)
            print("[replay] warp OFF", flush=True)
        if args.keep and args.launch is not None:
            global KEEP_LAUNCHED
            KEEP_LAUNCHED = True
            if step is not None:
                try:
                    step.disable()          # free-running, playable
                except OSError:
                    pass
            print(f"[replay] --keep: VICE left running (proxy {args.host}:{args.port}, "
                  f"monitor :{args.port - 1}).  Record the next chunk with\n"
                  f"         python3 tools/emulator/replay_record.py scenarios/<next>.jsonl "
                  f"--port {args.port}\n"
                  f"         Kill it with: pkill -x x64sc; pkill -f vice_proxy.py",
                  flush=True)
        client.close()

    return rc


def wait_for_room(client: ProxyClient, room_addr: int, target: int,
                  timeout: float, poll: float = 0.1) -> Optional[int]:
    """Poll current_room until it becomes `target` (no cutscene-skipping —
    the room-event walk is what triggers the load). Returns target or None."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        room, _, _ = _read_state(client, room_addr, want_dlg=False)
        if room == target:
            return room
        time.sleep(poll)
    return None


class StepGate:
    """Drives the engine-side replay step-gate (`make DEBUG_STEP=1`).

    The engine parks ITSELF — it arms on our poke, runs until the previous
    event has settled, then stops the game's clock dead and waits.  That is
    the whole point: the park boundary is chosen by the game, so our polling
    latency adds no game frames, and two runs of one scenario idle for the
    same number of frames (and therefore consume the same number of RNG
    draws) no matter how slow the socket is.

    Gate values: 0 = free-running, 1 = armed, 2 = parked (engine writes it),
    3 = arm fresh (engine reloads the debounce and drops to 1).  The grace is a
    DEBOUNCE length: the engine reloads it whenever anything is still in
    flight -- a walk, speech, a cutscene, a queued sentence or a queued room
    load -- so the park happens only after that many consecutive idle frames.

    Both bytes live in MAIN's BSS at $F800+, so every access needs the
    monitor's `ram` bank — main() already leaves it selected.
    """

    def __init__(self, client: ProxyClient, gate_addr: int, grace_addr: int,
                 grace: int = 8, target_addr: int = 0, mode_addr: int = 0,
                 loop_addr: int = 0, park_tb_addr: int = 0):
        self.client, self.gate, self.grace_addr = client, gate_addr, grace_addr
        self.grace = grace
        self.target_addr, self.mode_addr = target_addr, mode_addr
        self.loop_addr = loop_addr
        # _dbg_step_park_tb: CIA1 TB latched by the engine on the frame it
        # parked.  0 = older engine; the read then falls back to the live
        # counter and over-counts by however long the park went unnoticed.
        self.park_tb_addr = park_tb_addr
        # GAME frames the machine has actually RUN since this gate was made:
        # CIA1 TB read at every release and again at every park, summed, so
        # the frames the CPU spends spinning in a park (wall clock, the
        # replayer thinking) are excluded.  This is the retry budget's clock.
        self.frames_run = 0
        self._tb_release = None
        self._wait_since = None     # wait_parked's overdue clock (see there)
        self._stall_t = 0.0
        self._stall_loop = None
        self.kicks = 0
        # Breakpoint park (setup_park_break): a VICE exec checkpoint on the
        # park's spin entry, so a light park is announced by VICE instead of
        # polled for.  `held`: the machine is stopped in the monitor at
        # that checkpoint (no `r` needed to enter it).
        self.bp_id = None
        self.bp_on = False
        self.held = False
        self.bp_hits = self.bp_false = self.bp_peeks = self.bp_missed = 0

    @property
    def frame_indexed(self) -> bool:
        return bool(self.target_addr and self.mode_addr and self.loop_addr)

    def read_loop(self) -> int:
        """Live perf_loop_count (the main-loop frame clock)."""
        self.client.begin_tx()
        try:
            halt(self.client)
            v = u16le(read_block(self.client, self.loop_addr,
                                 self.loop_addr + 1), 0)
            resume(self.client)
        finally:
            self.client.end_tx()
        return v

    def arm_at(self, target: int, writes: tuple = ()) -> None:
        """Arm a FRAME-INDEXED park: stop when perf_loop_count reaches `target`.

        This reproduces the recording's pacing, not just its order.  A
        settle-based park cannot land inside a timed window — the Scumm Bar
        kitchen door opens and shuts inside one cutscene, and the whole window
        is "busy" by construction — but replaying the recorded inter-event
        frame delta lands there without having to characterise the window at
        all.
        """
        target &= 0xFFFF
        self._wait_since = None
        self.client.begin_tx()
        try:
            self._enter()
            # `writes`: (addr, bytes) pokes made on the same halted machine
            # before the release (a mouse-path point's cursor).
            for addr, data in writes:
                write_bytes(self.client, addr, *data)
            self._tb_release = read_frame_counter(self.client)
            if self.mode_addr == self.target_addr + 2:    # one `>` for both
                write_bytes(self.client, self.target_addr,
                            target & 0xff, (target >> 8) & 0xff, 1)
            else:
                write_bytes(self.client, self.target_addr,
                            target & 0xff, (target >> 8) & 0xff)
                write_bytes(self.client, self.mode_addr, 1)
            write_bytes(self.client, self.gate, 3)
            resume(self.client)
        finally:
            self.client.end_tx()

    def arm(self, grace: Optional[int] = None) -> None:
        """Arm the gate — and release it if the engine is currently parked.

        `grace` overrides the debounce LENGTH for this arm only (the engine
        reloads its countdown from it on the gate==3 edge).  Used for the
        post-walk commit re-park, which wants a SHORT debounce: see
        dispatch_scene.

        One poke does both jobs: the park loop spins on `gate == 2`, so
        writing 1 drops it straight back into an armed, running frame.  The
        grace is rewritten every time because the engine counts it DOWN; it
        buys the injected event enough frames to show up in the settle flags
        before "settled" is believed.
        """
        # ONE halted transaction, like every other helper here.  `>` enters the
        # monitor implicitly, so writing without an explicit halt/resume pair
        # left the emulator HALTED until some later transaction happened to
        # issue `x` — the machine then only ran in the slivers between
        # wait_parked's polls, which is why --warp appeared to do nothing and
        # every event cost seconds of wall clock.
        self._wait_since = None
        self.client.begin_tx()
        try:
            halt(self.client)
            if self._tb_release is None:
                self._tb_release = read_frame_counter(self.client)
            if self.mode_addr:
                write_bytes(self.client, self.mode_addr, 0)   # settle-based
            write_bytes(self.client, self.grace_addr,
                        self.grace if grace is None else grace)
            write_bytes(self.client, self.gate, 3)   # 3 = arm FRESH
            resume(self.client)
        finally:
            self.client.end_tx()

    def mark_release(self) -> None:
        """Note the frame counter on a halted machine that is about to be
        released by someone else's poke (restore_state, request_load_slot)."""
        self._tb_release = read_frame_counter(self.client)

    def disable(self) -> None:
        self.client.begin_tx()
        try:
            self._enter()
            write_bytes(self.client, self.gate, 0)
            if self.bp_id is not None:
                # Remove the park checkpoint: with --keep a disabled one
                # would still be in the player's monitor session.
                self.client.cmd_collect(f"delete {self.bp_id}", prompts=1, timeout=2.0)
                self.bp_id, self.bp_on = None, False
            resume(self.client)
        finally:
            self.client.end_tx()

    def _enter(self) -> None:
        """Open a halted window: `r`, unless a checkpoint already stopped us."""
        if self.held:
            self.held = False
        else:
            halt(self.client)

    def setup_park_break(self, lbl: str) -> bool:
        """Find the park's spin entry in the running engine and set a
        (disabled) exec checkpoint there.  dbg_step.s: the gate's
        `lda #2 / sta _dbg_step_gate / jmp park`, and in `park` the
        instruction after `lda gate / cmp #2 / bne @out` runs exactly once
        per park, with the gate already 2 and park_tb latched.  The
        condition pins the bytes at the PC so code banked over the same
        address (KERNAL over HICODE, a ROM bank over MAIN) never stops."""
        if not (self.loop_addr and self.park_tb_addr):
            return False
        try:
            fr = lookup_addr(lbl, "_dbg_step_frame")
        except (KeyError, OSError):
            return False
        g = self.gate
        self.client.begin_tx()
        try:
            halt(self.client)
            code = read_block(self.client, fr, fr + 0xFF)
            pat = bytes([0xA9, 0x02, 0x8D, g & 0xFF, g >> 8, 0x4C])
            k = code.find(pat)
            ok = False
            if k >= 0:
                park = code[k + 6] | (code[k + 7] << 8)
                pk = read_block(self.client, park, park + 21)
                ok = (pk[0:3] == bytes([0xAD, 0x06, 0xDC]) and pk[3] == 0x8D
                      and pk[12:15] == bytes([0xAD, g & 0xFF, g >> 8])
                      and pk[15:17] == bytes([0xC9, 0x02]) and pk[17] == 0xD0
                      and pk[19] == 0xAD)
            if ok:
                spin = park + 19
                cond = " && ".join(f"(@cpu:${spin + i:04x} == ${b:02x})"
                                   for i, b in enumerate(pk[19:22]))
                out = self.client.cmd_collect(f"break ${spin:04x} if {cond}",
                                              prompts=1, timeout=5.0)
                m = re.search(rb"(?:BREAK|WATCH):\s*(\d+)", out)
                if m:
                    self.bp_id = int(m.group(1))
                    self.client.cmd_collect(f"disable {self.bp_id}", prompts=1, timeout=2.0)
            resume(self.client)
        finally:
            self.client.end_tx()
        return self.bp_id is not None

    def bp_enable(self, on: bool) -> None:
        """Arm/disarm the park checkpoint.  Off, every other park is polled
        as before (a hit would leave the machine stopped under a poller's
        `r`).  Leaves the machine running."""
        if self.bp_id is None or (on == self.bp_on and not self.held):
            return
        self.client.begin_tx()
        try:
            self._enter()
            if on != self.bp_on:
                self.client.cmd_collect(f"{'enable' if on else 'disable'} {self.bp_id}",
                                        prompts=1, timeout=2.0)
                self.bp_on = on
            resume(self.client)
        finally:
            self.client.end_tx()

    def release_hold(self) -> None:
        """Leave a checkpoint stop (the engine goes on spinning in its park)
        before anyone else opens a window with `r`."""
        if self.held:
            self.bp_enable(self.bp_on)

    def wait_parked_bp(self, timeout: float, light: dict) -> bool:
        """wait_parked() for an armed checkpoint: block on VICE's hit message
        (no polling, so the machine runs undisturbed), then read the park
        in the stopped window and STAY stopped (`held`) for the next arm.
        Called right after the arm's release, so rxbuf holds nothing of the
        hit yet.  Once a second without a hit, peek at the gate (`r`): a park whose hit message went missing
        costs a second, not the timeout."""
        deadline = time.time() + timeout
        c = self.client
        c.rxbuf.clear()
        while True:
            left = deadline - time.time()
            if left <= 0:
                return False
            hit = c.wait_for(ANY_HIT_RE, timeout=min(left, 1.0))
            if hit is not None:
                del c.rxbuf[: hit.end()]
                if c.wait_for(PROMPT_RE, timeout=2.0) is not None:
                    c.consume_through(PROMPT_RE)
                self.bp_hits += 1
            else:
                self.bp_peeks += 1
                c.begin_tx()
                try:
                    halt(c)
                finally:
                    c.end_tx()
            # Stopped now either way (the hit, or the peek's `r`).
            self.held = True
            v = self.read(light, held=True)
            if v == 2:
                if hit is None:
                    self.bp_missed += 1
                return True
            if hit is not None:
                self.bp_false += 1
            self.held = False
            c.begin_tx()
            try:
                resume(c)
            finally:
                c.end_tx()
            c.rxbuf.clear()

    def read(self, light: Optional[dict] = None, held: bool = False) -> int:
        """The gate byte.  `light` (a dict, filled only on a park): also read
        the pass counter and the room (`light["room_addr"]`) in the same
        halted window -- all a mouse-path park needs, at a tenth of
        _read_live's monitor commands."""
        self.client.begin_tx()
        try:
            if not held:
                halt(self.client)
            # gate .. park_tb are one DBGBSS block (dbg_step.s): one `m`.
            blk_hi = (self.park_tb_addr + 1
                      if self.park_tb_addr and 0 < self.park_tb_addr - self.gate < 16
                      else self.gate)
            blk = read_block(self.client, self.gate, blk_hi)
            v = blk[0]
            if v == 2 and light is not None:
                light["loop"] = u16le(read_block(self.client, self.loop_addr,
                                                 self.loop_addr + 1), 0)
                ra = light["room_addr"]
                light["room"] = read_block(self.client, ra, ra)[0]
            if v == 2 and self._tb_release is not None:
                # Parked: close the run window.  Wall-clock frames spent in
                # the park itself are not counted (next release re-reads).
                if self.park_tb_addr:
                    # Raw CIA1 TB counts DOWN; negate like read_frame_counter.
                    o = self.park_tb_addr - self.gate
                    raw = (blk[o:o + 2] if blk_hi != self.gate else
                           read_block(self.client, self.park_tb_addr,
                                      self.park_tb_addr + 1))
                    now = (-u16le(raw, 0)) & 0xFFFF
                else:
                    now = read_frame_counter(self.client)
                self.frames_run = (self.frames_run
                                   + ((now - self._tb_release) & 0xFFFF)) & 0xFFFF
                self._tb_release = None
            if not held:
                resume(self.client)
        finally:
            self.client.end_tx()
        return v

    def wait_parked(self, timeout: float = 30.0, poll: float = 0.03,
                    light: Optional[dict] = None):
        """Poll until the engine has parked itself.  Returns True, or False on
        timeout — which means the scenario never reached a settled state (a
        script still walking, talking, or stuck in a cutscene)."""
        # Every poll halts VICE for a monitor round trip.  On a loaded host
        # (three chain replays at once) the round trips grow until
        # the machine runs a few passes a minute between polls and a 60 s
        # timeout reads as a hang: all three chains "never parked" at
        # different events, one chain alone passed.  So: poll ever more
        # slowly while a park is overdue (the clock is kept across calls,
        # since the maze and cutscene loops wait in 1 s slices), and if the
        # main-loop counter has not moved for 5 s, send `x` again -- a resume
        # lost under load leaves the machine halted until some later
        # transaction (the comment at arm()).  Both are no-ops when the
        # engine parks promptly.
        deadline = time.time() + timeout
        now = time.time()
        if self._wait_since is None:
            self._wait_since, self._stall_t, self._stall_loop = now, now, None
        while time.time() < deadline:
            if self.read(light) == 2:
                self._wait_since = None
                return True
            now = time.time()
            late = now - self._wait_since
            if self.loop_addr and now - self._stall_t >= 5.0:
                lp = self.read_loop()
                if lp == self._stall_loop:
                    self.kicks += 1
                    resume(self.client)
                    print(f"[replay]   warn: no main-loop pass in {now - self._stall_t:.0f}s "
                          f"(loop {lp}); re-sent the monitor resume "
                          f"(kick {self.kicks})", flush=True)
                self._stall_t, self._stall_loop = now, lp
            time.sleep(poll if late < 2.0 else min(0.5, poll + late / 20.0))
        return False


def _arm_for_next(step: "StepGate", events: list, i: int, ev: dict) -> None:
    """Arm the gate for event i+1 (1-based i).

    Frame-indexed when both events carry a frame clock: the park target is the
    live perf_loop_count at THIS event's commit plus the recorded delta to the
    next one, so the replay reproduces the original inter-event pacing. The
    live count is read after the commit so the replayer's own pre-walk (which
    the original player never performed) stays out of the delta.

    Falls back to a settle-based park for recordings made before the frame
    clock was captured, or at the end of the list.
    """
    nxt = events[i] if i < len(events) else None
    if (step.frame_indexed and nxt is not None
            and ev.get("loop") is not None and nxt.get("loop") is not None):
        delta = (nxt["loop"] - ev["loop"]) & 0xFFFF
        if delta < 0x8000:                      # sane forward delta
            step.arm_at(step.read_loop() + delta)
            return
    step.arm()


EARLY_WALK_TOL = 2     # actor px; the "(no pre-walk: ego already there)" test


def _early_walk(client: ProxyClient, events: list, i: int, ev: dict, live: dict) -> str:
    """Start the NEXT event's pre-walk now, under frame-indexed pacing.

    A scene click is replayed as "walk to the recorded spot, park, commit",
    and every park/arm cycle costs game frames the recording never spent
    (the replayer polls the gate over a socket while the machine runs at
    warp).  The player's lock click in the jail landed 373 frames after the
    mug click; the replay's took ~800, and SC_065's pass-counted corrosion
    turned the grog into a wad in the difference (runs 30/31).
    So after a verb/inv event -- one that does not move the ego -- walk to
    where the recording's ego stood when the next scene click committed;
    the frame-indexed park then finds the ego in place and the click
    commits at once.  The engine would run the same walk at click time, so
    the state is unchanged, only its timing matches the recording.  The
    pending debug key must be consumed first: the walk shares its buffer."""
    if ev["kind"] not in ("verb", "inv") or i >= len(events):
        return ""
    # Not before the ego's FIRST action in a room: a room script may be
    # waiting for that first move -- the pond's LS_202 (room 40) spins on
    # getActorMoving(ego) and then brings Herman in with a cutscene and a
    # conversation; walked early, Herman arrived before the recorded "pick
    # up rope" click and the click found a menu (part 3 oars
    # event 200).  The engine runs the same walk at click time anyway.
    m = i - 1
    while m >= 0 and events[m]["kind"] in ("verb", "inv"):
        m -= 1
    if m >= 0 and events[m]["kind"] == "room":
        return ""
    nxt = events[i]
    ego = nxt.get("ego")
    if (nxt["kind"] != "scene" or not ego or ego[0] >= 0x8000
            or nxt["room"] != ev["room"] or nxt.get("cut")):
        return ""
    if (abs(live["ego"][0] - ego[0]) <= EARLY_WALK_TOL
            and abs(live["ego"][1] - ego[1]) <= EARLY_WALK_TOL):
        return ""
    if not wait_key_consumed(client):
        return ""
    dispatch_walk(client, ego[0], ego[1])
    return f"  early walk->({ego[0]},{ego[1]}) for event {i+1}"


def _sentence_probe(client: ProxyClient) -> str:
    """Var[107..110], the SCUMM mouse globals, scroll_x and the live script
    ids one pass after a sentence click (see the call site)."""
    client.begin_tx()
    try:
        halt(client)
        v = read_block(client, 0xCC20 + 2 * 107, 0xCC20 + 2 * 110 + 1)
        vals = [v[i] | (v[i + 1] << 8) for i in range(0, 8, 2)]
        mx = read_block(client, 0xCC20 + 2 * 72, 0xCC20 + 2 * 72 + 1)
        my = read_block(client, 0xCC20 + 2 * 112, 0xCC20 + 2 * 112 + 1)
        sx = read_block(client, SCROLL_X_ADDR, SCROLL_X_ADDR)[0]
        raw_ids = read_block(client, SCRIPT_ID_TABLE_ADDR, SCRIPT_ID_TABLE_ADDR + 15)
        ids = [i for i in raw_ids if i]
        # Slot records (7 B: pc lo/hi, state, wait type, delay lo/hi, bank)
        # for slots 0-7: state/wait tell a WAITING verb script from a dead one.
        recs = read_block(client, 0xCF31, 0xCF31 + 27) + read_block(client, 0x4060, 0x4060 + 27)
        slots = [f"{raw_ids[i]}:s{recs[7*i+2]}w{recs[7*i+3]}@{recs[7*i+1]:02x}{recs[7*i]:02x}"
                 for i in range(8) if raw_ids[i]]
        v0 = read_block(client, 0xCC20, 0xCC21)
        v100 = read_block(client, 0xCC20 + 200, 0xCC21 + 200)
        # Sentence pipeline mailboxes (one-deep, see verb_dispatch.s): the
        # doSentence snapshot, the pending flag, the deferred start command,
        # the startObject staging and the arg globals G20..G23.
        msg = read_block(client, VAR_HAVE_MSG, VAR_HAVE_MSG)[0]
        mbx = read_block(client, 0x19C3, 0x19C7).hex()
        pend = read_block(client, 0xCFE7, 0xCFE7)[0]
        cmd = read_block(client, 0x19C1, 0x19C1)[0]
        so = read_block(client, 0xCFAA, 0xCFAD).hex()
        soargs = read_block(client, 0xCFC0, 0xCFC5).hex()
        g20 = read_block(client, 0xCC48, 0xCC4F).hex()
        # The line on screen, when there is one (bmptext's string buffer):
        # names the branch a script took when it printed instead of acting.
        txt = ""
        if msg:
            raw = read_block(client, 0x0334, 0x0334 + 39).split(b"\0")[0]
            # bmptext stores C64 screen codes: 1-26 letters, $20-$3F as ASCII.
            txt = "".join(chr(64 + b) if 1 <= b <= 26 else (chr(b) if 32 <= b < 64 else
                          (chr(b + 32) if 65 <= b <= 90 else ".")) for b in raw)
            txt += " [" + raw[:12].hex() + "]"
        resume(client)
    finally:
        client.end_tx()
    return (f"probe+1: v107..110={vals} vmouse=({mx[0] | (mx[1] << 8)},{my[0] | (my[1] << 8)}) "
            f"scroll_x={sx} scripts={ids} slots={slots} msg={msg} mbx={mbx} pend={pend} "
            f"cmd={cmd} startobj={so}/{soargs} g20-23={g20} "
            f"v0={v0[0] | (v0[1] << 8)} v100={v100[0] | (v100[1] << 8)}"
            + (f" text={txt!r}" if txt else ""))


SCRIPT_ID_TABLE_ADDR = 0x1688     # romcall.h SCRIPT_ID_TABLE: 16 B, script id per slot


def _rng_step(client: ProxyClient, ev: dict, sync: bool) -> str:
    """Report (and optionally restore) the DEBUG_RNG stream position."""
    want = ev.get("rng")
    if sync and want is not None:
        got = write_rng_state_halted(client, want)
        return (f"  rng={want:02x}(synced)" if got == want
                else f"  rng=SYNC FAILED (wanted {want:02x})")
    live = read_rng_state_halted(client)
    if live is None:
        return ""
    if want is None:
        return f"  rng={live:02x}"
    return f"  rng={live:02x}" + ("" if live == want else f"!={want:02x}")


def _precondition_ok(ev: dict, kind: str, room: int, dlg) -> bool:
    """Does the live state match what `ev` was recorded under?

    Room for every kind; for a dialogue event also the live option set, so a
    choice can never be committed against a menu that has not been populated
    (or has been populated differently).
    """
    if room != ev["room"]:
        return False
    if kind == "dialogue":
        want = ev.get("dlg_choice_ids", [])
        n = len(want)
        return bool(dlg) and dlg[1] > 0 and list(dlg[2:2 + n]) == want
    return True


# ---------- policy player for state-built menus ---------------------------
#
# A menu built from game STATE (MI1's
# insult fight lists the insults/retorts learned so far, as dynamic text) is
# not replayable by index: the live list differs from the recorded one
# whenever the random fights before it went differently.  Such a menu is
# recognised engine-side (every msg id is MSG_ID_DYNAMIC) and PLAYED instead:
# answer the opponent's insult with a retort the live run has learned, attack
# with an insult whose answer it has not, page the window when the wanted
# entry is off it.  Every fact the policy uses (which Var[] holds the turn,
# the prompt, the per-option item; where the answer table lives) comes from
# game.json "replay.dynamic_menu" -- the policy code never names a game.

MSG_ID_DYNAMIC = rs.MSG_ID_DYNAMIC            # 254
DLG_PAGE_UP_ADDR = 0x0304                     # dialogue.h dlg_page_up_verb
DLG_PAGE_DOWN_ADDR = 0x0305                   # dialogue.h dlg_page_down_verb
DLG_KEEP_SCROLL_ADDR = 0x19A1                 # dialogue.h dlg_keep_scroll
DLG_DIRTY_ADDR = 0x19A0                       # dialogue.h dlg_dirty
VM_DIALOGUE_CMD_ADDR = 0xCF8D                 # romcall.h VM_DIALOGUE_CMD
VM_DLG_SLOT_ADDR = 0xCDBA                     # game_limits.h GS_DLG_SLOT_ADDR
STR29_ADDR = 0x1900                           # game.lbl _str29_buf


def menu_is_dynamic(dlg: Optional[bytes]) -> bool:
    """A populated menu whose every option is dynamic text."""
    if not dlg or len(dlg) < 14 or dlg[1] == 0:
        return False
    return all(m == MSG_ID_DYNAMIC for m in dlg[8:8 + min(dlg[1], 6)])


class MenuPolicy:
    """Decides a state-built menu from the live game state.  Pure game.json
    facts + the live Var[]/bit reads; see the module comment above."""

    MAX_PAGE_FLIPS = 24      # per decision: a list is at most ~20 entries wide

    def __init__(self, facts: dict, lbl: str, romcall_h: str, limits_h: str):
        dm = facts["dynamic_menu"]
        # SCUMM numbering in the manifest; the converter's remap decides
        # where each one lives in SCUMM64's Var[] (replay_state.scumm_var).
        self.opt_var = (rs.scumm_var(dm["option_item_base"])
                        + int(dm.get("option_item_offset", 0)))
        self.turn_var, self.ego_var, self.opp_var = (rs.scumm_var(dm["turn_var"]),
                                                     rs.scumm_var(dm["ego_var"]),
                                                     rs.scumm_var(dm["opponent_var"]))
        self.prompt_var = rs.scumm_var(dm["prompt_var"])
        self.mode_var = (rs.scumm_var(dm["fight_mode_var"])
                         if dm.get("fight_mode_var") is not None else None)
        self.fight_modes = {int(k): v for k, v in (dm.get("fight_modes") or {}).items()
                            if not str(k).startswith("_")}
        ans = dm.get("answers") or {}
        self.stride = int(ans.get("stride", 3))
        self.max_item = int(ans.get("max_item", 40))
        self.modes = dm["modes"]
        self.ranges = {r["name"]: r for r in rs.progress_ranges()}
        from replay_record import header_const, lookup_addr
        self.str_addr = STR29_ADDR
        sym = ans.get("string_buf_symbol")
        if sym:
            try:
                self.str_addr = lookup_addr(lbl, sym)
            except Exception:
                pass
        self.cmd_addr = int(header_const("VM_DIALOGUE_CMD", romcall_h, VM_DIALOGUE_CMD_ADDR))
        self.slot_addr = int(header_const("GS_DLG_SLOT_ADDR", limits_h, VM_DLG_SLOT_ADDR))
        self.page_flips = 0
        self.used_bits = {}
        for name, m in self.modes.items():
            if m.get("used_bits") is not None:
                self.used_bits[name] = int(m["used_bits"])

    # -- reads (one halted window) --------------------------------------
    def read(self, client: ProxyClient, dlg: bytes) -> dict:
        count = min(dlg[1], 6)
        client.begin_tx()
        try:
            halt(client)
            items = rs.read_vars_halted(client, self.opt_var, 6)[:count]
            prompt = rs.read_var_halted(client, self.prompt_var)
            turn = rs.read_var_halted(client, self.turn_var)
            ego = rs.read_var_halted(client, self.ego_var)
            opp = rs.read_var_halted(client, self.opp_var)
            fmode = rs.read_var_halted(client, self.mode_var) if self.mode_var else None
            packed = rs.read_packed_bits_halted(client) or b""
            table = read_block(client, self.str_addr,
                               self.str_addr + self.stride * (self.max_item + 1) - 1)
            pages = read_block(client, DLG_PAGE_UP_ADDR, DLG_PAGE_DOWN_ADDR)
            busy = read_block(client, self.cmd_addr, self.cmd_addr)[0] \
                or read_block(client, DLG_DIRTY_ADDR, DLG_DIRTY_ADDR)[0]
            resume(client)
        finally:
            client.end_tx()
        # The fight MODE decides who acts: a fixed menu kind, or "by_turn"
        # (whose turn it is, from the turn var).  The Sword Master's fight
        # is answer-only and leaves the turn var stale.
        mode = self.fight_modes.get(fmode, "by_turn") if fmode is not None else "by_turn"
        if mode == "by_turn":
            mode = None
            for name, m in self.modes.items():
                want = m.get("turn")
                if (want == "ego" and turn == ego) or (want == "opponent" and turn == opp):
                    mode = name
        elif mode not in self.modes:
            mode = None
        return {"items": items, "prompt": prompt, "turn": turn, "ego": ego, "opp": opp,
                "fight_mode": fmode,
                "mode": mode, "packed": packed, "table": table,
                "page_up": pages[0], "page_down": pages[1], "busy": bool(busy),
                "progress": rs.progress_from_packed(packed)}

    # -- pure decision ---------------------------------------------------
    def answers(self, st: dict, insult: int) -> set:
        """Items that answer `insult` per the live table.  Only values in the
        item range count: SCUMM64's createString is a no-op (ls.py), so the
        bytes SC_087 never writes keep whatever the buffer held before --
        173/176 were seen beside retort 4.  (Harmless to the
        game: SC_084 compares them against retort ids 1..21.)"""
        t, k = st["table"], self.stride
        lo = insult * k
        if not 0 <= insult <= self.max_item:
            return set()
        return {b for b in t[lo:lo + k] if 1 <= b <= self.max_item}

    def _learned(self, st: dict, range_name: str) -> set:
        return set(st["progress"].get(range_name, []))

    def _used(self, st: dict, mode: str, i: int) -> bool:
        b = self.used_bits.get(mode)
        return b is not None and rs._bit_set(st["packed"], b + i)

    def decide(self, st: dict, recorded_idx: Optional[int]):
        """-> ("choose", option index, note) | ("page", verb id, note)."""
        items = st["items"]
        mode = st["mode"]
        m = self.modes.get(mode) or {}
        learned = self._learned(st, m.get("items", "")) if m else set()
        target, why = None, ""
        if mode == "answer":
            valid = self.answers(st, st["prompt"])
            known = valid & learned
            if known:
                target = self._nearest(known, items)
                why = f"answer insult {st['prompt']} with retort {target}"
            else:
                why = (f"no learned retort answers insult {st['prompt']} "
                       f"(valid {sorted(valid) or '-'})")
        elif mode == "attack":
            cands = {i for i in learned if not self._used(st, mode, i)}
            for rule in m.get("prefer", []):
                if "opponent_is" in rule and st["opp"] != int(rule["opponent_is"]):
                    continue
                lo, hi = rule.get("items", [0, self.max_item])
                pool = {i for i in cands if lo <= i <= hi}
                if rule.get("answer_unlearned"):
                    ans_learned = self._learned(st, self.modes.get("answer", {}).get("items", ""))
                    pool = {i for i in pool if self.answers(st, i) - ans_learned}
                if pool:
                    target = self._nearest(pool, items)
                    why = f"attack with insult {target}" + (
                        " (its retort is unlearned)" if rule.get("answer_unlearned") else "")
                    break
            if target is None:
                why = "no learned, unused insult to attack with"
        else:
            why = (f"fight mode {st.get('fight_mode')}: turn Var[{self.turn_var}]="
                   f"{st['turn']} is neither ego ({st['ego']}) nor opponent ({st['opp']})")
        if target is not None:
            if target in items:
                self.page_flips = 0
                return "choose", items.index(target), why
            step = self._page_toward(st, target)
            if step is not None:
                return step
        # Fallback: a harmless default entry of this list, on this page if
        # there is one, else further down the list; never the give-up.
        fb = m.get("fallback_items")
        if fb:
            lo, hi = fb
            for k, it in enumerate(items):
                if lo <= it <= hi:
                    self.page_flips = 0
                    return "choose", k, why + f"; falling back to default item {it}"
            if items and items[-1] < lo:
                step = self._page_toward(st, lo)
                if step is not None:
                    return step
        self.page_flips = 0
        idx = recorded_idx if recorded_idx is not None and recorded_idx < len(items) else 0
        return "choose", idx, why + f"; falling back to option {idx}"

    @staticmethod
    def _nearest(pool: set, items: list):
        """Prefer an entry on the current page, else the lowest index (the
        lists are built in ascending item order, so paging is one-way)."""
        on_page = [i for i in items if i in pool]
        return on_page[0] if on_page else min(pool)

    def _page_toward(self, st: dict, target: int):
        items = st["items"]
        if not items or self.page_flips >= self.MAX_PAGE_FLIPS:
            return None
        if target < items[0] and st["page_up"]:
            self.page_flips += 1
            return "page", st["page_up"], f"page up (looking for item {target})"
        if target > items[-1] and st["page_down"]:
            self.page_flips += 1
            return "page", st["page_down"], f"page down (looking for item {target})"
        return None

    # -- firing ----------------------------------------------------------
    @staticmethod
    def fire_choice(client: ProxyClient, idx: int) -> None:
        client.begin_tx()
        try:
            halt(client)
            write_bytes(client, KBD_BUF_0, KEY_DLG, idx)     # '%' + option index
            write_bytes(client, KBD_KEYNUM, 1)
            resume(client)
        finally:
            client.end_tx()

    def fire_page(self, client: ProxyClient, verb: int) -> None:
        """What ui_commit_dialogue_page(verb) does (ui_core.c): clear the
        page, keep the scroll, post the arrow verb to the dialogue slot.
        No debug key exists for it (MAIN is full), so the tool does the
        three stores itself."""
        client.begin_tx()
        try:
            halt(client)
            write_bytes(client, DLG_STATE_LO + 1, 0)          # dlg_count = 0
            write_bytes(client, DLG_KEEP_SCROLL_ADDR, 1)
            write_bytes(client, self.slot_addr, verb & 0xFF, 0)
            resume(client)
        finally:
            client.end_tx()


ROOM_OBJECTS_PTR_ADDR = 0xCF18   # objects.h current_room_objects (lo/hi): RoomObject[] in bundle RAM


def _room_object_rect(client: ProxyClient, obj_id: int, max_records: int = 96):
    """(x, y, w, h) of `obj_id`'s LIVE hotspot in the current room, game
    units, from the RoomObject table (11-byte records: id u16, x u16, y u8,
    w u16, h u8, walk_x u16, walk_y u8; id 0 ends it).  drawObject
    repositions a hotspot at run time (gfx/conv_drawobj.s) -- the hell
    maze's layouts place their caves this way -- so the static objects.json
    rectangle is (0,0) for them and only this table knows where they are."""
    client.begin_tx()
    try:
        halt(client)
        p = u16le(read_block(client, ROOM_OBJECTS_PTR_ADDR, ROOM_OBJECTS_PTR_ADDR + 1), 0)
        blk = read_block(client, p, p + 11 * max_records - 1) if p else b""
        resume(client)
    finally:
        client.end_tx()
    for k in range(max_records):
        r = blk[11 * k: 11 * k + 11]
        if len(r) < 11:
            break
        oid = u16le(r, 0)
        if oid == 0:
            break
        if oid == obj_id:
            return (u16le(r, 2), r[4], u16le(r, 5), r[7])
    return None


def _maze_geometry(room: int, caves: set) -> dict:
    """{compact obj id: (vmx, vmy)} -- the centre of each cave hotspot of
    `room`, in SCUMM world coordinates (what a recorded click carries), from
    the converted room's objects.json."""
    import glob
    from game_paths import GamePaths
    hits = glob.glob(os.path.join(str(GamePaths().rooms), f"room_{room:03d}_*", "objects.json"))
    if not hits:
        raise OSError(f"no objects.json for room {room}")
    with open(hits[0]) as f:
        objs = json.load(f)
    # objects.json names an object by its SCUMM id where it has one, by the
    # compact id for the converter's synthetic ones; the facts (like the
    # recordings) use compact ids throughout.
    to_scumm = {}
    try:
        with open(os.path.join(str(GamePaths().base), "object_defs.json")) as f:
            for o in json.load(f):
                if o.get("scumm_id") is not None:
                    to_scumm[int(o["id"])] = int(o["scumm_id"])
    except (OSError, ValueError):
        pass
    by_id = {int(o.get("id", -1)): o for o in objs}
    geom = {}
    for c in caves:
        o = by_id.get(to_scumm.get(c, c)) or by_id.get(c)
        if o is None:
            continue
        w, h = int(o.get("width", 0)), int(o.get("height", 0))
        if int(o["x"]) == 0 and int(o["y"]) == 0:
            # Placed at run time by the layout scripts (the maze's caves):
            # no static spot to click -- the policy commits the sentence on
            # the object instead and lets the engine walk to it.
            geom[c] = None
        else:
            geom[c] = (int(o["x"]) + w // 2, max(0, int(o["y"]) + h // 2))
    return geom


def make_policy(args) -> Optional["MenuPolicy"]:
    facts = rs.replay_facts()
    if args.no_policy or not facts.get("dynamic_menu"):
        return None
    from replay_record import GAME_LIMITS_H_DEFAULT as limits_h
    try:
        return MenuPolicy(facts, args.lbl, args.romcall_h, limits_h)
    except (KeyError, ValueError, TypeError) as e:
        print(f"[replay] WARNING: game.json replay.dynamic_menu unusable ({e}); "
              f"state-built menus replay by index", flush=True)
        return None


# ---------- outcome-driven dispatch (the default for --step-gate) ---------
#
# A replay's job is to
# re-run the player's INTENT on a possibly different engine build.  Matching
# the recording's frame numbers is not just hard, it is wrong -- the engine's
# timing is the thing under test.  So: fire each event from a park, wait for
# its EFFECT, retry within a budget, and judge the run on game state (room,
# inventory, touched objects) with the RNG stream deliberately excluded.

UI_KINDS = ("scene", "verb", "inv", "dialogue", "click")


def _group_key(ev: dict):
    """Identity of a UI event for retry grouping (the dedupe key)."""
    k = ev["kind"]
    if k == "verb":
        return ("verb", ev["verb"])
    if k == "inv":
        return ("inv", ev["slot"], ev.get("obj"))
    if k == "scene":
        return ("scene", ev["obj"], ev["v107"], ev["v110"])
    if k == "dialogue":
        # Never grouped: the same option index in two consecutive MENUS is two
        # choices, not a retry, and a menu choice always has its effect.
        return ("dialogue", id(ev))
    if k == "click":
        return ("click", id(ev))      # never grouped: every walk click fires once
    return None


# Input model: how long an input recorded outside a cutscene waits for a
# live cutscene to end before it fires anyway (passes).
CUTSCENE_WAIT_PASSES = 1200
CLICK_TOL = 24       # SCUMM units; "the same spot" for two recorded walk clicks
REDIRECT_FRAMES = 150  # two walk clicks closer than this are one intent (the last)
# How far skip_ahead looks for the recorded state the live run already holds.
# Was 16: the jungle monkey's v2 recording has 21 raw events of missed gives
# (scene clicks on him while he was up the tree or had moved, plus walks)
# between the click a replay landed and the one that took, 17 after folding.
# The same-room / no-load / state-changed tests are what keep
# the match honest, not the horizon.
SKIP_AHEAD_HORIZON = 48


def _same_event(x: dict, y: dict) -> bool:
    """Fuzzy identity for retry-unit detection: exact for everything but a
    walk click, which matches within CLICK_TOL of the recorded world spot."""
    if x["kind"] != y["kind"]:
        return False
    if x["kind"] == "click":
        return (abs((x.get("vmx") or 0) - (y.get("vmx") or 0)) <= CLICK_TOL
                and abs((x.get("vmy") or 0) - (y.get("vmy") or 0)) <= CLICK_TOL)
    return _group_key(x) == _group_key(y)


def _preceding_click(events: list, i: int) -> Optional[int]:
    """Index of the nearest walk click before event i in the same room with
    nothing but UI events in between, else None."""
    m = i - 1
    while m >= 0 and events[m]["kind"] in UI_KINDS and events[m]["room"] == events[i]["room"]:
        if events[m]["kind"] == "click":
            return m
        m -= 1
    return None


def _sentence_start(events: list, i: int) -> Optional[int]:
    """Index of the verb click that opened the two-object sentence event i
    completes, else None.  An `inv`/`scene` recorded with Var[110] != 0
    ("Use X with" pending) only has its effect because an earlier verb click
    and first-object click are still pending in SC_004; retrying it alone
    re-clicks the second object with no sentence to complete (the grog pour
    in room 34).  The unit is the verb, every inventory/walk
    click after it, and this event; a scene click or a dialogue in between
    means the sentence was already spent."""
    ev = events[i]
    if ev["kind"] not in ("inv", "scene") or not ev.get("v110"):
        return None
    m = i - 1
    while m >= 0 and events[m]["kind"] in ("verb", "inv", "click") \
            and events[m]["room"] == ev["room"]:
        if events[m]["kind"] == "verb":
            return m if events[m]["verb"] == ev["v107"] else None
        m -= 1
    return None


def _state_sig(inv, table: Optional[bytes], touched: set):
    """What compare_state scores hard, as a hashable value: inventory and the
    state/owner of the touched objects.  None when the data is missing."""
    if inv is None:
        return None
    objs = tuple((c, table[2 * c], table[2 * c + 1]) for c in sorted(touched)
                 if table is not None and 2 * c + 1 < len(table))
    return (frozenset(inv), objs)


def settle_report(client: ProxyClient, room_addr: int, lbl: str) -> str:
    """Why is the engine not parking?  The inputs of dbg_step_settled()
    (game.c) plus the flags around them, read halted, for the timeout
    message -- a 30 s non-park is otherwise a blank wall."""
    try:
        walking = lookup_addr(lbl, "_walking")
    except (KeyError, OSError):
        walking = None
    client.begin_tx()
    try:
        halt(client)
        v = {}
        v["room"] = read_block(client, room_addr, room_addr)[0]
        v["walking"] = read_block(client, walking, walking)[0] if walking else None
        v["pend_walk"] = read_block(client, 0xCF65, 0xCF65)[0]
        v["msg"] = read_block(client, VAR_HAVE_MSG, VAR_HAVE_MSG)[0]
        v["pend_sentence"] = read_block(client, 0xCFE7, 0xCFE7)[0]
        v["pend_room"] = read_block(client, 0xCF60, 0xCF60)[0]
        v["sentence_cmd"] = read_block(client, 0x19C1, 0x19C1)[0]
        f = read_block(client, VM_CUTSCENE_ACTIVE, VM_OVERRIDE_ACTIVE)
        v["cut"], v["ovr"] = f[0], f[1]
        v["dlg_mode"] = read_block(client, DLG_MODE, DLG_MODE)[0]
        v["ego"] = (u16le(read_block(client, ACTOR_X_ADDR, ACTOR_X_ADDR + 1), 0),
                    u16le(read_block(client, ACTOR_Y_ADDR, ACTOR_Y_ADDR + 1), 0))
        v["verb_script"] = u16le(read_block(client, VAR_VERB_SCRIPT, VAR_VERB_SCRIPT + 1), 0)
        # The gate itself: a settled engine that never parks is either not
        # armed (gate 0), still counting (count > 0 under grace) or waiting
        # for a frame target (mode 1) -- tell them apart.
        try:
            g = lookup_addr(lbl, "_dbg_step_gate")
            v["gate"] = read_block(client, g, g)[0]
            c = lookup_addr(lbl, "_dbg_step_count")
            v["count"] = read_block(client, c, c)[0]
            m = lookup_addr(lbl, "_dbg_step_mode")
            v["mode"] = read_block(client, m, m)[0]
            # Mode 1 waits for perf_loop_count to reach the target: print
            # both, so a FROZEN clock (a yield-free script loop, the VM-hang
            # signature) reads differently from a target still ahead.
            t = lookup_addr(lbl, "_dbg_step_target")
            v["target"] = u16le(read_block(client, t, t + 1), 0)
            lp = lookup_addr(lbl, "_perf_loop_count")
            v["loop"] = u16le(read_block(client, lp, lp + 1), 0)
        except (KeyError, OSError, IOError):
            pass
        resume(client)
    finally:
        client.end_tx()
    # The VM's slots as well: a frozen loop counter with every settle input
    # idle is a yieldless script loop (feedback_vm_hang_yieldless_loop_signature),
    # and the slot list says WHICH script spins (chain run 7, event 380:
    # a cannibal-village dialogue choice).
    loop2 = None
    try:
        loop_addr = lookup_addr(lbl, "_perf_loop_count")
        # Let the machine run a while first: a pass can take a large fraction
        # of a second (room 31 runs ~5/s), so two reads milliseconds apart
        # called a slow game FROZEN.
        time.sleep(1.0)
        client.begin_tx()
        try:
            halt(client)
            loop2 = u16le(read_block(client, loop_addr, loop_addr + 1), 0)
            resume(client)
        finally:
            client.end_tx()
    except (KeyError, OSError):
        pass
    tail = ""
    if loop2 is not None and v.get("loop") is not None:
        tail = (f" loop_now={loop2}"
                + (" (FROZEN: a VM hang, not a wait)" if loop2 == v["loop"] else ""))
    try:
        tail += " " + _sentence_probe(client)
    except Exception as e:      # diagnostics only
        tail += f" (probe failed: {e})"
    return " ".join(f"{k}={val}" for k, val in v.items()) + tail


def _read_live(client: ProxyClient, room_addr: int, want_dlg: bool = False,
               loop_addr: int = 0) -> dict:
    """One halted read of everything compare_state() scores, plus the
    cutscene flags, ego, frame clock and RNG position."""
    client.begin_tx()
    try:
        halt(client)
        room = read_block(client, room_addr, room_addr)[0]
        flags = read_block(client, VM_CUTSCENE_ACTIVE, VM_OVERRIDE_ACTIVE)
        dlg = read_block(client, DLG_STATE_LO, DLG_STATE_HI) if want_dlg else None
        obj = rs.read_obj_halted(client)
        ex = u16le(read_block(client, ACTOR_X_ADDR, ACTOR_X_ADDR + 1), 0)
        ey = u16le(read_block(client, ACTOR_Y_ADDR, ACTOR_Y_ADDR + 1), 0)
        loop = (u16le(read_block(client, loop_addr, loop_addr + 1), 0)
                if loop_addr else None)
        cs = read_block(client, VAR_CURSORSTATE, VAR_USERPUT)     # $CC88..$CC8A
        vs = u16le(read_block(client, VAR_VERB_SCRIPT, VAR_VERB_SCRIPT + 1), 0)
        walking = (read_block(client, WALKING_ADDR, WALKING_ADDR)[0]
                   if WALKING_ADDR else 0)
        loads = (read_block(client, ROOM_LOADS_ADDR, ROOM_LOADS_ADDR)[0]
                 if ROOM_LOADS_ADDR else None)
        progress = rs.read_progress_halted(client)
        watch = _eval_watches(client) if WATCHES else None
        rng = read_rng_state(client)
        resume(client)
    finally:
        client.end_tx()
    live = {"loads": loads, "room": room, "cut": flags[0], "ovr": flags[1], "dlg": dlg,
            "obj": obj, "inv": rs.inv_of(obj), "ego": [ex, ey],
            "loop": loop, "rng": rng, "verb_script": vs, "progress": progress,
            "walking": walking,
            "cursor_on": refcount_on(cs[0]), "userput_on": refcount_on(cs[2])}
    if watch is not None:
        _report_watches(watch, live)
    return live


# --watch: named SCUMM globals / bits printed whenever they change at a park.
# A generic probe for "when did this flag flip" questions (the jail's crew
# flags and the intermission guard) -- cheaper than reasoning
# backwards from a stuck machine.
WATCHES: list = []          # [(label, kind, number)]
# Object ids whose state the room's scripts toggle on their own (see the
# --drop-events block in main): never scored strictly.
AMBIENT_OBJS: set = set()
ROOM_LOADS_ADDR = 0            # game.c dbg_room_loads (DEBUG_STEP), resolved from the .lbl
_watch_last: dict = {}


def _eval_watches(client: ProxyClient) -> dict:
    out = {}
    packed = None
    for label, kind, num in WATCHES:
        if kind == "var":
            out[label] = rs.read_var_halted(client, rs.scumm_var(num))
        elif kind == "byte":
            out[label] = f"${read_block(client, num, num)[0]:02X}"
        else:
            if packed is None:
                base = rs.packed_bit_base()
                packed = read_block(client, base, base + 72) if base else b""
            out[label] = int(rs._bit_set(packed, num))
    return out


def _report_watches(values: dict, live: dict) -> None:
    changed = {k: v for k, v in values.items() if _watch_last.get(k) != v}
    if changed:
        print("[replay]   watch: " + ", ".join(f"{k}={v}" for k, v in changed.items())
              + f"  (room {live['room']}, cut={live['cut']})", flush=True)
        _watch_last.update(changed)


def _pre_ok(ev: dict, live: dict, ctx: Optional[dict] = None) -> bool:
    """Is the live park a place `ev` can be fired from?  Same room; not inside
    a cutscene unless the event was recorded inside one; for a dialogue
    choice, the live menu holds the recorded options.  `ctx["dlg_vs"]` is
    the live VAR_VERB_SCRIPT seen when the last dialogue choice in this room
    was fired: for a recording WITHOUT the verb_script field, a later
    non-dialogue event waits until the conversation has handed clicks back."""
    if live["room"] != ev["room"]:
        return False
    if (ctx and ctx.get("dlg_vs") is not None and ev["kind"] != "dialogue"
            and ev.get("verb_script") is None
            and live.get("verb_script") == ctx["dlg_vs"]):
        return False
    if live["cut"] and not ev.get("cut"):
        return False
    # The player clicked with the cursor VISIBLE: a conversation hides it
    # between the menu and its last line (Fester in the alley), and a click
    # fired in that gap walks the ego out mid-dialogue.  Old recordings have
    # no field; an event recorded with the cursor hidden (an interactive
    # cutscene) constrains nothing.
    if ev.get("cursor_on") and "cursor_on" in live and not live["cursor_on"]:
        return False
    # Who owns clicks.  A conversation installs its own verb script for its
    # whole duration (MI1 LS_216: VAR_VERB_SCRIPT = 14 until the last line),
    # and the engine keeps the cursor visible meanwhile, so this is the one
    # signal that separates "Fester is still talking" from "idle in the
    # alley".  The recorded value at the click is what the player saw.
    if (ev.get("verb_script") is not None and live.get("verb_script") is not None
            and ev["verb_script"] != live["verb_script"]
            and not (ev.get("_next_vs") is not None and ev["_next_vs"] == live["verb_script"])):
        # `_next_vs`: the verb script the NEXT non-dialogue event in this
        # room was recorded under.  A click that lands within a few frames
        # of a room load is recorded under the previous value (the Scumm
        # Bar's own script 202 installs on entry; the player's first click
        # back from the kitchen came 84 frames after the load and read 4),
        # and a replay that parks after the entry can never see it again.
        # The recording shows the value was transient, so accept the live
        # one.  A conversation's script is never accepted this way: the
        # next event would be a dialogue, which sets no `_next_vs`.
        return False
    if ev["kind"] == "dialogue":
        dlg = live.get("dlg")
        if not dlg or dlg[1] == 0:
            return False
        # The recorded LINE must be on offer.  Matching the whole menu by
        # slot ids was both too weak (every 4-option menu has ids 120..123)
        # and too strong (the insult fight lists learned insults in whatever
        # order they were learned); the chosen message id is what the player
        # actually picked.  Old recordings without msg ids keep the slot test.
        msg = ev.get("msg_id")
        if msg == MSG_ID_DYNAMIC:
            # A state-built menu: the live list is whatever the live run has
            # learned, so the recorded slot ids say nothing.  Any dynamic
            # menu is the place to be; the policy player picks the option.
            return menu_is_dynamic(dlg)
        if msg is not None and msg not in DLG_MSG_SENTINELS and len(dlg) >= 14:
            live_msgs = list(dlg[8:8 + min(dlg[1], 6)])
            return msg in live_msgs or menu_renumbered(ev, dlg)
        want = ev.get("dlg_choice_ids", [])
        return list(dlg[2:2 + len(want)]) == want
    return True


def menu_renumbered(ev: dict, dlg) -> bool:
    """The live menu is the recorded one under another input's message
    numbering (a translated release, plan_vanilla_and_recipes M8: MI1 IT's
    room 35 and 28 menus are the English ids + 1).  True when it has the
    recorded option slots and its message ids are the recorded ones shifted
    by one constant other than 0."""
    rec = [m for m in (ev.get("dlg_msg_ids") or []) if m not in DLG_MSG_SENTINELS]
    if not rec or not dlg or len(dlg) < 14:
        return False
    live = [m for m in list(dlg[8:8 + min(dlg[1], 6)]) if m not in DLG_MSG_SENTINELS]
    if len(live) != len(rec):
        return False
    want = ev.get("dlg_choice_ids") or []
    if want and list(dlg[2:2 + len(rec)]) != list(want[:len(rec)]):
        return False
    shifts = {a - b for a, b in zip(live, rec)}
    return len(shifts) == 1 and shifts != {0}


def _read_named_vars(client: ProxyClient, svars: dict) -> dict:
    """{name: value} of game.json replay.snapshot_vars, one halted read each."""
    if not svars:
        return {}
    out = {}
    client.begin_tx()
    try:
        halt(client)
        for k, v in svars.items():
            a = rs.GLOBALS_BASE + 2 * v
            out[k] = u16le(read_block(client, a, a + 1), 0)
        resume(client)
    finally:
        client.end_tx()
    return out


def _input_handover(client: ProxyClient, events: list, i: int, live: dict, args) -> None:
    """A chain checkpoint in an input-model replay: start the next recording
    from the world its own session saw, like _dispatch_outcome's hand-over --
    obj_state differences (never inventory) from its first event's obj_base,
    and game.json replay.handover_vars from its anchor (Loom: the draft
    table, rolled per playthrough in room 1)."""
    nxt_src = events[i + 1].get("_src")
    nxt = [e for e in events[i + 1:] if e.get("_src") == nxt_src]
    first_p = next((e["progress"] for e in nxt if e.get("progress")), None)
    if first_p and live.get("progress") is not None:
        for line in rs.rebase_progress(nxt, first_p, live["progress"]):
            print(f"[replay]   {line}", flush=True)
    writes = []
    nxt_base = nxt[0].get("obj_base") if nxt else None
    if nxt_base and live.get("obj") is not None:
        patches, notes = rs.handover_object_patches(live["obj"], bytes.fromhex(nxt_base))
        for line in notes:
            print(f"[replay]   {line}", flush=True)
        writes += [(rs.OBJ_STATE_ADDR + 2 * oid, (st, ow)) for oid, (st, ow) in patches.items()]
    var_ranges = rs.handover_var_ranges()
    if var_ranges and nxt_src is not None and nxt_src < len(args.input_paths):
        path = os.path.splitext(args.input_paths[nxt_src])[0] + ".state.json"
        try:
            anc = bytes.fromhex(rs.load_anchor(path)["regions"]["vars"])
        except (OSError, ValueError, KeyError):
            anc = None
            print(f"[replay]   hand-over: no Var[] anchor at {path}; handover_vars "
                  f"not reconciled", flush=True)
        if anc:
            client.begin_tx()
            try:
                halt(client)
                lives = [rs.read_vars_halted(client, r["first"], r["count"]) for r in var_ranges]
                resume(client)
            finally:
                client.end_tx()
            for r, lv in zip(var_ranges, lives):
                vp, vn = rs.handover_var_patches(r, lv, anc)
                for line in vn:
                    print(f"[replay]   {line}", flush=True)
                writes += [(rs.GLOBALS_BASE + 2 * v, (val & 0xFF, (val >> 8) & 0xFF))
                           for v, val in vp.items()]
    if writes:
        client.begin_tx()
        try:
            halt(client)
            for addr, data in writes:
                write_bytes(client, addr, *data)
            resume(client)
        finally:
            client.end_tx()


ROOM_WATCH = 4           # passes between room checks while a load is awaited


def _dispatch_inputs(client: ProxyClient, events: list, room_addr: int,
                     step: "StepGate", args, pre_armed: bool = False,
                     loop_addr: int = 0, anchor_obj: Optional[bytes] = None) -> int:
    """_dispatch_inputs_gated with the park checkpoint armed: every park in
    it is announced by VICE (StepGate.wait_parked_bp), none is polled."""
    if step is not None and step.bp_id is not None:
        step.bp_enable(True)
    try:
        return _dispatch_inputs_gated(client, events, room_addr, step, args,
                                      pre_armed, loop_addr, anchor_obj)
    finally:
        if step is not None and step.bp_id is not None:
            step.bp_enable(False)


def _dispatch_inputs_gated(client: ProxyClient, events: list, room_addr: int,
                           step: "StepGate", args, pre_armed: bool = False,
                           loop_addr: int = 0, anchor_obj: Optional[bytes] = None) -> int:
    """Replay a recording made under game.json replay.event_model "input"
    (Loom): every event is one ui_send_scumm_input call, re-issued through
    the '^' key, FRAME-INDEXED -- each input fires at the recorded
    perf_loop_count delta from the previous one.  That is also what keeps a
    double-click a double-click: the game decides it (Loom SC_6: a second
    click within 40 ticks and a few pixels of the first), the delta is
    reproduced exactly, and a park costs the game no frames.

    `room` events are observations (the load is an effect of an earlier
    input; there is no proximity walk to repeat).  Before each input the
    live room must match the recorded one -- stepped forward within the
    game-frame budget -- and the state yardstick must agree.  The MI1 event
    machinery (sentence vars, retry units, dialogue detours) is not used:
    nothing here writes a game's globals."""
    from replay_record import snapshot_vars
    if step is None or not step.frame_indexed:
        print("[replay] ERROR: an event_model \"input\" recording replays with "
              "--step-gate --frame-indexed on a `make DEBUG_STEP=1` build", flush=True)
        return 2
    svars = snapshot_vars()
    n = len(events)
    expected = rs.expected_obj_tables(events, anchor_obj)
    touched: set = set()

    def diverged(msg: str, d=None) -> int:
        if d is not None:
            for line in d.lines():
                print(line, flush=True)
        print(f"[replay] RESULT: DIVERGED {msg}", flush=True)
        return 1

    st = {"pending": False}   # a key is in the buffer, not yet consumed

    def park(timeout: float) -> Optional[dict]:
        st["pending"] = False     # every park follows a release
        if step.bp_on:
            ok = step.wait_parked_bp(timeout, {"room_addr": room_addr})
            step.release_hold()
        else:
            ok = step.wait_parked(timeout=timeout)
        if not ok:
            return None
        return _read_live(client, room_addr, False, loop_addr)

    def budget_for(ev: dict, prev: Optional[dict]) -> Optional[int]:
        if (prev is None or prev.get("frames") is None or ev.get("frames") is None
                or prev.get("_src") != ev.get("_src")):
            return None
        return int(((ev["frames"] - prev["frames"]) & 0xFFFF) * args.retry_factor) \
            + args.retry_margin

    def step_until_room(room: int, live: dict, budget: Optional[int], what: str):
        """Step forward (8 passes a park) until the live room is `room`."""
        f0 = step.frames_run
        t_end = time.time() + max(args.event_timeout, 600.0)
        while live["room"] != room:
            used = (step.frames_run - f0) & 0xFFFF
            if (budget is not None and used >= budget) or time.time() > t_end:
                return None, used
            step.arm_at(step.read_loop() + 8)
            live = park(args.event_timeout)
            if live is None:
                return None, used
        return live, (step.frames_run - f0) & 0xFFFF

    if not pre_armed and step.read() != 2:
        step.arm()
    live = park(args.event_timeout)
    if live is None:
        return diverged("before the first event: the engine never parked")
    # d = live pass - recorded pass (perf_loop_count at the top of a pass).
    # A recording made from the boot's own wait room replays from the boot
    # pass-exact (d = 0, main() parked us at the first recorded pass);
    # otherwise d is known from the first fired input on.  Inputs are
    # recorded post-increment (L = pass + 1), path points and parks at the
    # pass itself.
    d = getattr(args, "boot_offset", None)
    path_late = 0

    watch = None             # room the next event waits for (a `room` event)

    def arm_to(tgt: int):
        """Park at live pass `tgt` if it is strictly ahead; return live.
        While a room load is awaited, get there ROOM_WATCH passes at a time
        and stop in that room: a cutscene may load it, and leave it, before
        the recorded pass (its passes cost more frames than the recording's,
        so it takes fewer of them), and jumping to `tgt` steps over it."""
        nonlocal live
        while live is not None:
            ahead = (tgt - (live.get("loop") or 0)) & 0xFFFF
            if not 0 < ahead < 0x8000:
                break
            if watch is not None and live["room"] == watch:
                break
            step.arm_at((live["loop"] + min(ahead, ROOM_WATCH)) & 0xFFFF
                        if watch is not None else tgt)
            live = park(args.event_timeout)
        return live

    def run_path(ev):
        """Re-poke the mouse where it went before this event (the DEBUG_STEP
        cursor-path ring, replay_record `path`): Loom hovers every pass."""
        nonlocal live, path_late
        if d is None:
            return True
        # A path point needs only the pass and the room, so it parks LIGHT
        # (StepGate.read(light)) instead of through _read_live, and its cursor
        # poke rides on the next point's arm (one halted window: poke, arm,
        # release).  `live` is completed with a full read before the event.
        poke = ()

        def flush():
            if poke:
                client.begin_tx()
                try:
                    step._enter()
                    for addr, data in poke:
                        write_bytes(client, addr, *data)
                    resume(client)
                finally:
                    client.end_tx()

        def full():
            nonlocal live
            if live.get("_light"):
                live = _read_live(client, room_addr, False, loop_addr)

        for c, x, y in ev.get("path") or []:
            tgt = (c + d) & 0xFFFF
            ahead = ((tgt - (live.get("loop") or 0)) & 0xFFFF)
            if 0 < ahead < 0x8000:
                if watch is not None:
                    flush()
                    poke = ()
                    step.release_hold()
                    full()
                    if arm_to(tgt) is None:
                        return False
                    if live["room"] == watch:
                        return True         # the room came first
                else:
                    step.arm_at(tgt, poke)
                    poke = ()
                    st["pending"] = False   # every park follows a release
                    light = {"room_addr": room_addr}
                    ok = (step.wait_parked_bp(args.event_timeout, light) if step.bp_on
                          else step.wait_parked(timeout=args.event_timeout, light=light))
                    if not ok:
                        step.release_hold()
                        live = None
                        return False
                    live = dict(live, loop=light["loop"], room=light["room"],
                                _light=True)
            elif ahead != 0:
                path_late += 1
            if st["pending"]:
                continue        # never move the cursor under a queued input
            poke = ((CURSOR_X_ADDR, (x & 0xff, (x >> 8) & 0xff)),
                    (CURSOR_Y_ADDR, (y & 0xff, 0)))
        flush()
        step.release_hold()
        full()
        return True

    prev = None
    for i, ev in enumerate(events):
        kind = ev["kind"]
        tag = f"{i+1}/{n}"
        if ev.get("_src") != (prev or ev).get("_src"):
            d = None                      # a chained recording's clock is its own
        watch = ev["room"] if (kind == "room" and d is not None
                               and live["room"] != ev["room"]) else None
        if not run_path(ev):
            return diverged(f"before event {tag}: the engine never parked on the mouse path")
        if kind == "end":
            step.arm()
            live = park(args.event_timeout)
            if live is None:
                return diverged(f"at the end state: the engine never parked")
            d = rs.compare_state(ev, expected[i], live, touched, args.strict_objs,
                                 checkpoint=i + 1 < n)
            for line in d.lines():
                print(line, flush=True)
            if not d.ok:
                return diverged(f"at the END STATE (event {tag})")
            if i + 1 < n:
                print(f"[replay] checkpoint {tag} OK: room {live['room']}", flush=True)
                _input_handover(client, events, i, live, args)
                touched.clear()
                d = None
                prev = ev
                continue
            if step.bp_id is not None:
                print(f"[replay] park checkpoint: {step.bp_hits} hits, {step.bp_false} false, "
                      f"{step.bp_peeks} peeks, {step.bp_missed} missed", flush=True)
            step.disable()
            print(f"[replay] RESULT: PASS — {n} events, end state matches "
                  f"(room {live['room']}, {len(live['inv'])} inventory items)", flush=True)
            return 0
        if kind == "room":
            if d is not None and ev.get("loop") is not None:
                tgt = (ev["loop"] - 1 + d) & 0xFFFF
                arm_to(tgt)
                early = (tgt - live["loop"]) & 0xFFFF if live is not None else 0
                if watch is not None and 0 < early < 0x8000:
                    # Loaded ahead of the recorded pass: the load carries the
                    # timeline, what follows keeps its distance from it.
                    print(f"[replay]   room {watch} loaded {early} passes early", flush=True)
                    d = (d - early) & 0xFFFF
                watch = None
                if live is None:
                    return diverged(f"at event {tag} (room {ev.get('from')}→{ev['room']}): "
                                    f"the engine never parked")
            got, used = step_until_room(ev["room"], live, budget_for(ev, prev), "room")
            if got is None:
                return diverged(f"at event {tag}: room {ev['room']} never loaded (live "
                                f"room {live['room']} after {used} game frames)",
                                rs.compare_state(ev, expected[i], live, touched))
            live = got
            if d is None and ev.get("loop") is not None and live.get("loop") is not None:
                # No clock yet (a recording that opens with its room load, as
                # one cut at the entry does): the load starts the timeline, so
                # the inputs after it keep their distance from it -- room
                # scripts run on time from the entry (MI2's cartographer and
                # his monocle cycle).
                # +1: the same convention as an input's offset (fired at
                # ev.loop - 1 + d); without it the first input lands one pass
                # early (13 passes after the cartographer's room load, 14
                # recorded), which is enough to move a random draw across a
                # --rng-sync and flip his monocle cycle.
                d = (live["loop"] + 1 - ev["loop"]) & 0xFFFF
            print(f"[replay] {tag} room {ev.get('from')}→{ev['room']}  observation "
                  f"(live loop {live['loop']})", flush=True)
            prev = ev
            continue
        if kind not in ("input", "dialogue"):
            print(f"[replay] {tag} kind {kind!r} in an input-model recording; skipping",
                  flush=True)
            prev = ev
            continue
        # Pace: park at the recorded pass.  Strictly ahead only (arm_to): the
        # release that follows an arm runs the rest of the parked pass, so
        # re-arming at the pass we are parked on costs one pass per event
        # (measured: SC_6's timer drifted 33/38/44/49 -> 34/40/47/53).
        same_pass = False
        if d is not None and ev.get("loop") is not None:
            tgt = (ev["loop"] - 1 + d) & 0xFFFF
            arm_to(tgt)
            if live is None:
                return diverged(f"before event {tag}: the engine never parked")
            if st["pending"] and live.get("loop") == tgt:
                # Two inputs on ONE recorded pass (a click and a key taken by
                # the same handle_input): the '^' injection is a one-key
                # buffer with fixed argument bytes, so dispatching this one
                # now overwrote the previous before the engine read it --
                # pre-flight 115/116: the room-3 exit click was
                # lost under key 119.  Let one pass consume the queued input
                # first; this one fires a pass late, and `d` is left as it was
                # so the rest of the timeline does not shift with it.
                step.arm_at((live["loop"] + 1) & 0xFFFF)
                live = park(args.event_timeout)
                if live is None:
                    return diverged(f"before event {tag}: the engine never parked")
                same_pass = True
        elif st["pending"]:
            step.arm()                    # no clock yet: release, settle-park
            live = park(args.event_timeout)
            if live is None:
                return diverged(f"before event {tag}: the engine never parked")
        late = 0
        if live["room"] != ev["room"]:
            got, late = step_until_room(ev["room"], live, budget_for(ev, prev), "input")
            if got is None:
                return diverged(f"before event {tag} ({kind} {ev.get('area', ev.get('dlg_index'))} in room "
                                f"{ev['room']}): live room {live['room']} after {late} "
                                f"more game frames. Last good event: {i}/{n}.",
                                rs.compare_state(ev, expected[i], live, touched))
            live = got
        if args.wait_state and expected[i] is not None and live.get("obj") is not None:
            # --wait-state N: the objects this input changes (the next
            # event's obj_changes) must be in their recorded state first;
            # step up to N passes for it.  A timer-driven object -- MI2's
            # cartographer puts his monocle down on random frame delays
            # (room 8 LS_203) -- is then picked up when the recording did,
            # not one cycle out of phase.  The timeline shifts
            # with the wait (d is re-derived at the dispatch below).
            nxt_ch = (events[i + 1].get("obj_changes") or {}) if i + 1 < n else {}
            rel = [int(k) for k in nxt_ch]
            def _off(lv):
                o, e = lv["obj"], expected[i]
                return [c for c in rel if 2 * c + 1 < min(len(o), len(e))
                        and o[2 * c:2 * c + 2] != e[2 * c:2 * c + 2]]
            waited = 0
            while _off(live) and waited < args.wait_state:
                step.arm_at((live["loop"] + 1) & 0xFFFF)
                live = park(args.event_timeout)
                if live is None:
                    return diverged(f"before event {tag}: the engine never parked")
                waited += 1
            if waited:
                left = _off(live)
                print(f"[replay]   waited {waited} pass(es) for object(s) {rel} to reach "
                      f"their recorded state" + (f" (still off: {left})" if left else ""),
                      flush=True)
        if ev.get("cut") == 0 and live.get("cut") and kind != "dialogue":
            # The player could not have clicked into a cutscene (userput is
            # off), so a recorded input with cut=0 meeting a live cutscene
            # means this build's cutscene runs more passes than the
            # recording's.  Fired anyway, the click is taken and then undone:
            # Loom room 32's entry cutscene ends by putting Bobbin back on
            # the ledge, so the walk to the pool exit (obj 538) never left
            # the room and cart 2 "diverged" at event 82.
            # Step until the cutscene ends; the timeline re-bases at the
            # dispatch below (d), as it does after --wait-state.
            waited = 0
            while live.get("cut") and waited < CUTSCENE_WAIT_PASSES:
                step.arm_at((live["loop"] + 4) & 0xFFFF)
                live = park(args.event_timeout)
                if live is None:
                    return diverged(f"before event {tag}: the engine never parked")
                waited += 4
            print(f"[replay]   waited {waited} pass(es) for a cutscene to end "
                  f"(the recording had none at this input)"
                  + (" -- still running, firing anyway" if live.get("cut") else ""),
                  flush=True)
        if (args.split_at is not None and args.split_out and i + 1 >= args.split_at
                and not st.get("split_done")):
            # --split-at for the input model (the outcome dispatcher has its
            # own): anchor at this park, events from here on as the chunk.
            st["split_done"] = True
            sa = rs.capture_anchor(client, halt, resume, room_addr,
                                   ACTOR_X_ADDR, ACTOR_Y_ADDR,
                                   note=f"split of {os.path.basename(args.input[0] if isinstance(args.input, list) else args.input)} at event {i+1}")
            sdst = os.path.splitext(args.split_out)[0] + ".state.json"
            with open(sdst, "w") as f:
                json.dump(sa, f, indent=1)
                f.write("\n")
            with open(args.split_out, "w") as f:
                for k2, e2 in enumerate(events[i:]):
                    rec = {k: v for k, v in e2.items() if k not in ("_src",)}
                    if k2 == 0 and expected[i] is not None:
                        rec["obj_base"] = expected[i].hex()    # chunk is self-contained
                        rec["obj_changes"] = {}
                    f.write(json.dumps(rec) + "\n")
            print(f"[replay] split: {n - i} events from {i+1} -> {args.split_out} "
                  f"(+ anchor {sdst}, room {sa['room']})", flush=True)
        # (not `d`: that is the pass offset, which a same-pass input keeps)
        sd = rs.compare_state(ev, expected[i], live, touched, args.strict_objs)
        for line in sd.lines():
            print(line, flush=True)
        if not sd.ok:
            return diverged(f"before event {tag}: game state differs from the "
                            f"recording. Last good event: {i}/{n}.")
        vnote = ""
        if ev.get("rng") is not None and (args.rng_sync or getattr(args, "rng_first", False)):
            # The boot is not step-gated, so the DEBUG_RNG position at the
            # first input is socket timing; Loom rolls its draft table right
            # after the difficulty click.  Sync it to the recording's once
            # (every input with --rng-sync).
            got = write_rng_state_halted(client, ev["rng"])
            print(f"[replay]   rng {'synced' if got == ev['rng'] else 'SYNC FAILED'} "
                  f"to ${ev['rng']:02x}", flush=True)
            args.rng_first = False
        if svars and ev.get("vars"):
            lv = _read_named_vars(client, svars)
            diff = {k: (lv.get(k), ev["vars"][k]) for k in ev["vars"]
                    if lv.get(k) != ev["vars"][k]}
            if diff:
                # live = at the park, one VM tick before the input is taken;
                # recorded = at the funnel, after it (Loom's Var[12] reads 1 low)
                vnote = "  vars park/rec " + " ".join(f"{k}={a}/{b}" for k, (a, b) in diff.items())
        if kind == "dialogue":
            # A menu choice (MI2) never reaches the input funnel: '%' with
            # the option index, re-resolved against the live menu.
            dispatch_dialogue(client, ev)
            detail = f"option {ev['dlg_index']} (msg {ev.get('msg_id')})"
        else:
            detail = dispatch_input(client, ev)
        st["pending"] = True
        if ev.get("loop") is not None and not same_pass:
            d = (live["loop"] + 1 - ev["loop"]) & 0xFFFF
        print(f"[replay] {tag} {kind} {detail} room={live['room']} loop={live['loop']}"
              + (f" (+{late} frames late)" if late else "")
              + (" (same recorded pass as the previous input: +1 pass)" if same_pass else "")
              + vnote, flush=True)
        # Release the park so the key is consumed; the next event's arm_at
        # (or the end's settle arm) parks again.
        nxt = events[i + 1] if i + 1 < n else None
        if (args.trace_event == i + 1 and nxt is not None and nxt.get("loop") is not None
                and ev.get("loop") is not None):
            # --trace-event: walk to the next event 8 passes at a time
            t_end = live["loop"] + ((nxt["loop"] - ev["loop"]) & 0xFFFF)
            t = live["loop"]
            while ((t_end - t) & 0xFFFF) > 8 and ((t_end - t) & 0xFFFF) < 0x8000:
                t = (t + 8) & 0xFFFF
                step.arm_at(t)
                tl = park(args.event_timeout)
                if tl is None:
                    break
                tv = _read_named_vars(client, svars)
                print(f"[replay]   trace +{(tl['loop'] - live['loop']) & 0xFFFF}: room={tl['room']} "
                      f"ego={tl['ego']} walking={tl.get('walking')} cut={tl['cut']} "
                      f"vs={tl.get('verb_script')} {tv}", flush=True)
                live = dict(live, loop=tl["loop"], room=tl["room"])
        # The key is consumed when the next arm releases the park (a path
        # point's, the next event's, or the end's settle arm).
        prev = ev
    if path_late:
        print(f"[replay] note: {path_late} mouse-path point(s) were already behind the "
              f"live pass and were poked late", flush=True)
    if step.bp_id is not None:
        print(f"[replay] park checkpoint: {step.bp_hits} hits, {step.bp_false} false, "
              f"{step.bp_peeks} peeks, {step.bp_missed} missed", flush=True)
    step.disable()
    print(f"[replay] RESULT: PASS — {n} events (no end event recorded)", flush=True)
    return 0


def _dispatch_outcome(client: ProxyClient, events: list, room_addr: int,
                      step: "StepGate", args, pre_armed: bool = False,
                      loop_addr: int = 0, anchor_path: Optional[str] = None,
                      anchor_obj: Optional[bytes] = None,
                      policy: Optional["MenuPolicy"] = None) -> int:
    """Fire each event from a park; wait for its effect; retry within a budget.

    Consecutive identical UI events in one room form a RETRY GROUP (the
    player clicking a door until a randomly-timed NPC is out of the way).
    The group succeeds as soon as the state after ANY member matches what
    the recording had after its LAST member -- i.e. the first event after
    the group can be fired.  Up to --retry-extra further attempts are made
    beyond the recorded count.  The recorded retries are the scenario; the
    recorded count is a budget, not a target.

    Before every group the live state is scored against the recording
    (replay_state.compare_state): room and inventory are hard, the objects
    the player has clicked so far are hard, anything else is a warning.  A
    terminal `end` event (written by the recorder on Ctrl-C) is the verdict.
    """
    n = len(events)
    base_obj = None
    if anchor_obj is not None and not events[0].get("obj_base"):
        base_obj = anchor_obj
    expected = rs.expected_obj_tables(events, base_obj)
    touched: set = set()
    ctx = {"dlg_vs": None, "dlg_room": None}   # see _pre_ok
    split_done = False
    repark = not args.no_repark_commit
    transcript = [] if args.save_as else None
    prev_obj_t = None
    new_anchor = None        # captured at the first park when the input had none
    extras_used = 0          # encounters taken beyond the recording (--fight-extra)

    def emit(ev: dict, live: Optional[dict]) -> None:
        """--save-as: the event as fired, with the LIVE pre-state."""
        nonlocal prev_obj_t
        if transcript is None:
            return
        rec = {k: v for k, v in ev.items()
               if k not in ("inv", "obj_base", "obj_changes", "rng", "loop",
                            "ego", "room", "cut", "ovr", "t", "frames", "_src")}
        if ev["kind"] == "room":
            # An observation: keep the recorded from/to rooms, but stamp the
            # LIVE clocks, or a later replay's retry budget mixes this run's
            # frame count with the old recording's loop count.
            rec.update(room=ev["room"], frames=step.frames_run)
            if live is not None and live.get("loop") is not None:
                rec["loop"] = live["loop"]
            transcript.append(rec)
            return
        if live is None:
            transcript.append({k: v for k, v in ev.items() if k != "_src"})
            return
        rec.update(room=live["room"], ego=live["ego"], cut=live["cut"],
                   ovr=live["ovr"], inv=live["inv"],
                   cursor_on=live.get("cursor_on"), userput_on=live.get("userput_on"),
                   verb_script=live.get("verb_script"))
        if live.get("rng") is not None:
            rec["rng"] = live["rng"]
        if live.get("loop") is not None:
            rec["loop"] = live["loop"]
        rec["frames"] = step.frames_run
        if prev_obj_t is None:
            rec["obj_base"], rec["obj_changes"] = live["obj"].hex(), {}
        else:
            rec["obj_changes"] = rs.obj_delta(prev_obj_t, live["obj"])
        prev_obj_t = live["obj"]
        transcript.append(rec)

    def room_skip_threshold(room: int) -> int:
        """Game frames after which a skippable cutscene in `room` is assumed
        SKIPPED by the player: the recorder does not see SPACE, but a
        cutscene cannot play faster than it did for the player, so a
        recording that spent 214 frames in the storeroom (3+ minutes of
        dialogue when played out) is proof of a skip.  2x the recorded
        stay + 120, or 1500 when the room was never recorded.

        The stay that counts is the one from the event being waited for to
        the next recorded event: a cutscene the PLAYER triggered by a click
        (the mansion door, 4613 recorded frames, played out) must not be
        measured by how fast the player acted after ARRIVING in that room
        (90 frames) -- that skipped a cutscene the recording watched, and
        the skip handler leaves the vase wherever its sub-script was (chain
        run 16: in the inventory; runs 10-15: untouched, then "patched" at
        the next hand-over).  A room event's own stay is the arrival case."""
        if i + 1 < n:
            e, nx = events[i], events[i + 1]
            f0, f1 = e.get("frames"), nx.get("frames")
            if (f0 is not None and f1 is not None
                    and e.get("_src") == nx.get("_src")):
                return max(300, 2 * ((f1 - f0) & 0xFFFF) + 120)
        for m in range(min(i, n - 1), -1, -1):
            e = events[m]
            if e["kind"] == "room" and e["room"] == room and m + 1 < n:
                f0, f1 = e.get("frames"), events[m + 1].get("frames")
                if (f0 is not None and f1 is not None
                        and e.get("_src") == events[m + 1].get("_src")):
                    return max(300, 2 * ((f1 - f0) & 0xFFFF) + 120)
                break
        return 1500

    def park(want_dlg: bool, timeout: float) -> Optional[dict]:
        """Wait for the engine's park -- and, while a skippable cutscene has
        outrun the time the recording spent in its room, press skip.

        Every poll halts the machine for a monitor round trip, so a tight
        poll throttles warp badly; while a cutscene is running nothing we do
        can shorten it, so poll slowly then, and do not let the per-event
        timeout fire in the middle of it (the circus intro is ~50 s of game
        time) -- the timeout restarts whenever a cutscene is seen running,
        under a hard cap."""
        deadline = time.time() + max(2.0, timeout)
        hard_cap = time.time() + 300.0
        t0 = None
        last_skip = 0.0
        slow = False
        last_loop = None
        while True:
            if step.wait_parked(timeout=min(1.0, max(0.1, deadline - time.time())),
                                poll=(0.25 if slow else 0.03)):
                return _read_live(client, room_addr, want_dlg, loop_addr)
            if time.time() >= deadline or time.time() >= hard_cap:
                print("[replay]   no park: " + settle_report(client, room_addr, args.lbl),
                      flush=True)
                return None
            client.begin_tx()
            try:
                halt(client)
                room = read_block(client, room_addr, room_addr)[0]
                flags = read_block(client, VM_CUTSCENE_ACTIVE, VM_OVERRIDE_ACTIVE)
                tb = read_frame_counter(client)
                mode = loop = None
                if step.frame_indexed:
                    mode = read_block(client, step.mode_addr, step.mode_addr)[0]
                    loop = u16le(read_block(client, step.loop_addr, step.loop_addr + 1), 0)
                resume(client)
            finally:
                client.end_tx()
            # A frame-indexed park comes when perf_loop_count reaches the
            # recorded target, so a counter still climbing is progress, not a
            # hang: keep waiting (under hard_cap).  The jail (room 31) runs
            # ~5 passes/s with its three LS_207 redraw loops, and the
            # recording idles ~400 passes before event 38 -- longer than the
            # fixed 60 s, which part_1_1st_trial_idol reported as "never
            # parked ... FROZEN".
            if mode == 1 and loop is not None:
                if last_loop is not None and loop != last_loop:
                    deadline = max(deadline, time.time() + max(2.0, timeout))
                last_loop = loop
            slow = bool(flags[0])
            if flags[0]:
                deadline = max(deadline, time.time() + max(2.0, timeout))
            if flags[0] and flags[1]:
                if t0 is None or t0[1] != room:
                    t0 = (tb, room)
                elapsed = (tb - t0[0]) & 0xFFFF
                thr = room_skip_threshold(room)
                if elapsed > thr and time.time() - last_skip > 2.0:
                    dispatch_skip(client)
                    last_skip = time.time()
                    print(f"[replay]   cutscene in room {room} has run {elapsed} frames "
                          f"(recording: skipped within ~{thr // 2}); pressing skip",
                          flush=True)
            else:
                t0 = None

    def play_maze_episode(i0: int, j0: int):
        """Play a random maze from the live state: read the cave the room's
        scripts chose for the navigator's head, click its hotspot, wait for
        the teleport (the engine's room-load counter) or the seam crossing,
        repeat until the maze room is left.  Budget: the recorded span
        (events i0..j0) scaled like a retry group.  Returns (live, stats)."""
        room0 = int(maze["room"])
        tvar = maze["_tvar"]
        max_steps = int(maze.get("max_steps", 40))
        ev0, evj = events[i0], events[j0]
        span = None
        if (ev0.get("_src") == evj.get("_src") and ev0.get("frames") is not None
                and evj.get("frames") is not None):
            span = (evj["frames"] - ev0["frames"]) & 0xFFFF
        budget = (int(span * args.retry_factor) + args.retry_margin
                  if span is not None else None)
        frames0 = step.frames_run
        stats = {"steps": 0, "loads": 0, "why": "", "span": span, "budget": budget, "used": 0}
        last = None
        idle = 0
        prev_target = None
        head_used = False
        stuck = 0               # clicks in a row that changed nothing
        rounds = 0              # recoveries in a row that crossed nowhere
        seams = [int(c) for c in maze.get("seams", [])]
        stats["crossings"] = 0
        deadline = time.time() + max(args.event_timeout, args.trigger_timeout)

        def scroll_x():
            client.begin_tx()
            try:
                halt(client)
                sx = u16le(read_block(client, SCROLL_X_ADDR, SCROLL_X_ADDR + 1), 0)
                resume(client)
            finally:
                client.end_tx()
            return sx

        def settle(live, parks=60):
            """Let the room finish what it is doing before it is read: the ego
            walking out of a cave, the camera panning over the seam, the far
            half's layout being redrawn and the head's target re-picked.  A
            click taken during any of them aims at a layout that is about to
            go.  Returns the last park (None: the engine never parked)."""
            prev, same = None, 0
            for _s in range(parks):
                if live is None or live["room"] != room0:
                    return live
                now = (tuple(live["ego"]), scroll_x(), read_target(), live.get("loads"))
                same = same + 1 if now == prev and not live.get("walking") else 0
                prev = now
                # A target of 0 may still be being picked: look at it longer.
                if same >= (3 if now[2] in maze_geom else 12):
                    return live
                step.arm_at(step.read_loop() + 8)
                live = park(False, args.event_timeout)
            return live

        def click_seam(c: int, sx: int):
            """Click seam hotspot `c` on the part of it that is ON SCREEN.  It
            straddles the two views (x 156..163): its centre, 160, is one
            pixel off the left view's edge."""
            rect = _room_object_rect(client, c)
            if rect is not None and (rect[2] or rect[3]):
                x, y, w, h = rect
            elif maze_geom.get(c):
                x, y, w, h = maze_geom[c][0] // 2 - 4, maze_geom[c][1], 8, 0
            else:
                return None
            ax = min(max(x + w // 2, sx + 1), sx + 158)
            ax = min(max(ax, x), x + max(w - 1, 0))
            evd = {"vmx": 2 * ax, "vmy": min(143, y + h // 2)}
            evd["cur"] = [evd["vmx"] + 24, evd["vmy"] + 50]
            return dispatch_click(client, evd)

        def walk_out(live, ego0, parks=60):
            """After a click: step until the ego has stopped (or the room was
            loaded).  Returns (live, moved)."""
            loads0, moved, still = live.get("loads"), False, 0
            for _s in range(parks):
                step.arm_at(step.read_loop() + 8)
                live = park(False, args.event_timeout)
                if live is None or live["room"] != room0 or live.get("loads") != loads0:
                    return live, True
                moved = moved or tuple(live["ego"]) != ego0
                still = 0 if live.get("walking") or live.get("cut") else still + 1
                if still >= 4:
                    break
            return live, moved

        def recover(live, why):
            """The head is no help (no target, or a target a click does not
            reach): do what a player does and cross to the other half, which
            redraws the half behind you and makes the head pick again.  Both
            seams are tried.  If none of the clicks moves the ego, and plain
            walk clicks around it do not either, the GAME is wedged: no player
            could get out.  Returns (live, "crossed" | "moved" | "wedged")."""
            print(f"[replay]   maze: {why}; crossing to the other half", flush=True)
            any_move, tried = False, []
            for c in sorted(seams, key=lambda c: abs((maze_geom.get(c) or (0, 48))[1]
                                                     - live["ego"][1])):
                ego0, loads0 = tuple(live["ego"]), live.get("loads")
                sx = scroll_x()
                detail = click_seam(c, sx)
                if detail is None:
                    continue
                tried.append(c)
                live, moved = walk_out(live, ego0)
                if live is None:
                    return live, "moved"
                any_move = any_move or moved
                live = settle(live)
                if live is None or live["room"] != room0 or live.get("loads") != loads0:
                    return live, "crossed"
                sx1 = scroll_x()
                print(f"[replay]   maze: seam {c}: {detail}  ego {ego0} -> "
                      f"{tuple(live['ego'])}  scroll {sx} -> {sx1}", flush=True)
                if abs(sx1 - sx) >= 80:
                    stats["crossings"] += 1
                    return live, "crossed"
            if any_move:
                return live, "moved"
            for dx in (-24, 24, -60, 60):
                ego0 = tuple(live["ego"])
                sx = scroll_x()
                wx = min(max(ego0[0] + dx, sx + 2), sx + 157)
                evd = {"vmx": 2 * wx, "vmy": ego0[1] + 20}
                evd["cur"] = [evd["vmx"] + 24, evd["vmy"] + 50]
                dispatch_click(client, evd)
                tried.append((wx, evd["vmy"]))
                live, moved = walk_out(live, ego0)
                if live is None or moved:
                    return live, "moved"
            stats["why"] = (f"WEDGED: the ego at {tuple(live['ego'])} moved for none of the "
                            f"clicks {tried} (a game bug, not a maze roll)")
            return live, "wedged"

        def use_head():
            # "Use the navigator's head": LS_205 only credits a cave as the
            # right one (Var[131]++, the exit after six) while the guidance
            # flag the head's use sets is up; without it the same click on
            # the cave you came out of sends the ego back to the hell hall.
            dispatch_verb(client, int(maze["use_verb"]))
            step.arm()
            wait_key_consumed(client)
            dispatch_inv(client, {"slot": 0, "obj": int(maze["head_obj"])})
            step.arm()
            wait_key_consumed(client)
            print(f"[replay]   maze: used the navigator's head (obj {maze['head_obj']})",
                  flush=True)

        def read_target():
            client.begin_tx()
            try:
                halt(client)
                v = rs.read_vars_halted(client, tvar, 1)[0]
                resume(client)
            finally:
                client.end_tx()
            return v

        while True:
            live = park(False, max(1.0, deadline - time.time()))
            if live is None:
                stats["why"] = "the engine never parked"
                return last, stats
            last = live
            stats["used"] = (step.frames_run - frames0) & 0xFFFF
            if live["room"] != room0:
                stats["why"] = f"left room {room0} for room {live['room']}"
                return live, stats
            if budget is not None and stats["used"] >= budget:
                stats["why"] = f"frame budget spent ({stats['used']} >= {budget})"
                return live, stats
            if stats["steps"] >= max_steps:
                stats["why"] = f"{max_steps} cave clicks without leaving the maze"
                return live, stats
            if not head_used and maze.get("head_obj") is not None:
                use_head()
                head_used = True
                continue
            live = settle(live)
            if live is None:
                stats["why"] = "the engine never parked"
                return last, stats
            last = live
            if live["room"] != room0:
                step.arm()
                continue
            target = read_target()
            no_target = target not in maze_geom
            if no_target or stuck >= 2:
                live, how = recover(live, f"no head target in Var[{tvar}] (reads {target})"
                                    if no_target else
                                    f"{stuck} clicks on {rs.obj_name(target)} changed nothing")
                if live is None:
                    stats["why"] = "the engine never parked"
                    return last, stats
                last = live
                if how == "wedged":
                    return live, stats
                rounds = 0 if how == "crossed" else rounds + 1
                if rounds > 3:
                    stats["why"] = (f"cut off: {rounds} tries at {seams} crossed nowhere "
                                    f"(ego {tuple(live['ego'])}, head target {target})")
                    return live, stats
                stuck = 0
                deadline = time.time() + max(args.event_timeout, args.trigger_timeout)
                step.arm()
                continue
            spot = maze_geom[target]
            loads0, ego0 = live.get("loads"), tuple(live["ego"])
            rect = _room_object_rect(client, target)
            if rect is not None and (rect[2] or rect[3]):
                # The LIVE hotspot (drawObject moves the caves per layout):
                # a real click on it, the way the player reached it.  Game
                # units -> SCUMM world x is doubled.  Aim at the FAR side of
                # the box from the ego, not its centre: the exit cave sits
                # on the treadmill seam (x 288..320, threshold 304) and a
                # walk to its centre from the left stops short of crossing
                # it, so the sentence never commits (chain run 15: the same
                # click three times, the ego parked at 292).
                x, y, w, h = rect
                ax = x + (3 * w // 4 if ego0[0] < x + w // 2 else w // 4)
                vmx, vmy = 2 * ax, min(143, y + h // 2)
                evd = {"vmx": vmx, "vmy": vmy, "cur": [vmx + 24, vmy + 50]}
                sx = scroll_x()
                want = vmx - 2 * sx + 24
                if target in seams:
                    evd = {}
                    detail = click_seam(target, sx) or "no hotspot"
                elif seams and not CURSOR_X_MIN <= want <= CURSOR_X_MAX:
                    # The target is on the OTHER half of the treadmill.
                    # Cross first at the seam hotspot level with it (LS_202
                    # snaps the ego and the camera over), then come back for
                    # the target, which LS_206 may have re-picked by then.
                    seam = min(seams, key=lambda c: abs((maze_geom.get(c) or (0, 48))[1] - vmy))
                    evd = {}
                    detail = (f"on the other half (hotspot {x},{y} {w}x{h}): crossing at seam "
                              f"{seam} first: " + (click_seam(seam, sx) or "no hotspot"))
                else:
                    detail = dispatch_click(client, evd) + f" (live hotspot {x},{y} {w}x{h})"
            elif spot is None:
                # No live rectangle either: commit "walk to <cave>" on the
                # object and let the engine's own sentence walk reach it.
                evd = {"obj": target, "v107": 10, "v108": 0, "v109": 0, "v110": 0}
                dispatch_scene(client, evd, None, None, walk=False)
                detail = f"walk-to committed on obj {target}"
            else:
                vmx, vmy = spot
                evd = {"vmx": vmx, "vmy": vmy, "cur": [vmx + 24, vmy + 50]}
                detail = dispatch_click(client, evd)
            stats["steps"] += 1
            print(f"[replay]   maze: head target {rs.obj_name(target)}"
                  f"{' (again)' if target == prev_target else ''}: {detail}  "
                  f"ego={ego0} f={step.frames_run}", flush=True)
            prev_target = target
            # Wait for the effect: a teleport (same-room load), the room left,
            # a new target (the seam crossing restarts the other half's
            # layout, which re-picks), or the ego stopping somewhere.
            still = 0
            reclicked = False
            sx0 = scroll_x()
            for _w in range(150):
                step.arm_at(step.read_loop() + 8)
                live = park(False, args.event_timeout)
                if live is None:
                    break
                last = live
                if live["room"] != room0:
                    break
                if loads0 is not None and live.get("loads") != loads0:
                    stats["loads"] += 1
                    break
                if read_target() != target:
                    break
                if live.get("walking"):
                    still = 0
                    continue
                still += 1
                if still >= 4:
                    if evd.get("_offscreen") and not reclicked:
                        # The hotspot was off screen: the walk brought the
                        # camera along; click it for real now.
                        evd["_offscreen"] = False
                        reclicked = True
                        detail = dispatch_click(client, evd)
                        print(f"[replay]   maze: hotspot was off screen; {detail}", flush=True)
                        still = 0
                        continue
                    break
            # What did the click do?  A walk that only moved the ego is not
            # progress: the same click from the new spot is tried once more.
            live = last = settle(last) or last
            if (live["room"] != room0 or live.get("loads") != loads0
                    or read_target() != target or abs(scroll_x() - sx0) >= 80):
                stuck = rounds = 0
            else:
                stuck += 1
            deadline = time.time() + max(args.event_timeout, args.trigger_timeout)

    def play_policy_episode(i0: int, j0: int):
        """Play the live STATE-BUILT menus by policy where the recording has
        events i0..j0 (a run of dynamic choices in one room -- one insult
        fight).  The number of live exchanges is whatever the live fight
        takes; the episode ends when the room is left, a static menu comes
        up, or the frame budget (the recorded span, scaled like a retry
        group) is spent.  Returns (last live park or None, stats)."""
        ev0 = events[i0]
        room0 = ev0["room"]
        tail = events[j0 + 1] if j0 + 1 < n else None
        span = None
        if (tail is not None and tail.get("_src") == ev0.get("_src")
                and ev0.get("frames") is not None and tail.get("frames") is not None):
            span = (tail["frames"] - ev0["frames"]) & 0xFFFF
        budget = (int(span * args.retry_factor) + args.retry_margin
                  if span is not None else None)
        frames0 = step.frames_run
        stats = {"choices": 0, "pages": 0, "why": "", "span": span, "budget": budget}
        last = None
        same_menu = 0
        prev_items = None
        fired_at = step.frames_run
        deadline = time.time() + args.event_timeout
        while True:
            live = park(True, max(1.0, deadline - time.time()))
            if live is None:
                stats["why"] = "the engine never parked"
                return last, stats
            last = live
            if live["room"] != room0:
                stats["why"] = f"left room {room0} for room {live['room']}"
                return live, stats
            dlg = live.get("dlg")
            used = (step.frames_run - frames0) & 0xFFFF
            if not menu_is_dynamic(dlg):
                if dlg and dlg[1] > 0:
                    stats["why"] = (f"a static menu is up "
                                    f"(msgs {list(dlg[8:8 + min(dlg[1], 6)])})")
                    return live, stats
                if budget is not None and used >= budget:
                    stats["why"] = f"frame budget spent ({used} >= {budget})"
                    return live, stats
                if time.time() >= deadline:
                    stats["why"] = (f"no menu within {args.event_timeout:.0f}s "
                                    f"(settle: {settle_report(client, room_addr, args.lbl)})")
                    return live, stats
                step.arm()            # a message gap inside the fight
                continue
            st = policy.read(client, dlg)
            if st["busy"]:
                step.arm()            # the list is still being (re)built
                continue
            # A fired option that was NOT taken (idx >= dlg_count, key
            # dropped) shows the same menu again at the very next park; a
            # real exchange (speech both ways) is hundreds of frames.
            if st["items"] == prev_items and (step.frames_run - fired_at) & 0xFFFF < 200:
                same_menu += 1
                if same_menu >= 4:
                    stats["why"] = f"the same menu {st['items']} came back {same_menu} times"
                    return live, stats
            else:
                same_menu = 0
            action, arg, why = policy.decide(st, ev0.get("dlg_index"))
            deadline = time.time() + args.event_timeout
            if action == "choose":
                item = st["items"][arg] if arg < len(st["items"]) else None
                policy.fire_choice(client, arg)
                stats["choices"] += 1
                prev_items = st["items"]
                fired_at = step.frames_run
                print(f"[replay]   fight: {why} -> option {arg} (item {item}; menu "
                      f"{st['items']}; learned {rs.progress_summary(st['progress'])})  "
                      f"f={step.frames_run}", flush=True)
                if transcript is not None:
                    emit({"kind": "dialogue", "dlg_index": arg, "verb": dlg[2 + arg],
                          "msg_id": MSG_ID_DYNAMIC, "dlg_count": dlg[1],
                          "dlg_choice_ids": list(dlg[2:8]), "dlg_msg_ids": list(dlg[8:14]),
                          "item": item, "prompt": st["prompt"],
                          "turn": st["mode"] and {"attack": "ego", "answer": "opponent"}.get(st["mode"], st["mode"]),
                          "progress": live.get("progress"), "_src": ev0.get("_src")}, live)
            else:
                policy.fire_page(client, arg)
                stats["pages"] += 1
                prev_items = None
                print(f"[replay]   fight: {why}: verb {arg}  (menu {st['items']})",
                      flush=True)
            step.arm()

    def episode_template(i0: int, j0: int) -> list:
        """Copies of the recorded events that make up this episode -- from the
        `room` load into the fight room up to its last dynamic choice -- so an
        EXTRA encounter replays the same way (walk to the spot, the same
        pre-fight choice by msg id, then the policy)."""
        room0 = events[i0]["room"]
        m, start = i0 - 1, None
        while (m >= 0 and events[m].get("room") == room0
               and events[m].get("_src") == events[i0].get("_src")):
            if events[m]["kind"] == "room":
                start = m
                break
            m -= 1
        if start is None:
            return []
        # Only a RECURRING encounter can be taken again: the recording must
        # show this very room transition more than once (the Melee map's
        # 85 -> 49 happens 15 times; the Sword Master's house once).  The
        # rule once copied her episode because her fight had taught one
        # insult fewer than the recording's, and re-challenged her.
        key = (events[start].get("from"), events[start]["room"])
        if sum(1 for e in events if e["kind"] == "room"
               and (e.get("from"), e["room"]) == key) < 2:
            return []
        out = []
        for e in events[start:j0 + 1]:
            c = {k: v for k, v in e.items() if k not in ("obj_base", "click_vm", "click_cur")}
            c["obj_changes"] = {}
            c["_extra"] = True
            out.append(c)
        return out

    def upcoming_fight(k: int, room0: int) -> bool:
        return any(e["kind"] == "room" and e["room"] == room0 for e in events[k:k + 8])

    def diverged(msg: str, diff: Optional[rs.StateDiff] = None) -> int:
        print(f"[replay] DIVERGED {msg}", flush=True)
        if diff is not None:
            for line in diff.lines():
                print(line, flush=True)
        print("[replay] RESULT: FAIL (machine left parked for inspection)",
              flush=True)
        return 1

    loads_at = {"v": None}      # dbg_room_loads when the current group started

    # A RANDOM maze (MI1's hell maze, room 39: layouts and cave teleports are
    # getRandomNr-driven) cannot be replayed by its recorded clicks; game.json
    # replay.maze declares how to PLAY it instead (docs/debugging.md).
    maze = None if args.no_policy else (rs.replay_facts().get("maze") or None)
    maze_geom = {}
    if maze:
        try:
            maze_geom = _maze_geometry(int(maze["room"]), set(int(c) for c in maze["caves"]))
            maze["_tvar"] = rs.scumm_var(int(maze["target_var"]))
            if ROOM_LOADS_ADDR == 0:
                print("[replay] WARNING: replay.maze needs the DEBUG_STEP room-load "
                      "counter (_dbg_room_loads); same-room teleports will be judged "
                      "on the ego alone", flush=True)
            print(f"[replay] maze policy ON for room {maze['room']}: head target in "
                  f"Var[{maze['_tvar']}], {len(maze_geom)} cave hotspots, exit room "
                  f"{maze['exit_room']}", flush=True)
        except (KeyError, ValueError, TypeError, OSError) as e:
            print(f"[replay] WARNING: game.json replay.maze unusable ({e}); the maze "
                  f"replays by recorded clicks", flush=True)
            maze = None

    # A room whose ENTRY rolls a random branch the recording did not take
    # (MI1's Melee store: one entry in four the storekeeper is out) cannot be
    # replayed past by its recorded clicks either; game.json replay.reroll_rooms
    # declares which objects reveal the branch and how to leave, and the
    # replayer re-enters until the branch matches the recording.
    reroll = {}
    if not args.no_policy:
        for r in rs.replay_facts().get("reroll_rooms") or []:
            try:
                reroll[int(r["room"])] = r
            except (KeyError, ValueError, TypeError):
                print(f"[replay] WARNING: game.json replay.reroll_rooms entry unusable: {r}",
                      flush=True)
        if reroll:
            print(f"[replay] reroll policy ON for room(s) {sorted(reroll)}", flush=True)

    # A commit the room's verb script refuses while an NPC is in the way
    # (MI1's Scumm Bar kitchen door: LS_203 starts the cook's "Hey! Don't go
    # into the kitchen!" instead when he is in the bar with getActorX > 310)
    # depends on where the NPC wandered, which the replay does not reproduce.
    # game.json replay.commit_waits names the commit and the condition; the
    # replayer runs frames until it holds before firing.
    commit_waits = []
    if not args.no_policy:
        for r in rs.replay_facts().get("commit_waits") or []:
            try:
                commit_waits.append({
                    "room": int(r["room"]), "obj": int(r["obj"]), "verb": int(r["verb"]),
                    "obj_state": None if r.get("obj_state") is None else int(r["obj_state"]),
                    "actor": None if r.get("actor") is None else int(r["actor"]),
                    "actor_x_max": int(r.get("actor_x_max", 0xFFFF)),
                    "max_frames": int(r.get("max_frames", 12000))})
            except (KeyError, ValueError, TypeError):
                print(f"[replay] WARNING: game.json replay.commit_waits entry unusable: {r}",
                      flush=True)
        if commit_waits:
            print("[replay] commit-wait policy ON for "
                  + ", ".join(f"room {w['room']} obj {w['obj']} verb {w['verb']}"
                              for w in commit_waits), flush=True)

    def commit_wait(member: dict, live: dict) -> tuple:
        """Before firing `member`: if a commit_waits entry covers it, run
        frames until its condition holds (or max_frames pass).  Returns
        (live, frames waited)."""
        if member.get("kind") != "scene" or live.get("obj") is None:
            return live, 0
        for w in commit_waits:
            o = w["obj"]
            if (member.get("obj") != o or member.get("v107") != w["verb"]
                    or live["room"] != w["room"]):
                continue

            def why(live):
                if (w["obj_state"] is not None and 2 * o < len(live["obj"])
                        and live["obj"][2 * o] != w["obj_state"]):
                    return f"{rs.obj_name(o)} state {live['obj'][2 * o]}"
                if w["actor"] is not None:
                    room, x = _actor_room_x(client, w["actor"])
                    if room == w["room"] and x is not None and x > w["actor_x_max"]:
                        return f"actor {w['actor']} at x={x}"
                return None

            first = why(live)
            if first is None:
                return live, 0
            f0, last = step.frames_run, first
            while ((step.frames_run - f0) & 0xFFFF) < w["max_frames"]:
                step.arm_at(step.read_loop() + 8)
                nl = park(False, args.event_timeout)
                if nl is None:
                    break
                live = nl
                if live["room"] != w["room"]:
                    break
                last = why(live)
                if last is None:
                    break
            waited = (step.frames_run - f0) & 0xFFFF
            print(f"[replay]   commit-wait: {first}; "
                  + (f"clear after {waited} game frames" if last is None
                     else f"still {last} after {waited} game frames; firing anyway"),
                  flush=True)
            return live, waited
        return live, 0

    def reroll_mismatch(i: int, live: dict, cfg: dict) -> list:
        """The branch objects whose live state differs from the recording's
        right after the room event i, as (obj, live, recorded); [] when they
        agree or the recording has nothing to compare against."""
        k = i + 1
        if (k >= n or events[k].get("room") != int(cfg["room"])
                or expected[k] is None or live.get("obj") is None):
            return []
        bad = []
        for o in cfg.get("branch_objs", []):
            o = int(o)
            if 2 * o < len(expected[k]) and 2 * o < len(live["obj"]):
                lv, rv = live["obj"][2 * o], expected[k][2 * o]
                if lv != rv:
                    bad.append((o, lv, rv))
        return bad

    def wait_room(want: int, parks: int = 150) -> Optional[dict]:
        live = None
        for _w in range(parks):
            step.arm_at(step.read_loop() + 8)
            live = park(False, args.event_timeout)
            if live is None or live["room"] == want:
                return live
        return live

    def reroll_room(i: int, live: dict, cfg: dict) -> dict:
        """Room event i just entered cfg's room.  While the branch objects
        disagree with the recording, walk out by leave_obj and re-commit the
        recorded entry (the scene event that walked in), up to max_tries."""
        room, back = int(cfg["room"]), events[i].get("from")
        verb = int(cfg.get("walk_verb", 10))
        e_in = None
        for k in range(i - 1, -1, -1):
            if events[k]["kind"] in UI_KINDS:
                if events[k]["kind"] == "scene" and events[k]["room"] == back:
                    e_in = events[k]
                break
        tries, max_tries = 0, int(cfg.get("max_tries", 8))
        while True:
            # Let the entry script settle before reading its branch.
            step.arm_at(step.read_loop() + 8)
            live = park(False, args.event_timeout) or live
            bad = reroll_mismatch(i, live, cfg)
            if not bad or live["room"] != room:
                if tries:
                    print(f"[replay]   reroll: room {room} matches the recording after "
                          f"{tries} re-entr{'y' if tries == 1 else 'ies'}", flush=True)
                return live
            what = ", ".join(f"{rs.obj_name(o)} live {lv} recorded {rv}" for o, lv, rv in bad)
            if e_in is None or back is None or tries >= max_tries:
                print(f"[replay]   reroll: room {room} branch differs ({what}); "
                      + ("no recorded entry commit to repeat" if e_in is None or back is None
                         else f"giving up after {tries} re-entries"), flush=True)
                return live
            tries += 1
            print(f"[replay]   reroll {tries}/{max_tries}: room {room} branch differs "
                  f"({what}); leaving by {rs.obj_name(int(cfg['leave_obj']))} and "
                  f"re-entering by {rs.obj_name(e_in['obj'])}", flush=True)
            dispatch_scene(client, {"obj": int(cfg["leave_obj"]), "v107": verb,
                                    "v108": 0, "v109": 0, "v110": 0}, None, None, walk=False)
            live = wait_room(back) or live
            if live["room"] != back:
                print(f"[replay]   reroll: did not get back to room {back} "
                      f"(live room {live['room']})", flush=True)
                return live
            dispatch_scene(client, {**e_in, "v107": e_in.get("v107", verb)},
                           None, None, walk=False)
            live = wait_room(room) or live
            if live["room"] != room:
                print(f"[replay]   reroll: did not re-enter room {room} "
                      f"(live room {live['room']})", flush=True)
                return live

    def post_ok(after: Optional[dict], idx: int, live: dict, from_room: int) -> bool:
        """Did the group have its recorded effect?  `after` is the first
        event following it; its recorded pre-state is the group's
        post-state."""
        if after is None:
            return True
        if after["kind"] == "room":
            # A consequence load.  The park may land past a whole chain of
            # cutscene room loads, so demand only that the room MOVED -- or,
            # for a load into the SAME room (the hell maze's cave teleports,
            # loadRoom(39) from 39), that the engine's load counter did:
            # judged on the room number alone the first cave commit (the
            # recording's own first try had no effect either) passed and the
            # maze was never entered.
            if after["room"] != from_room:
                return live["room"] != from_room
            if loads_at["v"] is None or live.get("loads") is None:
                return True
            return live["loads"] != loads_at["v"]
        if after["kind"] != "end" and not _pre_ok(after, live, ctx):
            return False
        return rs.compare_state(after, expected[idx], live, touched,
                                args.strict_objs).ok

    if not pre_armed:
        step.arm()
    if args.frame_indexed:
        print("[replay] frame-indexed pacing ON (recorded perf_loop_count deltas)",
              flush=True)
    print(f"[replay] outcome-driven dispatch: retry budget +{args.retry_extra} "
          f"per group, objects scored {'strictly' if args.strict_objs else 'if touched'}",
          flush=True)

    def recorded_detour_skip(i0: int, live: dict) -> Optional[int]:
        """The live game sits in a room the recording reached only after a
        DETOUR it did not take here: skip the detour.

        The Monkey Island map's LS_203 sends the ego into the generic
        jungle (room 21) whenever a map click lands on the monkey's
        wandering dot (actor 2; LS_200 walks it with RAND); the recording
        met it twice before its third click on the same hotspot reached the
        crack (2 -> 21 -> 2 -> 21 -> 2 -> 18), the replay's first click got there at once
        (part_3_getting_the_oars event 88).  Random on the game's
        side, so not a divergence: when the event waited for sits in another
        room, and a later `room` event of the same recording lands in the
        LIVE room from the room the recorded detour started in, with nothing
        in between recorded in the live room, and the hard state (inventory,
        touched objects) at that event matches the live one, the events in
        between are the detour.  Returns the index of that room event."""
        ev0 = events[i0]
        prev0 = events[i0 - 1] if i0 >= 1 else None
        if prev0 is None or prev0["kind"] != "room" or prev0.get("from") is None:
            return None
        origin = prev0["from"]
        if live["room"] in (ev0["room"], origin) or live.get("inv") is None:
            return None
        for j in range(i0 + 1, n):
            e2 = events[j]
            if e2.get("_src") != ev0.get("_src") or e2["kind"] == "end":
                return None
            if e2["kind"] == "room" and e2["room"] == live["room"]:
                if e2.get("from") != origin:
                    return None
                sg = _state_sig(e2.get("inv"), expected[j], touched)
                mine = _state_sig(live["inv"],
                                  live.get("obj") if expected[j] is not None else None,
                                  touched)
                if sg is None or sg != mine:
                    return None
                return j
            if e2["room"] == live["room"]:
                return None
        return None

    i = 0
    room_chain = False       # previous room event was a consequence
    try:
        while i < n:
            ev = events[i]
            kind = ev["kind"]

            if kind == "end":
                deadline = time.time() + args.event_timeout
                live = park(False, args.event_timeout)
                while live is not None and live["cut"] and not ev.get("cut") \
                        and time.time() < deadline:
                    step.arm()
                    live = park(False, deadline - time.time())
                if live is None:
                    return diverged(f"at the end state: engine never parked "
                                    f"within {args.event_timeout:.0f}s")
                diff = rs.compare_state(ev, expected[i], live, touched, args.strict_objs,
                                        checkpoint=i + 1 < n)
                emit(ev, live)
                for line in diff.lines():
                    print(line, flush=True)
                if i + 1 < n:
                    # A chained recording's end: a CHECKPOINT, not the verdict.
                    if not diff.ok:
                        return diverged(f"at the checkpoint between recordings "
                                        f"(event {i+1}/{n})", None)
                    print(f"[replay] checkpoint {i+1}/{n} OK: room {live['room']}, "
                          f"{len(live['inv'])} inventory items; continuing into the "
                          f"next recording from the live state", flush=True)
                    # The strict object set starts over with each recording,
                    # exactly as it does when that recording is replayed on
                    # its own: a chain tests the chunks plus their hand-overs,
                    # nothing more.  Carried over, the Scumm Bar's kitchen
                    # doors (114/217), clicked once in the prep-work chunk,
                    # stayed hard-scored through the second trial, where the
                    # cook's own walk cycle had them open at a park the
                    # recording saw closed (chain run 2, event 425).
                    # Spans never cross a boundary either.
                    touched.clear()
                    # Progress counts likewise: the next recording's absolute
                    # counts include whatever the player did between the
                    # sessions; score what its own actions add.
                    nxt_src = events[i + 1].get("_src")
                    nxt = [e for e in events[i + 1:] if e.get("_src") == nxt_src]
                    first_p = next((e["progress"] for e in nxt if e.get("progress")), None)
                    if first_p and live.get("progress") is not None:
                        for line in rs.rebase_progress(nxt, first_p, live["progress"]):
                            print(f"[replay]   {line}", flush=True)
                    # And the world: the next recording's first event carries
                    # the obj_state its session started from; where that
                    # differs from the live table (unrecorded play between
                    # the sessions -- the kitchen doors the coda walks
                    # through, chain run 10) the live table takes the
                    # recorded bytes, each one logged.  Inventory is never
                    # patched (the checkpoint just verified it).
                    nxt_base = nxt[0].get("obj_base") if nxt else None
                    if nxt_base and live.get("obj") is not None:
                        patches, notes = rs.handover_object_patches(
                            live["obj"], bytes.fromhex(nxt_base))
                        for line in notes:
                            print(f"[replay]   {line}", flush=True)
                        if patches:
                            client.begin_tx()
                            try:
                                halt(client)
                                for oid, (st, ow) in patches.items():
                                    write_bytes(client, rs.OBJ_STATE_ADDR + 2 * oid, st, ow)
                                resume(client)
                            finally:
                                client.end_tx()
                    # Globals the game draws at random and the player then
                    # acts on (game.json replay.handover_vars -- MI1's safe
                    # combination, chain run 11): the next recording's anchor
                    # holds the values its session saw; the live game drew
                    # its own.  Patched from that anchor, each one logged.
                    var_ranges = rs.handover_var_ranges()
                    if var_ranges and nxt_src is not None and nxt_src < len(args.input_paths):
                        nxt_anchor_path = os.path.splitext(args.input_paths[nxt_src])[0] + ".state.json"
                        try:
                            nxt_snap = rs.load_anchor(nxt_anchor_path)
                        except (OSError, ValueError):
                            nxt_snap = None
                        anc_vars = (nxt_snap or {}).get("regions", {}).get("vars")
                        if not anc_vars:
                            print(f"[replay]   hand-over: no Var[] anchor at {nxt_anchor_path}; "
                                  f"handover_vars not reconciled", flush=True)
                        if anc_vars:
                            anc_vars = bytes.fromhex(anc_vars)
                            notes = []
                            client.begin_tx()
                            try:
                                halt(client)
                                for rng in var_ranges:
                                    live_vals = rs.read_vars_halted(client, rng["first"], rng["count"])
                                    vp, vn = rs.handover_var_patches(rng, live_vals, anc_vars)
                                    notes += vn
                                    for v, val in vp.items():
                                        write_bytes(client, rs.GLOBALS_BASE + 2 * v,
                                                    val & 0xFF, (val >> 8) & 0xFF)
                                resume(client)
                            finally:
                                client.end_tx()
                            for line in notes:
                                print(f"[replay]   {line}", flush=True)
                    i += 1
                    continue
                if not diff.ok:
                    return diverged("at the END STATE", None)
                print(f"[replay] end state matches: room {live['room']}, "
                      f"{len(live['inv'])} inventory items"
                      f"{'' if not diff.soft else f', {len(diff.soft)} untouched-object warning(s)'}",
                      flush=True)
                step.disable()
                print(f"[replay] RESULT: PASS — {n} events, end state matches",
                      flush=True)
                return 0

            if kind == "room":
                target = ev["room"]
                prev = events[i - 1] if i >= 1 else None
                consequence = (ev.get("cut") or prev is None
                               or prev["kind"] in UI_KINDS
                               or (prev["kind"] == "room" and room_chain))
                room_chain = bool(consequence)
                live = _read_live(client, room_addr, False, loop_addr)
                if (consequence and prev is not None and prev["kind"] == "room"
                        and not ev.get("cut") and prev["room"] == ev.get("from")
                        and prev.get("userput_on", True)
                        and live["room"] == ev.get("from") and live["room"] != target):
                    # The previous load brought us BACK here and the next
                    # recorded load leaves again: not a chain still in
                    # flight but a fresh intercepted load (the Melee map
                    # after an encounter: the fight room returns the ego,
                    # the next pirate has to be met again).  Re-walk to the
                    # recorded spot instead of waiting for nothing.
                    # Not when the previous load happened with the player's
                    # input off (`userput_on` false in the recording): that
                    # was a script's close-up (SC_058/SC_061 cut to room 62
                    # and followCamera back to 44), and its return is the
                    # script's too.  Walking there clicked into the close-up
                    # room, and the walk moved the ego through room 62's
                    # boxes: Guybrush met Carla at (18,120), not (67,123).
                    consequence = room_chain = False
                if consequence or live["room"] == target:
                    print(f"[replay] {i+1}/{n} room {ev.get('from')}→{target}  "
                          f"observation (live room={live['room']})", flush=True)
                    if target in reroll and live["room"] == target:
                        live = reroll_room(i, live, reroll[target])
                    emit(ev, live)
                    # Frame-indexed: the time the player spent in the new room
                    # before the next UI event is part of the recording too.
                    # The UI wait below opens with park(), and the gate is
                    # still parked at THIS event's target, so without an arm
                    # here the next click fired on the first pass after the
                    # load, skipping the player's idle time.  Room entries
                    # that start timers (the Monkey Island beach's LS_200
                    # waits 180 frames before Herman steps in) then race the
                    # click.
                    nxt = events[i + 1] if i + 1 < n else None
                    if (step.frame_indexed and nxt is not None and nxt["kind"] in UI_KINDS
                            and nxt.get("_src") == ev.get("_src")
                            and ev.get("loop") is not None and nxt.get("loop") is not None):
                        delta = (nxt["loop"] - ev["loop"]) & 0xFFFF
                        if delta < 0x8000:
                            step.arm_at(step.read_loop() + delta)
                    i += 1
                    continue
                # An intercepted load (proximity trigger, no UI commit):
                # re-walk the ego into the trigger zone on a running machine.
                step.arm()
                detail = fire_event(client, ev)
                step.arm()
                live = park(False, args.event_timeout)
                if live is None:
                    # Seen once (the sixth Melee-map encounter):
                    # every settle input idle, no park for 60 s.  Re-arm and
                    # give it one more short wait; if it still will not
                    # park, carry on from the live state -- the next event's
                    # precondition wait parks or diverges with the same
                    # evidence, and a lost encounter is not a divergence.
                    print(f"[replay]   WARN: no park after the walk; re-arming once",
                          flush=True)
                    step.arm()
                    live = park(False, 15.0)
                if live is None:
                    live = _read_live(client, room_addr, False, loop_addr)
                    print(f"[replay]   WARN: still no park; continuing from the live "
                          f"state (room {live['room']})", flush=True)
                emit(ev, live)
                print(f"[replay] {i+1}/{n} room {ev.get('from')}→{target}  {detail}"
                      + ("" if live["room"] == target else
                         f"  WARN: parked in room {live['room']} (transient "
                         f"close-up, or the trigger did not fire)"), flush=True)
                i += 1
                continue

            if kind not in UI_KINDS:
                print(f"[replay] {i+1}/{n} unknown kind {kind!r}, skipping", flush=True)
                i += 1
                continue

            if maze is not None and ev["room"] == int(maze["room"]):
                # The recorded maze stretch: every event up to the first room
                # load that LEAVES the maze room.  Played by policy (see
                # play_maze_episode); the recorded clicks are only the player's
                # own random maze, so none of them is replayed.
                j_exit = None
                for k2 in range(i, n):
                    e2 = events[k2]
                    if e2.get("_src") != ev.get("_src") or e2["kind"] == "end":
                        break
                    if e2["kind"] == "room" and e2["room"] != int(maze["room"]):
                        j_exit = k2
                        break
                if j_exit is not None and events[j_exit]["room"] == int(maze["exit_room"]):
                    live, stats = play_maze_episode(i, j_exit)
                    print(f"[replay] {i+1}-{j_exit}/{n} room={maze['room']} maze by policy: "
                          f"{stats['steps']} cave click(s), {stats['loads']} teleport(s), "
                          f"{stats['crossings']} recovery crossing(s) "
                          f"in {stats['used']} game frames (recording: "
                          f"{j_exit - i} events, {stats['span']} frames); "
                          f"{stats['why']}", flush=True)
                    if live is None or live["room"] != int(maze["exit_room"]):
                        return diverged(f"in the maze (events {i+1}-{j_exit}/{n}): "
                                        f"{stats['why']}; live room="
                                        f"{live['room'] if live else '?'}, expected "
                                        f"{maze['exit_room']}. Last good event: {i}/{n}.")
                    emit(events[j_exit], live)
                    print(f"[replay] {j_exit+1}/{n} room {events[j_exit].get('from')}→"
                          f"{events[j_exit]['room']}  observation (maze left)", flush=True)
                    i = j_exit + 1
                    continue

            if (policy is not None and kind == "dialogue"
                    and ev.get("msg_id") == MSG_ID_DYNAMIC):
                # A run of choices on STATE-BUILT menus (an insult fight):
                # played by policy, not by index -- see MenuPolicy.
                j = i
                while (j + 1 < n and events[j + 1]["kind"] == "dialogue"
                       and events[j + 1].get("msg_id") == MSG_ID_DYNAMIC
                       and events[j + 1]["room"] == ev["room"]
                       and events[j + 1].get("_src") == ev.get("_src")):
                    j += 1
                live, stats = play_policy_episode(i, j)
                if live is None:
                    return diverged(f"in the state-built menus at events {i+1}-{j+1}/{n} "
                                    f"(room {ev['room']}): {stats['why']}")
                print(f"[replay] {i+1}-{j+1}/{n} room={ev['room']} fight by policy: "
                      f"{stats['choices']} choice(s), {stats['pages']} page flip(s); "
                      f"{stats['why']}; learned {rs.progress_summary(live.get('progress'))}"
                      f"  f={step.frames_run}", flush=True)
                if live["room"] == ev["room"] and not stats["why"].startswith("a static menu"):
                    return diverged(f"in the state-built menus at events {i+1}-{j+1}/{n} "
                                    f"(room {ev['room']}): {stats['why']} (recording: "
                                    f"{j - i + 1} choices, {stats['span']} frames)")
                nxt = events[j + 1] if j + 1 < n else None
                need = nxt.get("progress") if nxt else None
                # Scored by COUNT per range (replay_state.progress_shortfall):
                # the recorded set is one random draw, not a requirement.
                missing = rs.progress_shortfall(need, live.get("progress")) if need else []
                if (missing and extras_used < args.fight_extra
                        and not upcoming_fight(j + 1, ev["room"])):
                    tpl = episode_template(i, j)
                    if tpl:
                        events[j + 1:j + 1] = tpl
                        n = len(events)
                        expected = rs.expected_obj_tables(events, base_obj)
                        extras_used += 1
                        names = "; ".join(missing)
                        print(f"[replay]   fight: the recording had learned more by here "
                              f"({names}); taking another encounter "
                              f"({extras_used}/{args.fight_extra}: events "
                              f"{j+2}-{j+1+len(tpl)} are a replay of the last one)", flush=True)
                elif missing:
                    why = ("another fight is recorded next" if upcoming_fight(j + 1, ev["room"])
                           else (f"the --fight-extra budget ({args.fight_extra}) is spent"
                                 if extras_used >= args.fight_extra else "no encounter to copy"))
                    print(f"[replay]   info: the recording had learned more by here "
                          f"({'; '.join(missing)}); {why}", flush=True)
                i = j + 1
                continue

            # Retry group: i..j
            j = i
            key = _group_key(ev)
            while (j + 1 < n and events[j + 1]["kind"] == kind
                   and _group_key(events[j + 1]) == key
                   and events[j + 1]["room"] == ev["room"]):
                j += 1
            size = j - i + 1
            after = events[j + 1] if j + 1 < n else None

            # Step until this group's precondition holds at a park.  When the
            # event sits in a room the previous (intercepted) `room` event
            # tried to trigger -- a Melee-map encounter: a roaming pirate
            # has to reach the ego's node -- the wait is for a RANDOM
            # trigger, not a scripted effect, and every park/arm cycle costs
            # a monitor round trip, so the game only runs a few times real
            # speed here even under warp.  Give such waits --trigger-timeout.
            prev_ev = events[i - 1] if i >= 1 else None
            trigger_wait = (prev_ev is not None and prev_ev["kind"] == "room"
                            and prev_ev["room"] == ev["room"]
                            and prev_ev.get("from") not in (None, ev["room"]))
            wait_s = max(args.event_timeout, args.trigger_timeout) if trigger_wait \
                else args.event_timeout
            deadline = time.time() + wait_s
            # GAME-FRAME budget for reaching this event's precondition, from
            # the recorded span since the previous event (scaled like a
            # retry group).  The wall clock alone is wrong here: every park
            # cycle costs a monitor round trip, so a scripted stretch with
            # many message gaps (the gym lesson: 7,061 recorded frames to
            # the next menu) runs at a few thousand frames per minute and a
            # 60 s wait gave up before the menu could exist.
            # The wall clock stays as a hard cap only.
            wait_budget = None
            if (prev_ev is not None and prev_ev.get("_src") == ev.get("_src")
                    and prev_ev.get("frames") is not None and ev.get("frames") is not None):
                wait_budget = (int(((ev["frames"] - prev_ev["frames"]) & 0xFFFF)
                                   * args.retry_factor) + args.retry_margin)
            frames_wait0 = step.frames_run
            hard_cap = time.time() + max(600.0, 10 * wait_s)
            wait_t0 = time.time()
            wait_cycles = 0
            detour_menu = None       # an unrecorded conversation's menu, last park
            detour_declined = False  # we declined one in this wait
            detour_refired = False   # the recorded load re-fired after a detour
            skip_group = False       # a recorded detour the live game did not take
            while True:
                live = park(kind == "dialogue", deadline - time.time())
                if live is None:
                    return diverged(f"before event {i+1}/{n} ({kind}): engine never "
                                    f"parked within {args.event_timeout:.0f}s")
                wait_cycles += 1
                if live["room"] != ev["room"] and not live["cut"] and wait_cycles > 1:
                    k2 = recorded_detour_skip(i, live)
                    if k2 is not None:
                        e2 = events[k2]
                        rooms = sorted({events[m]["room"] for m in range(i, k2)})
                        print(f"[replay]   recorded detour not taken: live room "
                              f"{live['room']} is where the recording arrived at event "
                              f"{k2+1} ({e2.get('from')}→{e2['room']}) after events "
                              f"{i+1}-{k2} (rooms {rooms}); state matches there, "
                              f"skipping them", flush=True)
                        emit(e2, live)
                        next_i = k2 + 1
                        skip_group = True
                        break
                if live["room"] != ev["room"] and not live["cut"]:
                    # An UNRECORDED detour.  The Melee map's entry script
                    # starts a roaming pirate from the third map visit on,
                    # sword or no sword (room 85 entry: Var[217] > 2 and
                    # G195 < 3), and when the ego's destination node is his
                    # he stops the ego in room 49 with a menu the recording
                    # never saw -- 1 map walk in ~25 across chain runs 2-7
                    # (event 100 of prep work: 85→49 for 85→33).
                    # Random on the game's side, so not a divergence: decline
                    # with the menu's LAST option ("Sorry to bother you.
                    # I'll be on my way." -- MI1's menus end with the exit
                    # line; with a sword the same menu offers the fight in
                    # the middle), once two parks show the same menu (menus
                    # are built over several passes), and when the game puts
                    # the ego back in the room the recorded load left from,
                    # re-fire that load (the map click has to be made again).
                    _, _, dl = _read_state(client, room_addr, want_dlg=True)
                    if dl and dl[1]:
                        menu = (dl[1], bytes(dl[8:14]))
                        if menu == detour_menu:
                            idx = min(dl[1], 6) - 1
                            print(f"[replay]   unrecorded conversation in room {live['room']} "
                                  f"(menu msgs {list(dl[8:8 + idx + 1])}, expected room "
                                  f"{ev['room']}): declining with option {idx}", flush=True)
                            dispatch_dialogue(client, {"dlg_index": idx})
                            detour_menu = None
                            detour_declined = True
                            detour_refired = False
                            deadline = max(deadline, time.time() + wait_s)
                            step.arm()
                            continue
                        detour_menu = menu
                    elif (detour_declined and not detour_refired
                          and prev_ev is not None and prev_ev["kind"] == "room"
                          and live["room"] == prev_ev.get("from")
                          and prev_ev["room"] != live["room"] and wait_cycles > 2):
                        # Only after a decline: a RECORDED encounter wait
                        # (85→49 for a pirate to reach the ego) also parks
                        # in the from-room with the target unmet, and
                        # re-clicking the destination there sent the ego to
                        # the next node instead (chain run 9, event 280).
                        # The load was the effect of the last scene click in
                        # that room (the map hotspot's own script walks and
                        # loads); a plain walk to the recorded spot would not
                        # run it, so re-fire THAT click.
                        src_ev = next((events[m] for m in range(i - 2, -1, -1)
                                       if events[m].get("_src") == prev_ev.get("_src")
                                       and events[m]["kind"] in ("scene", "click")
                                       and events[m]["room"] == live["room"]), None)
                        detour_refired = True
                        deadline = max(deadline, time.time() + wait_s)
                        if src_ev is not None:
                            print(f"[replay]   back in room {live['room']} after an unrecorded "
                                  f"detour: re-firing event {events.index(src_ev) + 1} "
                                  f"({src_ev['kind']} obj={src_ev.get('obj')}) for the load "
                                  f"{prev_ev.get('from')}→{prev_ev['room']}", flush=True)
                            step.arm()
                            if src_ev.get("click_vm") and src_ev["click_vm"][0] is not None:
                                dispatch_click(client, {"vmx": src_ev["click_vm"][0],
                                                        "vmy": src_ev["click_vm"][1],
                                                        "cur": src_ev.get("click_cur")})
                            else:
                                fire_event(client, src_ev)
                            step.arm()
                            continue
                if wait_cycles == 3 and not _pre_ok(ev, live, ctx):
                    # Say WHICH condition holds the wait (room is the obvious
                    # one; the verb-script / cursor gates are not).
                    dlg = live.get("dlg") or b""
                    print(f"[replay]   waiting for event {i+1} ({kind} @ room {ev['room']}): "
                          f"live room={live['room']} verb_script={live.get('verb_script')} "
                          f"cursor_on={live.get('cursor_on')} cut={live['cut']} "
                          f"dlg_count={dlg[1] if dlg else '-'}; recorded "
                          f"verb_script={ev.get('verb_script')} cursor_on={ev.get('cursor_on')} "
                          f"cut={ev.get('cut')}" + (f"; conversation gate dlg_vs={ctx.get('dlg_vs')}"
                                                   if ctx.get('dlg_vs') is not None else ""),
                          flush=True)
                if wait_cycles % 25 == 0:
                    # A wait that makes no progress is invisible otherwise: say
                    # how fast the game is actually running under the cycles.
                    print(f"[replay]   waiting for event {i+1} ({kind} @ room "
                          f"{ev['room']}): {wait_cycles} parks, "
                          f"{(step.frames_run - frames_wait0) & 0xFFFF} game frames, "
                          f"{time.time() - wait_t0:.0f}s; live room={live['room']} "
                          f"ego={tuple(live['ego'])}", flush=True)
                if ctx["dlg_room"] is not None and live["room"] != ctx["dlg_room"]:
                    ctx["dlg_vs"] = ctx["dlg_room"] = None     # left the room
                if _pre_ok(ev, live, ctx):
                    break
                used_wait = (step.frames_run - frames_wait0) & 0xFFFF
                if (time.time() >= deadline and wait_budget is not None
                        and used_wait < wait_budget and time.time() < hard_cap):
                    deadline = time.time() + 30.0      # frames owed: keep stepping
                if time.time() >= deadline:
                    d = rs.compare_state(ev, expected[i], live, touched, args.strict_objs)
                    msg = (f"before event {i+1}/{n} ({kind} @ room {ev['room']}): parked "
                           f"with live room={live['room']} cutscene={live['cut']}"
                           + (f" after a {wait_s:.0f}s trigger wait" if trigger_wait else "")
                           + (f"; {used_wait} game frames stepped in {wait_cycles} parks / "
                              f"{time.time() - wait_t0:.0f}s (budget {wait_budget}, "
                              f"recording spent {(ev['frames'] - prev_ev['frames']) & 0xFFFF})"
                              if wait_budget is not None else ""))
                    if kind == "dialogue":
                        dlg = live.get("dlg") or b""
                        msg += (f"; expected dlg_choice_ids={ev.get('dlg_choice_ids')}, "
                                f"live count={dlg[1] if dlg else '?'} "
                                f"ids={list(dlg[2:8]) if dlg else '?'}")
                    return diverged(msg + f". Last good event: {i}/{n}.", d)
                step.arm()        # not yet — one more step
            if skip_group:
                i = next_i
                continue

            if (args.split_at is not None and args.split_out
                    and i + 1 >= args.split_at and not split_done):
                split_done = True
                # A chunk boundary: this park is quiescent, the state is the
                # chunk's anchor, the rest of the events are the chunk.
                sa = rs.capture_anchor(client, halt, resume, room_addr,
                                       ACTOR_X_ADDR, ACTOR_Y_ADDR,
                                       note=f"split of {os.path.basename(args.input)} at event {i+1}")
                sdst = os.path.splitext(args.split_out)[0] + ".state.json"
                with open(sdst, "w") as f:
                    json.dump(sa, f, indent=1)
                    f.write("\n")
                with open(args.split_out, "w") as f:
                    for k2, e2 in enumerate(events[i:]):
                        rec = {k: v for k, v in e2.items()
                               if k not in ("click_vm", "click_cur", "_src")}
                        if k2 == 0 and not rec.get("obj_base") and expected[i] is not None:
                            rec["obj_base"] = expected[i].hex()    # chunk is self-contained
                            rec["obj_changes"] = {}
                        f.write(json.dumps(rec) + "\n")
                print(f"[replay] split: {len(events) - i} events from {i+1} → "
                      f"{args.split_out} (+ anchor {sdst}, room {sa['room']})", flush=True)
            if transcript is not None and anchor_path is None and new_anchor is None:
                # The first park is quiescent by construction: a clean anchor
                # for the upgraded recording.
                new_anchor = rs.capture_anchor(client, halt, resume, room_addr,
                                               ACTOR_X_ADDR, ACTOR_Y_ADDR,
                                               note=f"anchor for {os.path.basename(args.save_as)}")

            diff = rs.compare_state(ev, expected[i], live, touched, args.strict_objs)
            for line in diff.lines():
                print(line, flush=True)
            if not diff.ok:
                return diverged(f"before event {i+1}/{n} ({kind}): game state differs "
                                f"from the recording. Last good event: {i}/{n}.")

            # Frame budget: what the recording spent between the group's first
            # member and the event after it (`frames`, CIA1 TB), scaled.  Old
            # recordings have only `loop` passes: a pass advances script
            # delays by at most 6 jiffies, so loops*6 is the conservative span.
            attempts = size + (0 if kind in ("click", "dialogue") else args.retry_extra)
            if (kind == "dialogue" and after is not None and after["kind"] == "room"
                    and after.get("from") == ev["room"]):
                # A choice that leaves the room (declining a Melee-map
                # encounter: "Sorry to bother you") can be presented AGAIN
                # before the engine ever parks elsewhere -- the ego lands on
                # the map node where the next roaming pirate already stands,
                # a new encounter re-runs the greeting and the same menu is
                # back.  Re-choosing is what the player would do.
                attempts = size + args.retry_extra
            span = None
            tail = after if after is not None else events[j]
            if ev.get("_src") != tail.get("_src"):
                tail = events[j]                 # next recording: its clock is unrelated
            if ev.get("frames") is not None and tail.get("frames") is not None:
                span = (tail["frames"] - ev["frames"]) & 0xFFFF
            elif ev.get("loop") is not None and tail.get("loop") is not None:
                # a pass spans up to ~16 frames while walking/scrolling
                span = ((tail["loop"] - ev["loop"]) & 0xFFFF) * 16
            budget = (int(span * args.retry_factor) + args.retry_margin
                      if span is not None else None)

            # RETRY UNIT.  A timed puzzle is "walk somewhere, then act before
            # the world changes" (the kitchen: step on the plank end, the
            # seagull flies, grab the fish before it lands).  Retrying the act
            # alone can never succeed.  So the unit may widen back to the
            # nearest preceding walk click -- at once when the recording shows
            # the player repeating exactly that unit (their failed attempt
            # precedes it), otherwise only after the single-event retries have
            # had the budget.
            a = _preceding_click(events, i) if kind != "click" else None
            # A two-object sentence's completing click: the unit is the verb
            # and the first object too, from the SECOND try on, and its
            # members park between them like the player's clicks did (the
            # sentence machine SC_004 has to see each one) -- never the
            # fast path, which is for "act before the world changes".
            sa = _sentence_start(events, i) if size == 1 else None
            sentence_unit = sa is not None and j - sa + 1 <= 8
            if sentence_unit:
                a = sa
            seq_unit = events[a:j + 1] if (a is not None and j - a + 1 <= 8) else None
            recorded_repeat = bool(seq_unit) and a >= len(seq_unit) and all(
                _same_event(x, y) for x, y in zip(events[a - len(seq_unit):a], seq_unit))
            if recorded_repeat:
                print(f"[replay]   retry unit = events {a+1}-{j+1} (the recording "
                      f"repeats this {len(seq_unit)}-event sequence)", flush=True)
            elif sentence_unit:
                print(f"[replay]   retry unit = events {a+1}-{j+1} (verb {ev['v107']} + "
                      f"object {ev['v108']} + this click complete one sentence)", flush=True)

            skip_at = [-10**6]        # frames_run offset of the last skip press
            def observe(after_ev, idx_after, from_room, obs_live):
                """Step to the park where the effect is judged.  Parks inside
                a cutscene, or inside a conversation that still owns clicks
                (the gaps between an NPC's lines), are not decision points."""
                obs_deadline = time.time() + args.event_timeout
                last_menu = [None]        # see the unexpected-menu branch
                idle_parks = [0]          # see the idle-click bound below
                walk_end = [None]         # see the folded-commit walk below
                while True:
                    l = park((bool(after_ev) and after_ev["kind"] == "dialogue")
                             or kind == "dialogue",
                             obs_deadline - time.time())
                    if l is None:
                        return None
                    if post_ok(after_ev, idx_after, l, from_room):
                        return l
                    if ((click_first or (kind == "click" and ev.get("commit_obj")))
                            and l.get("walking") and l["room"] == from_room
                            and (budget is None
                                 or ((step.frames_run - frames0) & 0xFFFF) < budget)):
                        # The real click's own walk is still in flight: the
                        # recorded delta runs from the COMMIT, which the
                        # recorder saw at arrival, so the park comes a walk
                        # too early.  Not a decision point; keep stepping.
                        # Also a plain click that carries a folded commit
                        # (a pool-id object: exits, the dam 40191): its
                        # walk can be far longer live than recorded once
                        # the ego spawns elsewhere -- since 2026-10-19 the engine places
                        # pool-id loadRoomWithEgo spawns, so the seesaw ->
                        # fork arrival is the footholds, not beside the dam
                        # the oars recording stood at.
                        if not click_first:
                            walk_end[0] = -1
                        step.arm_at(step.read_loop() + 8)
                        continue
                    if (walk_end[0] is not None and l["room"] == from_room
                            and not l["cut"]):
                        # ... and once that longer walk ends, the sentence
                        # only runs on arrival: give it the span the
                        # recording spent from the click, counted from the
                        # arrival (the dam: arrival park, gunpowder still
                        # held).
                        used = (step.frames_run - frames0) & 0xFFFF
                        if walk_end[0] < 0:
                            walk_end[0] = used
                        if (used - walk_end[0] < (span or 0)
                                and (budget is None or used < budget)):
                            step.arm_at(step.read_loop() + 8)
                            continue
                    if (kind == "dialogue" and l.get("dlg") and l["dlg"][1]
                            and _pre_ok(ev, l, ctx)):
                        # The menu this group chose from is up AGAIN after
                        # the choice was consumed (a choice empties it): a
                        # decision point, not a gap to wait out -- let the
                        # retry loop choose again.
                        return l
                    in_conv = (ctx.get("dlg_vs") is not None
                               and l.get("verb_script") == ctx["dlg_vs"]
                               and l["room"] == ctx.get("dlg_room"))
                    # The conversation that will show the next recorded menu
                    # already owns clicks (its verb script is live) but the
                    # menu is not up yet: the NPC is still greeting, and the
                    # gate parked in a gap between lines.  Keep stepping --
                    # `in_conv` only knows a conversation after its first
                    # choice, so the FIRST menu of one used to be judged at
                    # whatever gap came first (the storekeeper).
                    # More generally: the NEXT recorded event is a dialogue
                    # choice in this room and no menu is up.  The recorder
                    # sees every commit, so nothing the player did stands
                    # between here and that menu -- the NPC is talking and
                    # the only move is to wait.  The verb script is no guide:
                    # the circus menu is offered under the room's LS_209 and
                    # the brothers' reaction runs under SC_014, so a
                    # "same script as at the choice" test lost the
                    # conversation at its first gap.
                    # A menu already up does not change that (chain run 8,
                    # mansion foyer: the sheriff's menu read `count=1
                    # msgs=[36]` at the park after the skipped fight, the
                    # recorded one had more; it is the branch below that
                    # waits for it within the budget).
                    if (not in_conv and after_ev is not None
                            and after_ev["kind"] == "dialogue"
                            and l["room"] == after_ev["room"]):
                        in_conv = True
                    # ... unless the group is a plain CLICK and the game is
                    # idle: nothing walking, no cutscene, no menu, the verb
                    # script back to the one the click was made under.  A
                    # talk click that missed its actor (it had moved) opens
                    # no conversation, and waiting the whole budget for one
                    # left no try for the re-aim (the cannibal
                    # village).  Twelve idle parks (~100 frames) is the gap
                    # between an NPC's lines; a greeting takes longer only
                    # with a message up, which is not idle.
                    if (kind == "click" and in_conv and not l.get("walking")
                            and not l["cut"] and not (l.get("dlg") and l["dlg"][1])
                            and l.get("verb_script") == ev.get("verb_script")
                            and not l.get("msg")):
                        idle_parks[0] += 1
                        if idle_parks[0] >= 12:
                            return l
                    else:
                        idle_parks[0] = 0
                    # A live cutscene is "effect in progress" when the next
                    # recorded event was NOT inside one -- and also when it
                    # is a room load that was recorded inside the cutscene
                    # the group starts (the jail doorway starts SC_118, which
                    # spends its first 240 frames in the jail before
                    # loadRoom(0); the park landed there and "did the room
                    # move" was judged too early).
                    if l["cut"] and (not (after_ev or {}).get("cut")
                                     or (after_ev is not None and after_ev["kind"] == "room"
                                         and l["room"] == from_room)):
                        # A running cutscene cannot be hurried and may last
                        # minutes (the mansion fight: 4600+ frames), so the
                        # wall clock is the wrong bound: restart the deadline
                        # while it is seen running and let the group's GAME-
                        # FRAME budget end it.  Parks inside it (message
                        # gaps) are not decision points.
                        used = (step.frames_run - frames0) & 0xFFFF
                        if budget is not None and used >= budget:
                            return l
                        # The recording's next event came AFTER this cutscene
                        # ended (the recorder sees no clicks inside one), so a
                        # live cutscene still running past that span is one
                        # the player SKIPPED: press skip, a no-op without an
                        # override like the real SPACE.  park()'s room rule
                        # cannot catch this case -- a cutscene with message
                        # gaps parks in every gap, so its wait never times out.
                        # Slack: 120 frames, or 10% of a long span.  A
                        # cutscene's length in game frames moves with the
                        # main loop's cost wherever a script polls per pass
                        # (isScriptRunning loops): room 053's sentence-line
                        # gags (LS_210/LS_211, ~4600-4850 frames) ran 3-6%
                        # longer once the line was drawn during them
                        # (2026-10-19; measured 8113 -> 8405 frames for
                        # LS_210), so a flat 120 pressed skip at a different
                        # point of the gag than the player did.
                        if (span is not None and l.get("ovr")
                                and used > span + max(120, span // 10)
                                and used - skip_at[0] > 150):
                            dispatch_skip(client)
                            skip_at[0] = used
                            print(f"[replay]   cutscene in room {l['room']} has run "
                                  f"{used} frames since the event; the recording moved "
                                  f"on after {span}: pressing skip", flush=True)
                        obs_deadline = max(obs_deadline,
                                           time.time() + args.event_timeout)
                        step.arm()
                        continue
                    if in_conv:
                        # A menu waiting for input never settles further:
                        # if a later event is already reachable, stop here.
                        if (after_ev or {}).get("kind") == "room" \
                                and skip_ahead(idx_after, l) is not None:
                            return l
                        if l.get("dlg") and l["dlg"][1]:
                            # A menu IS up and it is not the recorded one
                            # (post_ok failed above).  Either the conversation
                            # took another branch -- a decision point -- or
                            # the menu is still being BUILT: the gym's SC_057
                            # adds Smirk's options over several passes with
                            # delays between them, the gate treats an open
                            # menu as settled, and a park after the first
                            # option read `count=1 msgs=[114]` where the
                            # finished menu was the recorded [111,112,113,126]
                            # (chain run 5, event 235) -- and
                            # run 6 read `count=2 msgs=[113,114]` at TWO
                            # consecutive parks, so stability is no test
                            # either: the build pauses for Smirk's lines.
                            # A different branch cannot be told from a slow
                            # build, so wait for the recorded menu within
                            # the group's game-frame budget like any other
                            # conversation gap; a real divergence costs one
                            # budget and is then reported with the live menu.
                            menu = (l["dlg"][1], bytes(l["dlg"][8:14]))
                            if menu != last_menu[0]:
                                last_menu[0] = menu
                                print(f"[replay]   menu up {list(l['dlg'][8:8 + min(l['dlg'][1], 6)])} "
                                      f"is not the recorded one (msg {after_ev.get('msg_id')}): "
                                      f"still building, or another branch -- waiting within "
                                      f"the budget", flush=True)
                        # The NPC is still talking (its verb script owns
                        # clicks, no menu up).  Like a cutscene, a
                        # conversation cannot be hurried and parks in every
                        # message gap, so the wall clock is the wrong bound:
                        # the Fettucini brothers' bickering after "Why are
                        # you dressed up..." is 3157 recorded frames, and
                        # the 60 s deadline gave up at 1924 with the recorded
                        # menu still ahead.  The group's GAME-
                        # FRAME budget ends the wait.
                        used = (step.frames_run - frames0) & 0xFFFF
                        if budget is not None and used >= budget:
                            return l
                        obs_deadline = max(obs_deadline,
                                           time.time() + args.event_timeout)
                        step.arm()
                        continue
                    if args.debug:
                        print(f"[replay]   observe: judging here -- in_conv={in_conv} "
                              f"dlg_vs={ctx.get('dlg_vs')} dlg_room={ctx.get('dlg_room')} "
                              f"live vs={l.get('verb_script')} room={l['room']} cut={l['cut']} "
                              f"dlg_count={(l.get('dlg') or [0,0])[1]} "
                              f"walking={l.get('walking')} ego={l.get('ego')} "
                              f"used={(step.frames_run - frames0) & 0xFFFF}", flush=True)
                    return l

            def skip_ahead(idx_after, l):
                """Is the live state what a LATER event expects, and did the
                recording's state actually change on the way there?  Then
                the events in between are the player's failed attempts."""
                if after is None or after["kind"] == "end":
                    return None
                if after["kind"] == "room":
                    # A consequence load the recording LEFT again before the
                    # engine could park: a close-up plays its lines back to
                    # back (no idle frame), so room 43 -> 76 -> 43 lands at
                    # a park back in 43 with both room events behind us, and
                    # "did the room move" is false forever.  Skip to the
                    # first later non-room event when its precondition and
                    # hard state hold here -- a dialogue is gated by its
                    # recorded line being on the menu; anything else also
                    # needs the live run to have spent at least the frames
                    # the recording did getting there (an excursion cannot
                    # play faster than it did for the player).
                    if l["room"] != ev["room"]:
                        return None
                    k2 = idx_after
                    while k2 < n and events[k2]["kind"] == "room":
                        k2 += 1
                    if k2 >= n or k2 == idx_after or events[k2]["kind"] == "end":
                        return None
                    e2 = events[k2]
                    if e2["room"] != l["room"] or e2.get("_src") != ev.get("_src"):
                        return None
                    l2 = (_read_live(client, room_addr, True, loop_addr)
                          if e2["kind"] == "dialogue" and not l.get("dlg") else l)
                    if not _pre_ok(e2, l2, ctx):
                        return None
                    sg = _state_sig(e2.get("inv"), expected[k2], touched)
                    mine = _state_sig(l2["inv"], l2["obj"] if expected[k2] is not None else None,
                                      touched)
                    if sg is None or sg != mine:
                        return None
                    if e2["kind"] != "dialogue":
                        if ev.get("frames") is None or e2.get("frames") is None:
                            return None
                        need = (e2["frames"] - ev["frames"]) & 0xFFFF
                        if ((step.frames_run - frames0) & 0xFFFF) + 60 < need:
                            return None
                    return k2
                if l["room"] != ev["room"]:
                    # The click already took the ego where a LATER attempt
                    # took the player: on the Monkey Island map the first
                    # click on the room-4 spot stopped short in the v2
                    # recording, the second one went in, and the replay's
                    # first click went straight in.  Skip to
                    # that room event when every event before it is still
                    # in this room (retries, not an excursion), it enters
                    # the live room from here, and the hard state agrees.
                    for k2 in range(idx_after, min(n, idx_after + SKIP_AHEAD_HORIZON)):
                        e2 = events[k2]
                        if e2.get("_src") != ev.get("_src") or e2["kind"] == "end":
                            return None
                        if e2["kind"] == "room":
                            if (e2.get("from") != ev["room"]
                                    or e2.get("to_room", e2["room"]) != l["room"]):
                                return None
                            sg = _state_sig(e2.get("inv"), expected[k2], touched)
                            mine = _state_sig(l["inv"], l["obj"] if expected[k2] is not None
                                              else None, touched)
                            return k2 if sg is not None and sg == mine else None
                        if e2["room"] != ev["room"]:
                            return None
                    return None
                base = _state_sig(after.get("inv"), expected[idx_after], touched)
                if base is None:
                    return None
                for k2 in range(idx_after + 1, min(n, idx_after + SKIP_AHEAD_HORIZON)):
                    e2 = events[k2]
                    if e2["kind"] in ("room", "end") or e2["room"] != after["room"]:
                        return None
                    sg = _state_sig(e2.get("inv"), expected[k2], touched)
                    # Symmetric: score the live state with the same object
                    # table availability as the recording's.
                    mine = _state_sig(l["inv"], l["obj"] if expected[k2] is not None else None,
                                      touched)
                    # Room only, not the full precondition: a dialogue
                    # event's menu may still be seconds away (the NPC's
                    # reaction lines come first) -- the main loop's
                    # precondition wait handles that once we are there.
                    if (sg is not None and sg != base and sg == mine
                            and e2["room"] == l["room"]):
                        return k2
                return None

            frames0 = step.frames_run
            loads_at["v"] = live.get("loads")
            done = False
            click_first = False      # set per member below; read by observe()
            # Index of a member in `events`; a synthetic retry member (see
            # retry_by_object) carries the group's own index instead.
            _mi = lambda m: m["_idx"] if "_idx" in m else events.index(m)
            def retry_by_object():
                """The click stood in for a commit on an object the directory
                does not list (a synthetic exit, Herman's village hotspot)
                and was lost -- something else took the click, or nothing
                did.  Retry as the sentence itself, by object id: the engine
                walks to the object and runs its handler whoever stands on
                the spot."""
                nonlocal attempts
                tgt = ev["commit_obj"]
                print(f"[replay]   the click stood in for a commit on obj {tgt} "
                      f"(verb {ev.get('v107', 10)}); retrying as that sentence by "
                      f"object id", flush=True)
                plan.append([{"kind": "scene", "obj": tgt, "v107": ev.get("v107", 10),
                              "v108": 0, "v109": 0, "v110": 0, "room": ev["room"],
                              "frames": ev.get("frames"), "loop": ev.get("loop"),
                              "_src": ev.get("_src"), "_synthetic": True, "_idx": i}])
                attempts = max(attempts, k + 2)

            def reaim_npc():
                """A lost click that was aimed at an ACTOR: re-aim it at the
                live NPC nearest the recorded spot (see the comment below);
                grants one more try.  Reads/writes the group's loop state."""
                nonlocal attempts, live
                # The click changed the room without committing an
                # object: it landed on an ACTOR (the Monkey Island
                # map's LS_203 sends the ego into the jungle to meet
                # the monkey when a click hits its dot), and actors move
                # -- LS_200 walks the dot with RAND, so the recorded
                # spot is empty now (big monkey event
                # 65).  Aim the retry at the live NPC nearest the
                # recorded spot instead.
                npcs, slots = _npc_live_positions(client)
                waited2 = 0
                while (not npcs and slots and waited2 < 400 and live is not None
                       and (budget is None
                            or ((step.frames_run - frames0) & 0xFFFF) < budget)):
                    # A slot holds an actor that is off screen or
                    # still walking: room 2's monkey walks in from
                    # the slot park (-100,-100) when its position
                    # memory is empty, ~2,000 frames, and LS_203
                    # ignores a click on it until LS_202 has seen it
                    # arrive (only then does it start LS_200).  Let
                    # it arrive first; the group's frame budget caps
                    # the wait.
                    step.arm_at(step.read_loop() + 8)
                    live = park(False, args.event_timeout)
                    waited2 += 1
                    npcs, slots = _npc_live_positions(client)
                if waited2:
                    print(f"[replay]   waited {waited2} park(s) of 8 for the NPC to "
                          f"walk on screen: {slots}", flush=True)
                if npcs:
                    rx, ry = (ev.get("vmx") or 0) // 2, ev.get("vmy") or 0
                    a, ax, ay = min(npcs, key=lambda t: abs(t[1] - rx) + abs(t[2] - ry))
                    # Hitbox (obj_class.s): probe x = SCUMM x/2 + 6 in
                    # [npc_x, npc_x+12), y in [draw_y-40, draw_y]: aim
                    # at 2*x, y-2.
                    ev["vmx"], ev["vmy"] = 2 * ax, max(0, ay - 2)
                    ev["cur"] = [ev["vmx"] + 24, ev["vmy"] + 50]
                    print(f"[replay]   the click hit an actor, not a spot: "
                          f"re-aiming at actor {a}'s live position "
                          f"({ax},{ay}) (recorded ({rx},{ry}))", flush=True)
                    # Walk clicks are otherwise never retried
                    # (attempts == size): grant the re-aimed one.
                    attempts = max(attempts, k + 2)   # nonlocal
                else:
                    print(f"[replay]   the click committed no object and changed "
                          f"the room, but no NPC is on screen here (slots "
                          f"{slots}): nothing to re-aim at", flush=True)
            widened = recorded_repeat or sentence_unit
            k = 0
            next_i = j + 1
            plan = [[events[m]] for m in range(i, j + 1)]      # recorded members
            while True:
                used = (step.frames_run - frames0) & 0xFFFF
                if k < len(plan):
                    seq = plan[k]
                else:
                    if k >= attempts or (budget is not None and used >= budget):
                        break
                    if (not widened and seq_unit is not None and budget is not None
                            and used >= budget // 2):
                        widened = True
                        print(f"[replay]   widening the retry unit to events {a+1}-{j+1} "
                              f"(walk + act)", flush=True)
                    seq = seq_unit if widened else [events[j]]
                k += 1
                # A multi-event unit is a TIMED recipe (walk, then act before
                # the world changes), so inside one the members fire FAST: a
                # verb/inv/dialogue waits only for its key to be consumed (no
                # settle park), and a scene commit skips the pre-walk and the
                # re-park -- SC_002's own walkActorToObject does the approach
                # at game speed with no socket in the loop.  Measured on the
                # kitchen fish: parks between the members put the commit ~700
                # game frames after the plank bounce; the player's was 380.
                fast = len(seq) > 1 and not sentence_unit
                for mi, member in enumerate(seq):
                    if (member["kind"] in ("scene", "inv") and member.get("obj")
                            and member["obj"] not in AMBIENT_OBJS
                            and not member.get("_synthetic")):
                        touched.add(member["obj"])
                    if member["kind"] == "dialogue":
                        # Whoever owns clicks now is the conversation; nothing
                        # else may fire in this room until that changes.
                        ctx["dlg_vs"] = live.get("verb_script")
                        ctx["dlg_room"] = live["room"]
                    if commit_waits:
                        live, waited = commit_wait(member, live)
                        frames0 += waited     # the NPC's time, not the try's
                    emit(member, live)
                    rng_note = _rng_step(client, member, args.rng_sync) if not fast else ""
                    # The pre-walk needs a running machine and, under warp, its
                    # wall-clock polls cost game frames.  When the ego already
                    # stands on the recorded spot, commit straight from the park.
                    walk = not fast
                    ego = member.get("ego")
                    if (member["kind"] == "scene" and ego and ego[0] < 0x8000
                            and abs(live["ego"][0] - ego[0]) <= 2
                            and abs(live["ego"][1] - ego[1]) <= 2):
                        walk = False
                    if member["kind"] == "scene" and walk:
                        step.arm()    # the walk needs a running machine
                    click_first = (not fast and k == 1 and not args.no_click_first
                                   and member["kind"] == "scene" and member.get("click_vm")
                                   and member["click_vm"][0] is not None
                                   and _click_on_screen(client, member["click_vm"][0]))
                    if ((fast or click_first) and member["kind"] == "scene"
                            and member.get("click_vm") and member["click_vm"][0] is not None):
                        # The player's object click, as a REAL click: hotspot
                        # resolution, pre-walk and commit-on-arrival all run
                        # in the engine with no socket in the loop -- and the
                        # ego leaves its spot at once, which matters when
                        # standing there re-triggers something (the plank).
                        # Since 2026-10-12 also the FIRST try of every scene
                        # commit whose spot is on screen: the pre-walk, park
                        # and commit sequence put socket latency between the
                        # ego's arrival and the pickup, and the pond's LS_202
                        # cutscene (120 frames after the ego's first move)
                        # won that race in 1 chain run of 4 -- the rope was
                        # never picked up.  A miss (the hotspot moved) is
                        # judged like any failed try; the retries commit by
                        # object id as before.
                        detail = dispatch_click(client, {
                            "vmx": member["click_vm"][0], "vmy": member["click_vm"][1],
                            "cur": member.get("click_cur")}) + f" -> obj {member['obj']}" \
                            + (" (real click first)" if click_first and not fast else "")
                    else:
                        detail = fire_event(client, member,
                                            step if (repark and not fast) else None,
                                            args.commit_grace, walk=walk)
                    hops = 0
                    while (member["kind"] == "click" and member.get("_offscreen")
                           and member.get("commit_obj") and hops < 3):
                        # The click stood in for a commit (a pool-id exit)
                        # but its spot was off screen, so it became a walk,
                        # which commits nothing.  Since 2026-10-15 only a real
                        # click commits, and when the NEXT recorded event is
                        # a plain click in the same room nothing judges this
                        # one undone: the giant monkey head's far-right exit
                        # 40160 (room 12 -> 69) was walked up to and never
                        # taken (bisected).  Let the walk bring
                        # the camera along, then click the spot for real.
                        hops += 1
                        room0 = ev["room"]
                        lw = None
                        for _ in range(64):
                            step.arm()
                            lw = park(False, args.event_timeout)
                            if lw is None or not lw.get("walking") or lw["room"] != room0:
                                break
                        if lw is None or lw["room"] != room0:
                            break
                        member["_offscreen"] = False
                        detail += "; walked, now " + dispatch_click(client, member)
                    early = ""
                    if (member["kind"] == "scene" and member.get("v110") and not fast
                            and args.frame_indexed):
                        # One-pass probe after a sentence-completing click:
                        # the room's verb script resolves the object with
                        # findObject(mouse), so what LS_206 saw at THAT pass
                        # is the only evidence when the sentence silently
                        # fails to form (the chicken on the cable: 1 run in
                        # 3).  Costs one extra park.
                        step.arm_at(step.read_loop() + 1)
                        if step.wait_parked(timeout=10.0):
                            early += "  " + _sentence_probe(client)
                    traced = False
                    if (args.trace_event and args.frame_indexed and not fast
                            and _mi(member) + 1 == args.trace_event
                            and _mi(member) + 1 < len(events)
                            and member.get("loop") is not None
                            and events[_mi(member) + 1].get("loop") is not None):
                        # --trace-event: park every 8 passes until the next
                        # event's recorded delta, dumping the running scripts
                        # and the ego, to see where an effect chain stalls
                        # (the chicken on the cable).
                        t_delta = (events[_mi(member) + 1]["loop"] - member["loop"]) & 0xFFFF
                        t_start = step.read_loop()
                        while True:
                            t_cur = step.read_loop()
                            t_step = 1 if ((t_cur - t_start) & 0xFFFF) < 24 else 8
                            if ((t_cur - t_start) & 0xFFFF) + t_step >= t_delta:
                                break
                            step.arm_at(t_cur + t_step)
                            if not step.wait_parked(timeout=15.0):
                                print("[replay]   trace: no park", flush=True)
                                break
                            tl = _read_live(client, room_addr, False, loop_addr)
                            print(f"[replay]   trace +{(tl['loop'] - t_start) & 0xFFFF}: room={tl['room']} "
                                  f"ego={tl['ego']} walking={tl.get('walking')} cut={tl['cut']} "
                                  f"{_sentence_probe(client)}", flush=True)
                        step.arm_at(t_start + t_delta)
                        traced = True
                    if traced:
                        pass
                    elif args.frame_indexed and not fast:
                        _arm_for_next(step, events, _mi(member) + 1, member)
                        # AFTER the arm: the key just written is consumed only
                        # once the gate releases, and the walk shares its
                        # buffer -- waiting for it on a parked machine times
                        # out and the walk never starts (run 32).
                        if not args.no_early_walk:
                            early += _early_walk(client, events, _mi(member) + 1,
                                                 member, live)
                    else:
                        step.arm()
                    tag = (f"{i+1}/{n}" if size == 1 and attempts == 1
                           else f"{i+1}{'' if size == 1 else '-%d' % (j+1)}/{n} "
                                f"try {k}/{attempts}")
                    if len(seq) > 1:
                        tag += f" [{mi+1}/{len(seq)}{' fast' if fast else ''}]"
                    print(f"[replay] {tag} room={live['room']} {member['kind']:5s} "
                          f"{detail}{rng_note}{early}  f={step.frames_run} "
                          f"p={live.get('loop')}", flush=True)
                    if (fast and mi + 1 < len(seq)
                            and member["kind"] in ("verb", "inv", "dialogue")):
                        if not wait_key_consumed(client):
                            print("[replay]   WARN: debug key not consumed in 3 s",
                                  flush=True)
                        continue          # no park: next member right away
                    if mi + 1 < len(seq):
                        # Inside a unit: park, step through any cutscene the
                        # walk started, then fire the next member at once.
                        live = park(seq[mi + 1]["kind"] == "dialogue", args.event_timeout)
                        while (live is not None and live["cut"] and not seq[mi + 1].get("cut")
                               and (budget is None
                                    or ((step.frames_run - frames0) & 0xFFFF) < budget)):
                            step.arm()
                            live = park(False, args.event_timeout)
                        if live is None:
                            return diverged(f"inside the retry unit at event "
                                            f"{_mi(member)+1}/{n}: engine never "
                                            f"parked within {args.event_timeout:.0f}s")

                obj_before = live["obj"]
                live = observe(after, j + 1, ev["room"], live)
                if live is None:
                    return diverged(f"after event {j+1}/{n}: engine never parked "
                                    f"within {args.event_timeout:.0f}s")
                changed = rs.obj_delta(obj_before, live["obj"])
                if changed:
                    print("[replay]   objects changed: " + ", ".join(
                        f"{rs.obj_name(int(c))}->state {st} owner {ow}"
                        for c, (st, ow) in changed.items()), flush=True)
                if post_ok(after, j + 1, live, ev["room"]):
                    done = True
                    break
                if (after is not None and after["kind"] == "room"
                        and after["room"] != ev["room"] and live["room"] == ev["room"]):
                    print(f"[replay]   not done: room still {live['room']} ego={live['ego']} "
                          f"walking={live.get('walking')} cut={live['cut']} "
                          + _sentence_probe(client), flush=True)
                if (after is not None and after["kind"] == "room"
                        and after["room"] != ev["room"] and live["room"] == ev["room"]
                        and args.frame_indexed):
                    # (Every try, not only the first: the re-aimed or re-clicked
                    # exit of the giant monkey head had its walk in flight when
                    # the last attempt was judged.)
                    # The click's recorded effect is a room load and the
                    # room has not moved when the recorded delta runs out.
                    # Every exit in runs 33-39 was clicked twice for this,
                    # and each retry is another park cycle on the mug's
                    # clock -- so before re-clicking, give the FIRST click
                    # a bounded chance to land (the replay's remaining walk
                    # can be longer than the player's was), and longer
                    # while the ego is still walking.
                    waited = 0
                    cap = max(16, 2 * ((after.get("loop", 0) - ev.get("loop", 0)) & 0xFFFF))
                    while (live is not None and live["room"] == ev["room"]
                           and (live.get("walking") or waited * 8 < cap)
                           and (budget is None
                                or ((step.frames_run - frames0) & 0xFFFF) < budget)):
                        step.arm_at(step.read_loop() + 8)
                        live = park(False, args.event_timeout)
                        waited += 1
                    if live is None:
                        return diverged(f"after event {j+1}/{n}: engine never parked "
                                        f"within {args.event_timeout:.0f}s")
                    if post_ok(after, j + 1, live, ev["room"]):
                        print(f"[replay]   click {k} landed late: room moved after "
                              f"{waited} more park(s) of 8", flush=True)
                        done = True
                        break
                    print(f"[replay]   click {k} lost: room still {live['room'] if live else '?'} "
                          f"after {waited} park(s) of 8"
                          f"{'; re-clicking' if k < attempts else ''}", flush=True)
                    if ev.get("_offscreen"):
                        # The recorded spot was off screen at the first try
                        # (the camera trails the ego's walk), so the click
                        # became a plain walk -- which commits nothing: the
                        # giant monkey head's right exit (room 12, x=859 at
                        # scroll 224) was walked up to and never entered
                        # (big monkey event 299).  The walk has
                        # brought the camera along: click it for real now.
                        ev["_offscreen"] = False
                        attempts = max(attempts, k + 2)
                        print(f"[replay]   the spot was off screen and only walked to; "
                              f"clicking it now that the camera followed", flush=True)
                    if ev["kind"] == "click" and ev.get("commit_obj"):
                        retry_by_object()
                    if ev["kind"] == "click" and ev.get("commit_obj") == 0:
                        reaim_npc()
                if (k == 1 and ev["kind"] == "click" and after is not None
                        and after["kind"] == "dialogue" and not _pre_ok(after, live, ctx)
                        and not (live.get("dlg") and live["dlg"][1])):
                    # A click made to START a conversation (verb up, the
                    # next recorded event is its first choice) that opened
                    # none: the actor it was aimed at had moved -- the
                    # cannibal in the village -- so re-aim it at
                    # the live NPC nearest the recorded spot; or, when the
                    # click stood in for a commit on an object the directory
                    # does not list (Herman in the village is object 40164,
                    # his hotspot, not his actor), commit that sentence by
                    # object id.
                    if ev.get("commit_obj"):
                        retry_by_object()
                    else:
                        reaim_npc()
                if k == 1 and after is not None and after["kind"] not in ("room", "end"):
                    # Say WHY the first try was not judged done: "no recorded
                    # effect" after N tries was a blank wall.
                    if not _pre_ok(after, live, ctx):
                        print(f"[replay]   not done: event {j+2}'s precondition fails "
                              f"(live room={live['room']} verb_script={live.get('verb_script')} "
                              f"cursor_on={live.get('cursor_on')} cut={live['cut']}; recorded "
                              f"room={after['room']} verb_script={after.get('verb_script')} "
                              f"cursor_on={after.get('cursor_on')})", flush=True)
                    else:
                        d1 = rs.compare_state(after, expected[j + 1], live, touched, args.strict_objs)
                        for line in d1.lines("[replay]   not done: "):
                            if "DIFF" in line:
                                print(line, flush=True)
                k2 = skip_ahead(j + 1, live)
                if k2 is not None:
                    why = ("consequence room loads already behind us"
                           if after["kind"] == "room" else "the recording's failed attempts")
                    print(f"[replay]   AHEAD of the recording: live state already matches "
                          f"event {k2+1}; skipping events {j+2}-{k2} ({why})", flush=True)
                    done = True
                    next_i = k2
                    break
                first = (seq_unit[0] if widened and seq_unit else ev)
                if not _pre_ok(first, live, ctx):
                    if (after is not None and after["kind"] == "room"
                            and after["room"] != ev["room"]):
                        # The click's recorded effect is a ROOM CHANGE that
                        # may still be in flight: an edge exit walks the ego
                        # into a proximity trigger, and the gate can park on
                        # the frame the walk ends, before the load fires --
                        # while the room's own verb script has already
                        # flipped (room 48's LS_206: 206 -> 4 as the ego
                        # leaves the platform), so the click's precondition
                        # reads as gone and the group gave up after one try
                        # with the load a frame away (run 33).
                        # Keep stepping, within the budget, until the room
                        # moves or the ego lands somewhere unexpected.
                        while (budget is None
                               or ((step.frames_run - frames0) & 0xFFFF) < budget):
                            step.arm()
                            live = park(False, args.event_timeout)
                            if live is None or live["room"] != ev["room"]:
                                break
                        if live is not None and post_ok(after, j + 1, live, ev["room"]):
                            done = True
                        if live is None:
                            return diverged(f"after event {j+1}/{n}: engine never parked "
                                            f"within {args.event_timeout:.0f}s")
                    break

            if not done:
                d = (rs.compare_state(after, expected[j + 1], live, touched, args.strict_objs)
                     if after is not None and after["kind"] != "room" else None)
                used = (step.frames_run - frames0) & 0xFFFF
                if kind == "dialogue" or (after is not None and after["kind"] == "dialogue"):
                    _, _, dl = _read_state(client, room_addr, want_dlg=True)
                    print(f"[replay]   live menu: count={dl[1]} msgs={list(dl[8:14])} "
                          f"verb_script={live.get('verb_script')}; recorded event "
                          f"{j+1}: msgs={ev.get('dlg_msg_ids')} chose idx {ev.get('dlg_index')} "
                          f"msg {ev.get('msg_id')}", flush=True)
                return diverged(f"after event(s) {i+1}-{j+1}/{n} ({kind}): no recorded "
                                f"effect after {k} attempt(s) / {used} game frames "
                                f"(budget {budget}, recording spent {span}); live "
                                f"room={live['room']} cutscene={live['cut']}. "
                                f"Last good event: {i}/{n}.", d)
            if size > 1 or k != size:
                used = (step.frames_run - frames0) & 0xFFFF
                print(f"[replay]   group {i+1}-{j+1} succeeded on try {k} after "
                      f"{used} game frames (recording: {size} tries, {span} frames)",
                      flush=True)
            i = next_i
        if transcript is not None:
            # The input had no `end` event: give the upgraded recording one, so
            # the next replay of it has a verdict.  Capture it at a park, the
            # same way the recorder does on Ctrl-C.
            live = park(False, args.event_timeout)
            if live is not None:
                emit({"kind": "end"}, live)
                print(f"[replay] end state synthesised at the final park (room "
                      f"{live['room']}, {len(live['inv'])} inventory items)", flush=True)
        step.disable()
        print(f"[replay] RESULT: PASS — {n} events dispatched (no end state recorded; "
              f"re-record to get one)", flush=True)
        return 0
    finally:
        if transcript is not None:
            with open(args.save_as, "w") as f:
                for rec in transcript:
                    f.write(json.dumps(rec) + "\n")
            print(f"[replay] transcript: {len(transcript)} events → {args.save_as}",
                  flush=True)
            dst = os.path.splitext(args.save_as)[0] + ".state.json"
            if anchor_path:
                import shutil
                if os.path.abspath(dst) != os.path.abspath(anchor_path):
                    shutil.copyfile(anchor_path, dst)
                    print(f"[replay] anchor copied → {dst}", flush=True)
            elif new_anchor is not None:
                with open(dst, "w") as f:
                    json.dump(new_anchor, f, indent=1)
                    f.write("\n")
                print(f"[replay] anchor captured at the first park → {dst}", flush=True)



def _dispatch_state_gated(client: ProxyClient, events: list, room_addr: int,
                          event_timeout: float) -> int:
    """Fire each event when its recorded precondition holds; verify the result;
    stop with a located report on the first divergence."""
    for i, ev in enumerate(events, 1):
        kind = ev["kind"]

        # Room transition: ensure the room reaches the recorded target. Two
        # cases, auto-detected: (a) a *consequence* load — the prior scene
        # click already walks the ego to an exit (33->38), so the room changes
        # on its own and no walk is needed; (b) an *intercepted* load (85->57)
        # — no UI commit ever fired, so we must re-walk the ego into the
        # trigger zone (recorded ego pos) to re-fire the proximity poller.
        if kind == "room":
            target = ev["room"]
            live, _, _ = _read_state(client, room_addr, want_dlg=False)
            detail = "(consequence of prior event)"
            if live != target:
                detail = fire_event(client, ev)   # dispatch_walk to trigger zone
            if wait_for_room(client, room_addr, target, timeout=event_timeout) is None:
                live2, _, _ = _read_state(client, room_addr, want_dlg=False)
                print(f"[replay] DIVERGED at event {i}/{len(events)} (room {ev.get('from')}→"
                      f"{target}): live room={live2}, never reached {target}. {detail} "
                      f"Stopping.", flush=True)
                return 1
            print(f"[replay] {i}/{len(events)} room {ev.get('from')}→{target}  {detail}", flush=True)
            continue

        if kind not in ("scene", "verb", "dialogue", "inv", "click"):
            print(f"[replay] {i}/{len(events)} unknown kind {kind!r}, skipping", flush=True)
            continue
        ok, room, cut = wait_precondition(client, ev, room_addr, timeout=event_timeout)
        if not ok:
            print(f"[replay] DIVERGED before event {i}/{len(events)} "
                  f"({kind} @ room {ev['room']}): waited {event_timeout:.0f}s, "
                  f"live room={room} cutscene={cut}.", flush=True)
            if kind == "dialogue":
                _, _, dlg = _read_state(client, room_addr, want_dlg=True)
                print(f"[replay]   expected dlg_choice_ids={ev.get('dlg_choice_ids')}, "
                      f"live dlg_count={dlg[1]} choice_ids={list(dlg[2:8])}", flush=True)
            print(f"[replay]   last good event: {i-1}/{len(events)}. Stopping.", flush=True)
            return 1
        detail = fire_event(client, ev)
        if kind == "click":
            wait_walk_done(client)
        if not verify_post(client, ev):
            print(f"[replay] {i}/{len(events)} {kind:5s} {detail}  "
                  f"(WARN: post-state not confirmed)", flush=True)
        else:
            print(f"[replay] {i}/{len(events)} room={room} {kind:5s} {detail}", flush=True)
    print(f"[replay] done — {len(events)} events dispatched (state-gated)", flush=True)
    return 0


def _dispatch_time_anchored(client: ProxyClient, events: list) -> int:
    """Legacy dispatch: fire events on recorded music_timer offsets."""
    rec_t0 = events[0]["t"]
    client.begin_tx()
    try:
        halt(client)
        replay_anchor = read_timer_halted(client)
        resume(client)
    finally:
        client.end_tx()
    print(f"[replay] anchor: recording_t0=${rec_t0:04x}  replay_t0=${replay_anchor:04x}", flush=True)
    for i, ev in enumerate(events, 1):
        target = (replay_anchor + (ev["t"] - rec_t0)) & 0xFFFF
        cur = wait_for_target_timer(client, target, timeout=120.0)
        if cur is None:
            print(f"[replay] WARNING: timer didn't reach ${target:04x} within 120s; firing anyway", flush=True)
        detail = fire_event(client, ev)
        if detail is None:
            print(f"[replay] event {i}: unknown kind {ev['kind']!r}, skipping", flush=True)
            continue
        print(f"[replay] {i}/{len(events)} @t=${cur or target:04x} (target ${target:04x}) {ev['kind']:5s} {detail}", flush=True)
    print(f"[replay] done — {len(events)} events dispatched (time-anchored)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
