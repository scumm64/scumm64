#!/usr/bin/env python3
"""Planted chore sequences — the v2 `sequences` form of an actor_animations.json
entry, and the RA kind-2 / SQ table bytes the engine plays them from.

ONE module resolves an entry into its sequences so the baker
(gen_actor_patches.bake_animations), the cart packer
(build_crt.build_render_anim_table), the orphan scanner (synthetic_objs) and
the tests all agree on which object ids an entry owns and what each one shows.

Entry form (v2):

    {"room": 57, "actor": 5, "costume": 20, "x": 135, "y": 120, "mirror": false,
     "base_obj_id": 1654,
     "presence": "always",            # optional: opt OUT of the room gate
                                      #   (flags.bit1, on by default)
     "presence_obj": 1500,            # optional: a hook-owned object = rest frame 0
     "costume_gated": true,           # optional: flags.bit0 (the ego's throw costume);
                                      #   absent on an NPC row, build_crt infers it
                                      #   when the scripts dress the actor in another
                                      #   costume in the room (false = never gate)
     "unify_all": true,               # optional: flags.bit2 (one cell set, no erases)
     "listen": 1,                     # optional: another actor's chores drive the row
     "over_objects": [379],           # optional: the WHOLE row is baked over these
                                      #   room objects (combines with over_actors)
     "erase_without": [3],            # optional: over_actors neighbours the scripts
                                      #   always remove before this actor leaves: its
                                      #   frames' erase is the room without them, or
                                      #   the gone neighbour reappears in its cells
                                      #   (per sequence, "bare": true bakes just
                                      #   that chore over the room without them)
     "zclip": true,                   # optional: bake behind the room's z-planes; absent =
                                      #   inferred, yes when the scripts make the actor
                                      #   AlwaysClip (class 21) in the room (the baker's
                                      #   gen_actor_patches.entry_zclip)
     "zclip_skip": [[106, 60, 216, 144]],  # optional: z-plane rectangles (BM px,
                                      #   x1/y1 exclusive) this row is drawn over
                                      #   anyway (gen_actor_patches.entry_occ)
     "sequences": {
        "rest": {"anim": 6,  "steps": [0]},
        "4":    {"anim": 18, "steps": [0, 2, 4, 6, 8], "overlay": true},
        "6":    {"poses": ["26:0", "26+5:4"]},          # curated fids, hand composites
        "9":    {"anim": 38, "steps": [0, 4, 8], "mode": "once", "tick": 3},
     "5":    {"as_rest": true},                      # plays the rest run itself
     "16":   {"as": "14"},                           # plays chore 14's run
     "10":   {"anim": 38, "steps": [1, 3, 5], "unify": false},
     "11":   {"anim": 16, "steps": [0, 3, 6], "under": 4},   # a body under a head
     "13":   {"anim": 46, "steps": [0, 2], "under": "42:3"},  # ...a later step of it
     "7":    {"anim": 28, "steps": [4, 5, 6], "crop": "detached"},
     "12":   {"anim": 6, "steps": [0, 4], "offset": [0, -19]}   # drawn 19 px up
     }}

A moving rest instead (LeChuck's ship sailing off, room 83 LS_202):

        "rest": {"anim": 6, "steps": [0], "tick": 6,
                 "glide": {"frames": 8, "dx": -90, "dy": 0, "scale": [255, 165]}}

A sequence is either `anim` + `steps` (frame k = the figure SCUMM shows after
the rest anim then `anim` at step k — limb persistence, render_limb_state; `under`
names another anim whose step 0, or the step given as "anim:step", takes the rest
pose's place, so a row with no rest pose still puts a body under a head-only talk
anim, and a chore can start from where a play-once anim stopped: CO_078's anim 46
turns the head of anim 42's LAST step, the only one whose body cel has no head
painted in) or
`poses` (curated frame ids "a:step" / "a+b:step", the fixed-layer composite the
curation GUI picks).  A play-once anim whose LAST costume step draws nothing
(the ego vanishing into the cannon, an explosion's smoke gone) derives
`once_clear`: the end takes the frame off the screen and the actor stays
planted, as SCUMM shows that empty step.  The baker gives every frame of a sequence the union of
their cells (one blit per swap, no flicker); `"unify": false` keeps each
frame's own cells (erase-then-draw) where the union would cost too much — an
explosion whose frames barely overlap.  `mode` ("loop" / "once" / "once_rest") defaults to the
costume's own play-once flag; `tick` (main-loop passes per frame) defaults to
round(cycle_len / frames) so a decimated sequence lasts as long as the original.
Object ids: the entry owns ONE contiguous block from `base_obj_id`, rest first,
then the chores in listed order; `presence_obj` replaces rest frame 0.  An
`as_rest` sequence (a chore whose pose is the rest pose, e.g. a talk-stop anim
that only closes the mouth) owns no ids: its SQ row points at the rest run
(`alias` in the resolved dict; the baker skips it).  `"as": "<key>"` does the
same for any sequence listed before it: the chore plays that sequence's run (a
fight that posts five chores the planted figure shows as three poses).

Frames that cannot be baked are left out when the costume is given (every
caller that allocates or bakes ids passes it): a step that draws nothing, a
step showing the same picture as the one before it (one frame, held), and in
an overlay a step showing just the rest pose (an overlay is the difference
from it; an overlay that is nothing but the rest pose plays the rest run, as
`as_rest`).  Each resolved sequence lists them in `dropped` as (step, reason);
the timing derives from the frames kept.  A sequence left with no frame is an
error.

`offset` [dx, dy] (room pixels) draws every frame of a sequence that far from
the entry's x/y, a glide's path included: a pose the scripts reach by moving
the actor (room 29's cauldron: the entry sits where the scripts put the
actor, the rest pose 19 px lower at Elevation -19, the rise a glide from
there).  Not on an overlay; on the rest only without presence_obj and
overlays.

`noclip_anims` [anims]: on a z-clipped entry, the layers of a `poses`
composite that come from these anims are drawn over the clipped ones,
unclipped — one row showing two actors the scripts always animate together,
an AlwaysClip one and a NeverClip one drawn after it (Loom room 39: actor
10's embers inside the chimney, actor 11's plume above it; two rows would
share a cell row and fight over it).

`clip_objects` [ids]: the frames are also hidden behind those room objects'
own z-planes (decoded from their images, at their positions).  SCUMM masks an
actor by an object's z-plane while the object is drawn; room 29 draws the
empty socket (object 400) exactly while the cauldron rises and falls.

`under_objects` [ids]: the frames stay out of those room objects' rectangles,
as if the figure were under them.  For objects a script keeps redrawing where
the figure reaches (room 13's LS_200 cycles the waterspout's cloud, objects
327..329, every pass): the room image holds a black hole there for the object
to fill, so a planted cell baked over it is black, and the two animations
would fight over the same cells.  The figure's pixels inside the rectangles
are dropped (objects are cell-aligned, so no cell is shared) and the object
animation keeps them.

`erase_to_objects` [ids]: erasing any frame of the sequence leaves those room
objects showing instead of the bare room.  For an object a script draws in
the same slice that removes the actor (room 53's LS_203 draws the fallen
picture, 885, then takes actor 8 away, whichever frame is up): the erase
lands on the right picture at once instead of the room first and the object
a moment later.  Needs unify (its swaps never erase), so the objects cannot
show before the figure leaves.

`over_objects` [ids]: the sequence plays over those room objects (drawn by a
script before it starts), so its frames are baked onto the room with them:
around the figure, in the unify / delta-key fill and in the erase.  Room 53's
chore 7 (Guybrush leaping back through the wall) plays over the hole and the
fallen picture, object 885; baked over the bare room it drew the painting
back along his path.  Not on an overlay.

`delta`: true stores frame 0 as a KEY frame over every cell the run ever
touches and each later frame as only the cells that differ from the frame
before it: a figure whose first frame changes a lot and whose later frames
move a little (room 53's wall crash, 21 KB -> about 6 KB).  The engine swaps
by drawing over, erases the run through its key frame and repaints key +
deltas after a scroll (sprite_rom.s, SQ mode bit 3).  Not on an overlay, with
unify: false, or on a presence_obj entry's rest.  With the entry's unify_all,
only the KEY frame joins the shared cell set (the deltas stay inside it), so
switching to another sequence still draws over without an erase.

`glide` (`frames` N >= 2, `dx`/`dy` in room pixels, `scale` [from, to] in
SCUMM's 1..255 actor scale, 255 = full size): what a script does by moving and
scaling the actor every frame (actorOps Scale + putActor in a loop), which a
planted figure cannot do at run time.  The sequence becomes N frames, frame k
at offset (dx, dy) * k/(N-1) from the entry's x/y and scaled by the linear
interpolation of `scale`, about the feet; the chosen steps (or poses) cycle
through the N frames.  A glide plays once and keeps each frame's own cells by
default (a union over the whole path would cost every cell it crosses).
`path` replaces dx/dy for a figure that follows a bent track (room 48's
sagging rope): points [dx, dy] or [dx, dy, scale] from the entry's x/y, the
first usually [0, 0]; the N frames sit at equal distances along it, and a
point's scale (else `scale` interpolated by distance) is interpolated between
points — give each point the scale the room's box puts there.

Engine bytes (bank 8 ROMH):

    RA kind-2 row (16 B):  room u8 | costume u8 | actor u8 | kind=2 |
        sq_addr u16 (ROMH address of this row's first SQ row) | sq_count u8 |
        rest u8 (SQ index of the rest sequence, $FF none) | presence_obj u16 |
        listen u8 (actor whose chores drive the row, 0 = own) | flags u8 |
        init u8 (the init chore: an UNBAKED post of it restarts the rest
        sequence, ScummVM startAnimActor(_initFrame); $FF = none, always $FF
        without a rest) | 2 B spare
    SQ table at SQ_INDEX_OFF: 'SQ' | count u8 | rows (6 B each):
        chore u8 ($FE = rest) | obj u16 | frames u8 (bit7 single-blit swap) |
        tick u8 | mode u8 (bits 0-1: 0 loop / 1 once-and-hold / 2 once-then-rest / 3 once-then-clear,
        bit 2 overlay, bit 3 delta)
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import struct

SQ_MAGIC = b'SQ'
SQ_ROW_SIZE = 6
REST_CHORE = 0xFE                       # SQ chore byte of the rest sequence
NO_REST = 0xFF                          # RA rest byte: no rest sequence
MODE_LOOP, MODE_ONCE, MODE_ONCE_REST, MODE_ONCE_CLEAR = 0, 1, 2, 3
MODE_OVERLAY = 0x04
MODE_DELTA = 0x08
FRAMES_SINGLE_BLIT = 0x80
FLAG_COSTUME_GATED = 0x01
FLAG_ROOM_GATED = 0x02
FLAG_UNIFY_ALL = 0x04
RA_KIND_SEQ = 2
MODE_NAMES = {'loop': MODE_LOOP, 'once': MODE_ONCE, 'once_rest': MODE_ONCE_REST,
              'once_clear': MODE_ONCE_CLEAR}
MAX_CHORE = 0xFD                        # $FE/$FF are reserved


def is_v2(entry):
    return 'sequences' in entry


def _anim_of(seq, key, entry):
    """The costume anim a sequence plays: explicit `anim`, else chore*4 +
    the entry's `facing` (oldDir 0=W 1=E 2=S 3=N; ClassicCostumeLoader).
    The rest sequence is the init chore (default 1): showActor runs
    startAnimActor(_initFrame)."""
    if 'anim' in seq:
        return int(seq['anim'])
    facing = entry.get('facing')
    if facing is None:
        raise ValueError(f"sequence {key!r}: no `anim` and the entry has no "
                         f"`facing` to derive chore*4+facing from")
    chore = int(entry.get('init_chore', 1)) if key == 'rest' else int(key)
    return chore * 4 + int(facing)


def _ends_blank(costume, specs, anim):
    """True when the costume anim's LAST step, composited like this
    sequence's frames (same leading rest limbs), draws nothing."""
    from render_costume import anim_cycle_len, render_limb_state
    if not specs or specs[0][0] != 'limbs':
        return False
    lead = specs[0][1][:-1]
    last = max(1, anim_cycle_len(costume, anim)) - 1
    return render_limb_state(costume, lead + [(anim, last)]) is None


def parse_under(value):
    """A sequence's `under` as (anim, step): 4 is step 0 of anim 4, "42:3" is
    step 3 of anim 42.  ValueError when it is neither."""
    anim, sep, step = str(value).partition(':')
    try:
        out = int(anim), int(step) if sep else 0
    except ValueError:
        raise ValueError(f"bad `under` {value!r}: want an anim or \"anim:step\"") from None
    if out[0] < 0 or out[1] < 0:
        raise ValueError(f"bad `under` {value!r}: negative anim or step")
    return out


def resolve_sequences(entry, costume=None):
    """Resolve a v2 entry into its sequences, in object-id order.

    Returns a list of dicts:
        name     'rest' or the chore key as given
        chore    REST_CHORE or 0..253
        obj      first object id of the run (frame k = obj + k; a presence-
                 gated entry's rest frame 0 is `presence_obj` instead)
        frames   frame count
        tick     passes per frame (>= 1)
        mode     MODE_LOOP / MODE_ONCE / MODE_ONCE_REST
        overlay  bool — frames are head-only diffs drawn over rest frame 0
        specs    per frame: ('limbs', [(anim, step), ...]) or
                            ('fids', [anims], step)   — see frame_figure()
    `costume` (render_costume.Costume) is needed to DERIVE mode/tick for
    anim-based sequences; an entry that states both can resolve without it.
    """
    import anim_frames
    seqs_in = entry['sequences']
    if not isinstance(seqs_in, dict) or not seqs_in:
        raise ValueError("`sequences` must be a non-empty object")
    keys = list(seqs_in.keys())
    if 'rest' in keys:                           # rest owns the first ids
        keys.remove('rest')
        keys.insert(0, 'rest')
    rest_in = seqs_in.get('rest')
    rest_anim = _anim_of(rest_in, 'rest', entry) \
        if rest_in and not any(k in rest_in for k in ('poses', 'group', 'group_walk', 'blank')) \
        else None
    # A `poses` rest ("6+14:0": legs + head layers) leads a limb-persistence
    # frame with EVERY layer of its first pose.  Without it a head-only talk
    # anim was rendered alone on the bare room and diffed against the rest:
    # the body cells around the head repainted as background (a hole under
    # Guybrush's / Carla's / Otis's head while they talk).
    rest_lead = None
    if rest_in and 'poses' in rest_in and rest_in['poses']:
        fid0 = anim_frames.parse_fid(rest_in['poses'][0])
        if fid0 is not None:
            rest_lead = [(a, fid0[1]) for a in fid0[0]]
    out = []
    obj = int(entry['base_obj_id'])
    for key in keys:
        seq = seqs_in[key]
        if key == 'rest':
            chore = REST_CHORE
        else:
            chore = int(key)
            if not 0 <= chore <= MAX_CHORE:
                raise ValueError(f"sequence chore {key!r} out of range 0..{MAX_CHORE}")
        if seq.get('as_rest'):
            # A chore whose pose IS the rest pose (a talk-stop anim that only
            # closes the mouth): its SQ row plays the rest run itself, so no
            # duplicate frame is baked and no object id is allocated.
            rest = out[0] if out and out[0]['name'] == 'rest' else None
            if rest is None:
                raise ValueError(f"sequence {key!r}: `as_rest` needs a rest sequence")
            if entry.get('presence_obj'):
                raise ValueError(f"sequence {key!r}: `as_rest` on a presence_obj "
                                 f"entry is not supported (rest frame 0 is the "
                                 f"hook's object)")
            extra = set(seq) - {'as_rest'}
            if extra:
                raise ValueError(f"sequence {key!r}: `as_rest` takes no other keys "
                                 f"({sorted(extra)})")
            out.append(dict(rest, name=key, chore=chore, alias=True))
            continue
        if 'as' in seq:
            # A chore that shows another chore's pose: its SQ row plays that
            # sequence's run, with no frame baked and no object id allocated.
            target = str(seq['as'])
            extra = set(seq) - {'as'}
            if extra:
                raise ValueError(f"sequence {key!r}: `as` takes no other keys "
                                 f"({sorted(extra)})")
            hit = [s for s in out if s['name'] == target]
            if not hit:
                raise ValueError(f"sequence {key!r}: `as` names {target!r}, which "
                                 f"is not a sequence listed before it")
            if hit[0]['chore'] == REST_CHORE and entry.get('presence_obj'):
                raise ValueError(f"sequence {key!r}: `as` the rest on a presence_obj "
                                 f"entry is not supported (rest frame 0 is the "
                                 f"hook's object)")
            out.append(dict(hit[0], name=key, chore=chore, alias=True))
            continue
        if seq.get('blank') or 'group_walk' in seq or 'group' in seq:
            out.append(_special_seq(key, chore, seq, entry, costume, obj))
            obj += out[-1]['frames']
            continue
        if 'poses' in seq:
            fids = [anim_frames.parse_fid(p) for p in seq['poses']]
            if not fids or any(f is None for f in fids):
                raise ValueError(f"sequence {key!r}: bad `poses` {seq['poses']}")
            specs = [('fids', anims, step) for anims, step in fids]
            if seq.get('under') is not None:
                raise ValueError(f"sequence {key!r}: `under` goes with anim + "
                                 f"steps, not `poses` (a pose names its layers)")
            lead_anim = fids[0][0][0]
            lead_steps = [step for _a, step in fids]
        else:
            steps = [int(s) for s in seq.get('steps', [0])]
            if not steps:
                raise ValueError(f"sequence {key!r}: empty `steps`")
            anim = _anim_of(seq, key, entry)
            crop = seq.get('crop')
            if crop is not None:
                # `crop: "detached"`: only the part of each frame that has
                # separated from the body (a thrown projectile: the room-36
                # meat, CO_046 anim 28), drawn alone at the body's anchor.
                if crop != 'detached':
                    raise ValueError(f"sequence {key!r}: crop {crop!r} not in "
                                     f"['detached']")
                if seq.get('under') is not None:
                    raise ValueError(f"sequence {key!r}: `under` does not go with "
                                     f"`crop`")
                specs = [('detached', anim, s) for s in steps]
            else:
                # Limb persistence: a chore frame starts from the rest pose
                # and lets this anim replace only the limbs it activates.
                # `under` names the pose to start from instead (parse_under):
                # a row with no rest pose still gets a body under a head-only
                # talk anim.
                under = seq.get('under')
                if under is not None:
                    if key == 'rest':
                        raise ValueError("the rest sequence cannot have `under`")
                    if seq.get('overlay'):
                        raise ValueError(f"sequence {key!r}: `under` and `overlay` "
                                         f"exclude each other (an overlay is drawn "
                                         f"over the rest frame)")
                    under_anim, under_step = parse_under(under)
                    if costume is not None and under_step:
                        from render_costume import anim_cycle_len
                        cycle = anim_cycle_len(costume, under_anim)
                        if under_step >= cycle:
                            raise ValueError(f"sequence {key!r}: `under` {under!r}: "
                                             f"anim {under_anim} has {cycle} steps")
                    lead = [(under_anim, under_step)]
                else:
                    lead = [] if key == 'rest' else \
                        [(rest_anim, 0)] if rest_anim is not None else \
                        list(rest_lead or []) if seq.get('overlay') else []
                specs = [('limbs', lead + [(anim, s)]) for s in steps]
            lead_anim, lead_steps = anim, steps
        dropped = []
        if costume is not None:
            rest_fig = None
            if seq.get('overlay') and out and out[0]['name'] == 'rest' \
                    and out[0]['specs']:
                rest_fig = _fig_key(frame_figure(costume, out[0]['specs'][0], False))
            specs, lead_steps, dropped = _prune(key, costume, specs, lead_steps,
                                                rest_fig)
            if not specs:
                # every step is the rest pose (a talk stop that only closes
                # the mouth): play the rest run, as `as_rest` says by hand
                if entry.get('presence_obj'):
                    raise ValueError(f"sequence {key!r}: shows only the rest pose, "
                                     f"and `as_rest` is not supported on a "
                                     f"presence_obj entry")
                out.append(dict(out[0], name=key, chore=chore, alias=True,
                                dropped=dropped))
                continue
        glide = seq.get('glide')
        if glide is not None:
            specs, lead_steps = _glide_specs(key, glide, specs, lead_steps)
            if seq.get('overlay'):
                raise ValueError(f"sequence {key!r}: a glide cannot be an overlay "
                                 f"(it moves off the rest pose)")
        frames = len(specs)
        overlay = bool(seq.get('overlay', False))
        if overlay and key == 'rest':
            raise ValueError("the rest sequence cannot be an overlay")
        mode = seq.get('mode')
        if mode is None and glide is not None:
            mode = "once"
        if mode is not None:
            if mode not in MODE_NAMES:
                raise ValueError(f"sequence {key!r}: mode {mode!r} not in "
                                 f"{sorted(MODE_NAMES)}")
            mode = MODE_NAMES[mode]
        tick = seq.get('tick')
        if (mode is None or tick is None):
            if costume is None:
                raise ValueError(f"sequence {key!r}: mode/tick not given and no "
                                 f"costume to derive them from")
            from render_costume import anim_cycle_len, anim_play_once
            if mode is None:
                mode = MODE_ONCE if anim_play_once(costume, lead_anim) else MODE_LOOP
                if mode == MODE_ONCE and 'poses' not in seq \
                        and _ends_blank(costume, specs, lead_anim):
                    mode = MODE_ONCE_CLEAR
            if tick is None:
                n = max(1, anim_cycle_len(costume, lead_anim))
                tick = max(1, round(n / frames))
        tick = int(tick)
        offset = seq.get('offset')
        if offset is not None:
            if key == 'rest' and entry.get('presence_obj'):
                raise ValueError("the rest sequence cannot have `offset` on a "
                                 "presence_obj entry (rest frame 0 is the hook's "
                                 "object, drawn at the entry's x/y)")
            specs = _offset_specs(key, seq, offset, specs)
        scale = seq.get('scale', entry.get('scale'))
        if scale is not None:
            specs = _scale_specs(key, scale, specs)
        if frames > 1 and tick < 1:
            raise ValueError(f"sequence {key!r}: tick must be >= 1 for {frames} frames")
        out.append({'name': key, 'chore': chore, 'obj': obj, 'frames': frames,
                    'tick': tick & 0xFF, 'mode': mode, 'overlay': overlay,
                    'specs': specs, 'steps': lead_steps, 'anim': lead_anim,
                    'alias': False, 'dropped': dropped,
                    'unify': bool(seq.get('unify', glide is None)),
                    'delta': _delta(key, seq, entry, frames),
                    'clip_objects': _clip_objects(key, seq),
                    'under_objects': _clip_objects(key, seq, 'under_objects'),
                    'erase_to_objects': _erase_to_objects(key, seq),
                    'over_objects': _over_objects(key, seq),
                    # `bare`: these frames play after the over_actors
                    # neighbours have left, so they (and their erase) go on
                    # the room without them (Loom room 19: the vision's
                    # Bobbin lowers the distaff after the shepherds fled)
                    'bare': bool(seq.get('bare', False))})
        obj += frames
    if any(s['overlay'] for s in out):
        rest = out[0] if out[0]['name'] == 'rest' else None
        if rest is None or rest['frames'] != 1:
            raise ValueError("overlay sequences need a single-frame rest sequence "
                             "to draw over")
        if (seqs_in.get('rest') or {}).get('offset'):
            raise ValueError("overlay sequences cannot draw over a rest sequence "
                             "with an `offset` (they are baked at the entry's x/y)")
    return out


# group_walk `view`: a member counts as in view while its anchor is closer
# than this to the view's edge (half a CO_009 cannibal is ~19 px, plus arms).
VIEW_MARGIN = 28


def _special_seq(key, chore, seq, entry, costume, obj):
    """The two sequence kinds of a planted GROUP:

    `"blank": true, "frames": N` — N frames that draw nothing visible (one
    room-background cell each, `blank_cell` [col, row], default the room's
    top-left cell).  A group member plays it while the leader's frames show
    it walking: the member's own figure comes off the screen (a chore start
    erases what the row drew) and nothing of it is drawn until the run ends.
    Give it the leader's walk's frames/tick and `once_rest` so both rows go
    back to their rest poses in the same pass.

    `"group_walk": {"members": [{"actor", "anim", "from": [x, y], "to": [x, y],
    "costume"?}, ...], "step": 16, "speed": 8}` — the whole group walking, one
    figure per frame over the BARE room (no over_actors background): every
    member moves `speed` px per pass from `from` to `to` (each stops at its own
    `to`), a frame every `step` px of the longest walk, the walk anim stepping
    once per pass, drawn in SCUMM's actor order.  The last frame is everyone
    at `to`.  Default mode `once_rest`, tick = step/speed (the original pace).
    `max_frames`: stop after that many frames (a cut, or out of view).
    `view`: [x0, x1] room px — the camera's view while the group walks (a
    static camera): members wholly outside it (VIEW_MARGIN px from their
    anchor) are left out of the frame, and frames with nobody in view are
    not baked (a walk-in starts where the first member enters, an exit ends
    when the last one has left).
    `bare`: false bakes the frames over the entry's own background (its
    `over_actors` neighbours standing) instead of the bare room — for a walk
    of SOME of a group past the others, who stay on their rows.
    `cover`: [{"actor", "x", "y"}, ...] — rows of the lineup the group leaves;
    frame 0 also repaints every cell of their rest frames (bare room + the
    walkers), because those rows' erases restore a background that holds
    their neighbours and would leave fragments of them behind.

    `"group": {"members": [{"actor", "anim", "x", "y", "steps": [...],
    "costume"?}, ...]}` — several actors standing at fixed spots drawn as ONE
    row: frame k paints every member at its own (x, y) in its anim's step
    steps[k] (one step list per member, all the same length; a member without
    `steps` holds step 0), in SCUMM's actor order, over the entry's own
    background (its entry-level over_objects).  For a crowd that never moves
    but outnumbers the room's planted rows (game.c MAX_ANIMS): Loom room 19's
    crystal ball, four shepherds in one vision and five fires in the other.
    The members other than the entry's actor have no row of their own (make
    them `hidden` in actor_obj_map, or they take sprite slots).  Default
    mode `loop`, one cell set for every frame (`unify`)."""
    if seq.get('blank'):
        frames = int(seq.get('frames', 1))
        specs = [('blank', tuple(seq.get('blank_cell', (0, 0))))] * frames
        anim, steps, bare = None, list(range(frames)), False
    elif 'group' in seq:
        mem = seq['group'].get('members') or []
        if not mem:
            raise ValueError(f"sequence {key!r}: group: no members")
        lens = {len(m.get('steps', [0])) for m in mem if 'steps' in m} or {1}
        if len(lens) != 1:
            raise ValueError(f"sequence {key!r}: group: every member's `steps` "
                             f"must have the same length ({sorted(lens)})")
        frames = lens.pop()
        ex, ey = int(entry['x']), int(entry['y'])
        specs = []
        for k in range(frames):
            specs.append(('group', tuple(
                (int(m['actor']), int(m.get('costume', entry['costume'])),
                 int(m['anim']), int((m.get('steps') or [0] * frames)[k]),
                 int(m['x']) - ex, int(m['y']) - ey) for m in mem)))
        anim, steps, bare = None, list(range(frames)), False
        seq = dict(seq)
        seq.setdefault('mode', 'loop')
    else:
        gw = seq['group_walk']
        speed = int(gw.get('speed', 8))
        step = int(gw.get('step', 16))
        if step % speed:
            raise ValueError(f"sequence {key!r}: group_walk step must be a "
                             f"multiple of speed ({speed})")
        mem = gw['members']
        dist = max(max(abs(m['to'][0] - m['from'][0]), abs(m['to'][1] - m['from'][1]))
                   for m in mem)
        passes = -(-dist // speed)
        ex, ey = int(entry['x']), int(entry['y'])
        specs = []
        from render_costume import anim_cycle_len
        pp = list(range(step // speed, passes, step // speed)) + [passes]
        if gw.get('max_frames'):
            # the scene cuts (or the group leaves the view) before the walk
            # ends: bake only what is seen
            pp = pp[:int(gw['max_frames'])]
        view = gw.get('view')
        kept = []
        for p in pp:
            fig = []
            for m in mem:
                (fx, fy), (tx, ty) = m['from'], m['to']
                d = max(abs(tx - fx), abs(ty - fy))
                t = min(1.0, p * speed / d) if d else 1.0
                x, y = round(fx + (tx - fx) * t), round(fy + (ty - fy) * t)
                if view and (x + VIEW_MARGIN <= view[0] or x - VIEW_MARGIN >= view[1]):
                    continue        # wholly outside the camera's view
                cyc = max(1, anim_cycle_len(costume, int(m['anim']))) if costume else 1
                fig.append((int(m['actor']), int(m.get('costume', entry['costume'])),
                            int(m['anim']), p % cyc, x - ex, y - ey))
            if fig:
                specs.append(('group', tuple(fig)))
                kept.append(p)
        if not specs:
            raise ValueError(f"sequence {key!r}: group_walk: no member is ever "
                             f"inside view {view}")
        frames = len(specs)
        anim, steps, bare = None, kept, bool(gw.get('bare', True))
        seq = dict(seq)
        seq.setdefault('mode', 'once_rest')
        seq.setdefault('tick', step // speed)
    mode = seq.get('mode', 'once_rest')
    if mode not in MODE_NAMES:
        raise ValueError(f"sequence {key!r}: mode {mode!r} not in {sorted(MODE_NAMES)}")
    tick = int(seq.get('tick', 1))
    return {'name': key, 'chore': chore, 'obj': obj, 'frames': frames,
            'tick': tick & 0xFF, 'mode': MODE_NAMES[mode], 'overlay': False,
            'specs': specs, 'steps': steps, 'anim': anim, 'alias': False,
            'dropped': [],
            'unify': bool(seq.get('unify', True)) if 'group' in seq else False,
            'delta': False, 'bare': bare,
            'blank': bool(seq.get('blank')), 'clip_objects': None,
            'under_objects': None,
            'cover': list(seq['group_walk'].get('cover', [])) if 'group_walk' in seq else [],
            'erase_to_objects': None, 'over_objects': None}


def _fig_key(fig):
    return None if fig is None else (fig.w, fig.h, fig.ox, fig.oy,
                                     tuple(map(tuple, fig.grid)))


def _prune(key, costume, specs, steps, rest_key=None):
    """Drop the frames the baker cannot store (see the module notes): empty,
    the same picture as the frame kept before it, or (`rest_key`, overlays)
    the rest pose itself.  Returns (specs, steps, [(step, reason)])."""
    keep_s, keep_t, dropped, prev = [], [], [], ()
    for spec, step in zip(specs, steps):
        k = _fig_key(frame_figure(costume, spec, False))
        if k is None:
            dropped.append((step, 'draws nothing'))
        elif k == prev:
            dropped.append((step, f'same picture as step {keep_t[-1]}'))
        elif rest_key is not None and k == rest_key:
            dropped.append((step, 'the rest pose'))
        else:
            keep_s.append(spec)
            keep_t.append(step)
            prev = k
    if not keep_s and not all(why == 'the rest pose' for _s, why in dropped):
        raise ValueError(f"sequence {key!r}: none of its steps can be baked ("
                         + "; ".join(f"step {s}: {why}" for s, why in dropped) + ")")
    return keep_s, keep_t, dropped


def _glide_specs(key, glide, specs, steps):
    """Expand a `glide` into per-frame ('glide', inner spec, dx, dy, scale)."""
    if not isinstance(glide, dict):
        raise ValueError(f"sequence {key!r}: `glide` must be an object")
    extra = set(glide) - {'frames', 'dx', 'dy', 'scale', 'path'}
    if extra:
        raise ValueError(f"sequence {key!r}: unknown glide keys {sorted(extra)}")
    n = int(glide.get('frames', 0))
    if n < 2:
        raise ValueError(f"sequence {key!r}: a glide needs frames >= 2")
    sc = glide.get('scale', [255, 255])
    if not (isinstance(sc, list) and len(sc) == 2):
        raise ValueError(f"sequence {key!r}: glide scale must be [from, to]")
    s0, s1 = int(sc[0]), int(sc[1])
    if not (1 <= s0 <= 255 and 1 <= s1 <= 255):
        raise ValueError(f"sequence {key!r}: glide scale out of range 1..255")
    pts = _glide_path(key, glide, s0, s1)
    out, out_steps = [], []
    if 'path' not in glide:             # the straight line, exactly as baked
        dx, dy = pts[1][0], pts[1][1]   #   before paths existed
        for k in range(n):
            t = k / (n - 1)
            out.append(('glide', specs[k % len(specs)], round(dx * t),
                        round(dy * t), round(s0 + (s1 - s0) * t)))
            out_steps.append(steps[k % len(steps)])
        return out, out_steps
    # Frames sit at equal distances along the path (a walk moves at one speed);
    # scale follows the path's own points.
    seg = [((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5
           for a, b in zip(pts, pts[1:])]
    total = sum(seg)
    for k in range(n):
        d, i = total * k / (n - 1), 0
        while i < len(seg) - 1 and d > seg[i]:
            d -= seg[i]
            i += 1
        t = d / seg[i] if seg[i] else 0.0
        a, b = pts[i], pts[i + 1]
        out.append(('glide', specs[k % len(specs)],
                    round(a[0] + (b[0] - a[0]) * t), round(a[1] + (b[1] - a[1]) * t),
                    round(a[2] + (b[2] - a[2]) * t)))
        out_steps.append(steps[k % len(steps)])
    return out, out_steps


def _glide_path(key, glide, s0, s1):
    """A glide's path as [(dx, dy, scale)]: `path` (points [dx, dy] or
    [dx, dy, scale], the first usually [0, 0]) for a figure that follows a
    bent track (room 48's sagging rope), else the straight line to (dx, dy).
    A point without a scale takes `scale` interpolated by distance."""
    if 'path' not in glide:
        return [(0, 0, s0), (int(glide.get('dx', 0)), int(glide.get('dy', 0)), s1)]
    if 'dx' in glide or 'dy' in glide:
        raise ValueError(f"sequence {key!r}: a glide takes `path` or dx/dy, "
                         f"not both")
    path = glide['path']
    if not (isinstance(path, list) and len(path) >= 2 and
            all(isinstance(p, list) and len(p) in (2, 3) and
                all(isinstance(v, int) for v in p) for p in path)):
        raise ValueError(f"sequence {key!r}: glide path must be a list of >= 2 "
                         f"points [dx, dy] or [dx, dy, scale]")
    dist = [0.0]
    for a, b in zip(path, path[1:]):
        dist.append(dist[-1] + ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5)
    out = []
    for p, d in zip(path, dist):
        s = p[2] if len(p) == 3 else round(
            s0 + (s1 - s0) * (d / dist[-1] if dist[-1] else 0))
        if not 1 <= s <= 255:
            raise ValueError(f"sequence {key!r}: glide path scale out of range "
                             f"1..255")
        out.append((p[0], p[1], s))
    return out


def _clip_objects(key, seq, field='clip_objects'):
    """The `clip_objects` of a sequence: room objects whose own z-plane hides
    its frames, as SCUMM masks an actor by an object's z-plane while that
    object is drawn (room 29's socket, object 400, drawn while the cauldron
    rises and falls).  With `field` 'under_objects': the objects whose whole
    rectangle hides them (see the module doc)."""
    ids = seq.get(field) or []
    if not (isinstance(ids, list) and all(isinstance(i, int) and i > 0 for i in ids)):
        raise ValueError(f"sequence {key!r}: `{field}` must be a list of "
                         f"object ids")
    return list(ids)


def _delta(key, seq, entry, frames):
    """`delta`: frame 0 is a KEY record over every cell the run touches; each
    later frame holds only the cells that differ from the frame before it.
    The player swaps by drawing over (single blit), erases the run through
    its key frame and repaints key + deltas (MODE_DELTA, sprite_rom.s)."""
    if not seq.get('delta'):
        return False
    if seq.get('overlay'):
        raise ValueError(f"sequence {key!r}: an overlay cannot be `delta` (it is "
                         f"already a difference from the rest frame)")
    if seq.get('unify') is False:
        raise ValueError(f"sequence {key!r}: `delta` swaps by drawing over (single "
                         f"blit); unify: false contradicts it")
    if key == 'rest' and entry.get('presence_obj'):
        raise ValueError("the rest sequence cannot be `delta` on a presence_obj "
                         "entry (rest frame 0 is the hook's object)")
    return frames > 1


def _over_objects(key, seq):
    """The `over_objects` of a sequence: room objects a script has drawn by
    the time it plays, baked under its frames instead of the bare room (room
    53's chore 7, Guybrush leaping back through the broken wall: object 885)."""
    ids = seq.get('over_objects') or []
    if not (isinstance(ids, list) and all(isinstance(i, int) and i > 0 for i in ids)):
        raise ValueError(f"sequence {key!r}: `over_objects` must be a list of "
                         f"object ids")
    if ids and seq.get('overlay'):
        raise ValueError(f"sequence {key!r}: an overlay is baked over the rest "
                         f"frame, not over `over_objects`")
    return list(ids)


def _erase_to_objects(key, seq):
    """The `erase_to_objects` of a sequence: room objects a script draws in
    the slice that takes the figure away, so erasing whichever frame is up
    then must leave them showing (room 53 LS_203: drawObject(885), the
    fallen picture, then putActorInRoom(8,0) while frame 11 of 12 is up)."""
    ids = seq.get('erase_to_objects') or []
    if not (isinstance(ids, list) and all(isinstance(i, int) and i > 0 for i in ids)):
        raise ValueError(f"sequence {key!r}: `erase_to_objects` must be a list of "
                         f"object ids")
    if ids and seq.get('overlay'):
        raise ValueError(f"sequence {key!r}: an overlay erases to the rest frame, "
                         f"not to `erase_to_objects`")
    if ids and seq.get('unify') is False and not seq.get('delta'):
        raise ValueError(f"sequence {key!r}: `erase_to_objects` needs unify (with "
                         f"unify off every frame swap erases, and would show the "
                         f"objects before the figure leaves)")
    return list(ids)


def _offset_specs(key, seq, offset, specs):
    """Every frame of a sequence drawn `offset` = [dx, dy] room pixels from the
    entry's x/y (on top of a glide's own path): a pose a script reaches by
    moving the actor, such as a cauldron held raised by Elevation."""
    if seq.get('overlay'):
        raise ValueError(f"sequence {key!r}: an overlay cannot have `offset` "
                         f"(it is drawn over the rest frame)")
    if not (isinstance(offset, list) and len(offset) == 2):
        raise ValueError(f"sequence {key!r}: `offset` must be [dx, dy]")
    ox, oy = int(offset[0]), int(offset[1])
    out = []
    for sp in specs:
        if sp[0] == 'glide':
            out.append(('glide', sp[1], sp[2] + ox, sp[3] + oy, sp[4]))
        else:
            out.append(('glide', sp, ox, oy, 255))
    return out


def _scale_specs(key, scale, specs):
    """Every frame of a sequence drawn at SCUMM actor scale `scale` (1..255,
    about the feet): `"scale"` on the entry (every sequence) or on one
    sequence.  The size the room's box gives an actor standing there -- a
    figure the build does not otherwise shrink (MI1 room 78's altar, box scale
    100, where the ego sprite renders at the room's tier).  Stacks with a
    glide's own scale."""
    sc = int(scale)
    if not 1 <= sc <= 255:
        raise ValueError(f"sequence {key!r}: scale {sc} out of range 1..255")
    if sc == 255:
        return specs
    out = []
    for sp in specs:
        if sp[0] == 'glide':
            out.append(('glide', sp[1], sp[2], sp[3], max(1, sp[4] * sc // 255)))
        elif sp[0] == 'blank':
            out.append(sp)
        else:
            out.append(('glide', sp, 0, 0, sc))
    return out


def scale_figure(fig, scale):
    """`fig` at SCUMM actor scale `scale` (255 = as drawn), nearest-neighbour
    about the origin (the feet), as ScummVM scales a costume about the actor's
    position.  None when nothing is left."""
    import math
    from render_costume import Figure
    if scale >= 255:
        return fig
    f = scale / 255.0
    x0, x1 = math.floor(-fig.ox * f), math.ceil((fig.w - fig.ox) * f)
    y0, y1 = math.floor(-fig.oy * f), math.ceil((fig.h - fig.oy) * f)
    w, h = max(1, x1 - x0), max(1, y1 - y0)
    grid = [[-1] * w for _ in range(h)]
    for v in range(h):
        sy = math.floor((y0 + v + 0.5) / f) + fig.oy
        if not 0 <= sy < fig.h:
            continue
        row = fig.grid[sy]
        for u in range(w):
            sx = math.floor((x0 + u + 0.5) / f) + fig.ox
            if 0 <= sx < fig.w:
                grid[v][u] = row[sx]
    if all(c < 0 for r in grid for c in r):
        return None
    return Figure(w, h, -x0, -y0, grid)


def frame_objs(entry, seqs):
    """Every object id the entry owns, and which one each sequence frame uses
    ((seq_index, k) -> obj).  A presence-gated entry's rest frame 0 is the
    presence object (the engine's putActorInRoom hook draws it); that run's
    obj+0 is then never rendered."""
    pres = int(entry.get('presence_obj', 0) or 0)
    m = {}
    for i, s in enumerate(seqs):
        for k in range(s['frames']):
            o = s['obj'] + k
            if pres and k == 0 and s['chore'] == REST_CHORE:
                o = pres
            m[(i, k)] = o
    return m


def rest_index(seqs):
    for i, s in enumerate(seqs):
        if s['chore'] == REST_CHORE:
            return i
    return NO_REST


def group_figure(members):
    """One Figure holding every member of a group_walk frame, placed by its
    (dx, dy) from the entry anchor, painted in SCUMM's actor draw order, each
    cel flipped by ScummVM's own rule (anim_frames.flip_for)."""
    from render_costume import Figure, load_costume
    import gen_actor_patches as gap
    from anim_frames import flip_for, SCUMM_FLIP
    figs = {}
    for actor, co, anim, step, dx, dy in members:
        c = load_costume(gap.find_costume(f"CO_{co:03d}"))
        f = gap.composite_layers(c, [anim], 0, 1, flip_for(c, anim, SCUMM_FLIP),
                                 explicit_step=step)
        if f is not None:
            figs[actor] = (f, dx, dy)
    if not figs:
        return None
    x0 = min(dx - f.ox for f, dx, dy in figs.values())
    y0 = min(dy - f.oy for f, dx, dy in figs.values())
    x1 = max(dx - f.ox + f.w for f, dx, dy in figs.values())
    y1 = max(dy - f.oy + f.h for f, dx, dy in figs.values())
    grid = [[-1] * (x1 - x0) for _ in range(y1 - y0)]
    for actor in gap.scumm_draw_order([(a, dy) for a, (f, dx, dy) in figs.items()]):
        f, dx, dy = figs[actor]
        gap._paint(grid, f, dx - x0, dy - y0)
    return Figure(x1 - x0, y1 - y0, -x0, -y0, grid)


def frame_figure(costume, spec, mirror):
    """Render one frame spec (resolve_sequences `specs[k]`) to a Figure, X-
    flipped once by `mirror`."""
    from render_costume import render_limb_state
    import gen_actor_patches as gap
    kind = spec[0]
    if kind == 'blank':
        return None
    if kind == 'group':
        return group_figure(spec[1])
    if kind == 'glide':
        from render_costume import Figure
        _k, inner, dx, dy, scale = spec
        fig = frame_figure(costume, inner, mirror)
        fig = scale_figure(fig, scale) if fig is not None else None
        if fig is None:
            return None
        return Figure(fig.w, fig.h, fig.ox - dx, fig.oy - dy, fig.grid)
    if kind == 'limbs':
        return render_limb_state(costume, spec[1], mirror=mirror)
    if kind == 'detached':
        return gap.render_meat_crop(costume, spec[1], spec[2], mirror)
    _k, anims, step = spec
    return gap.composite_layers(costume, anims, 0, 1, mirror, explicit_step=step)


def sequences_from_chore_map(entry, static_obj):
    """A kind-1 (`chore_map`) entry as the same sequence list, so the engine
    plays it through the kind-2 player: the idle (or the actor_config static
    pose) is the rest sequence, every mapped chore a one-frame hold.  No
    render specs — the frames are already baked."""
    cm = entry['chore_map']
    base = int(cm['base_obj_id'])
    out = []
    idle = entry.get('idle')
    if idle is not None:
        out.append({'name': 'rest', 'chore': REST_CHORE,
                    'obj': int(idle['base_obj_id']), 'frames': int(idle['frames']),
                    'tick': int(idle.get('tick', 8)), 'mode': MODE_LOOP,
                    'overlay': False, 'specs': None})
    elif static_obj:
        out.append({'name': 'rest', 'chore': REST_CHORE, 'obj': int(static_obj),
                    'frames': 1, 'tick': 0, 'mode': MODE_LOOP, 'overlay': False,
                    'specs': None})
    for entry_ch in cm['chores']:
        ch = int(entry_ch['chore'] if isinstance(entry_ch, dict) else entry_ch)
        if not 0 <= ch < 32:
            raise ValueError(f"actor_animations.json chore_map: chore {ch} out of "
                             f"range 0..31")
        out.append({'name': str(ch), 'chore': ch, 'obj': base + ch, 'frames': 1,
                    'tick': 0, 'mode': MODE_ONCE, 'overlay': False, 'specs': None})
    return out


def room_gated(entry):
    """Is the figure drawn only while the scripts have its actor in the room
    (the actor_room table, ScummVM Actor::_room)?  Yes by DEFAULT: a planted
    figure is a character, and SCUMM draws an actor only in the room it was put
    in — the voodoo lady's putActorInRoom(3, 0) after her vision, the room-35
    pirates leaving once Bit[453] is set.  `"presence": "always"` opts out; a
    `presence_obj` entry is gated by the presence hook instead."""
    if entry.get('presence_obj'):
        return False
    return entry.get('presence') != 'always'


FLAG_SPOT = 0x08                        # RA flags bit3: a spot-group member
SPOT_TOL = (2, 3)                       # sprite_rom.s SPOT_TOLX / SPOT_TOLY (game px)


def spot_anchor(entry):
    """A `"spot": true` entry's place in the ENGINE's coordinates (game px):
    its x/y scaled by the room's conversion factor exactly as the converter
    scales putActor/walkActorTo (scumm2mi64 util.scale_x: int(x * w_game /
    w_scumm)), so an actor the scripts put at the entry's x/y matches it."""
    import gen_actor_patches as gap
    import gen_object_patches as gop
    import json as _json
    room = int(entry['room'])
    rdir, _base = gap.find_room_base(room)
    ro = gop.find_room_dir(room)
    rj = _json.loads((rdir / 'room.json').read_text())
    with open(ro / 'BM.ppm', 'rb') as f:
        hdr = f.read(64).split()
    w_scumm, h_scumm = int(hdr[1]), int(hdr[2])
    gx = int(int(entry['x']) * int(rj['width']) / w_scumm)
    gy = int(int(entry['y']) * int(rj.get('height', h_scumm)) / h_scumm) \
        if int(rj.get('height', h_scumm)) != h_scumm else int(entry['y'])
    return gx, gy


def entry_flags(entry):
    f = 0
    if entry.get('spot'):
        f |= FLAG_SPOT
    if entry.get('costume_gated'):
        f |= FLAG_COSTUME_GATED
    if room_gated(entry):
        f |= FLAG_ROOM_GATED
    if entry.get('unify_all'):
        f |= FLAG_UNIFY_ALL
    return f


def sq_row_bytes(seq, single_blit=False):
    frames = seq['frames'] & 0x7F
    if seq['frames'] > 0x7F:
        raise ValueError(f"sequence {seq['name']!r}: {seq['frames']} frames > 127")
    if single_blit:
        frames |= FRAMES_SINGLE_BLIT
    mode = (seq['mode'] & 3) | (MODE_OVERLAY if seq['overlay'] else 0) \
        | (MODE_DELTA if seq.get('delta') else 0)
    return struct.pack('<BHBBB', seq['chore'], seq['obj'] & 0xFFFF, frames,
                       seq['tick'] & 0xFF, mode)


NO_INIT = 0xFF                          # RA init byte: no init chore


def init_chore(entry, seqs):
    """The RA row's init-chore byte: the entry's `init_chore` (SCUMM's
    _initFrame, default 1 — the chore whose anim the rest sequence shows, see
    _anim_of), or NO_INIT when there is no rest sequence to restart."""
    if rest_index(seqs) == NO_REST:
        return NO_INIT
    c = int(entry.get('init_chore', 1))
    if not 0 <= c <= MAX_CHORE:
        raise ValueError(f"init_chore {c} out of range 0..{MAX_CHORE}")
    return c


def ra_kind2_payload(sq_addr, sq_count, rest, presence_obj, listen, flags,
                     init=NO_INIT, spot=None):
    """The 12-B payload of a kind-2 RA row.  `spot` (game px x, y) fills the
    last three bytes of a FLAG_SPOT row: x lo, x hi, y."""
    p = struct.pack('<HBBHBBB', sq_addr & 0xFFFF, sq_count & 0xFF, rest & 0xFF,
                    presence_obj & 0xFFFF, listen & 0xFF, flags & 0xFF,
                    init & 0xFF)
    if spot is not None:
        p += struct.pack('<HB', int(spot[0]) & 0x1FF, int(spot[1]) & 0xFF)
    return p + b'\x00' * (12 - len(p))


def parse_sq_table(data):
    """SQ bytes -> list of row dicts (the serialiser's inverse, for tests)."""
    if data[:2] != SQ_MAGIC:
        raise ValueError("not an SQ table")
    n = data[2]
    rows = []
    for i in range(n):
        chore, obj, frames, tick, mode = struct.unpack_from(
            '<BHBBB', data, 3 + i * SQ_ROW_SIZE)
        rows.append({'chore': chore, 'obj': obj, 'frames': frames & 0x7F,
                     'single_blit': bool(frames & FRAMES_SINGLE_BLIT),
                     'tick': tick, 'mode': mode & 3,
                     'overlay': bool(mode & MODE_OVERLAY),
                     'delta': bool(mode & MODE_DELTA)})
    return rows


def parse_ra_kind2(payload):
    sq_addr, sq_count, rest, pres, listen, flags, init = struct.unpack_from(
        '<HBBHBBB', payload, 0)
    out = {'sq_addr': sq_addr, 'sq_count': sq_count, 'rest': rest,
           'presence_obj': pres, 'listen': listen, 'flags': flags,
           'init': init}
    if flags & FLAG_SPOT:
        x, y = struct.unpack_from('<HB', payload, 9)
        out['spot'] = (x, y)
    return out


def delta_tail_objs(seqs):
    """The object ids of every delta run's frames after its key: they hold
    only the cells that changed, so `unify_all`'s one shared cell set covers
    the key frames and the full frames, not these."""
    out = set()
    for sq in seqs:
        if sq.get('delta') and not sq.get('alias'):
            out |= {sq['obj'] + k for k in range(1, sq['frames'])}
    return out
