#!/usr/bin/env python3
"""Planted chore sequences: the
RA kind-2 / SQ serialiser round-trip, mode/tick derivation from the costume
files, overlay rules, the kind-1 -> kind-2 conversion and the limb-persistent
renderer.  Needs the game's unpacked costumes (CO_020, CO_040, CO_046,
CO_019 for MI1).

    SCUMM64_GAME=mi1-ega python3 tools/tests/test_planted_sequences.py
"""

import struct
import sys
from pathlib import Path

_TOOLS = Path(__file__).resolve().parent.parent
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import planted_sequences as ps                                 # noqa: E402
import gen_actor_patches as gap                                # noqa: E402
from render_costume import (render_anim, render_limb_state,    # noqa: E402
                            anim_cycle_len, anim_play_once, decode_anim)

FAILS = []


def check(cond, what):
    print(('  ok   ' if cond else '  FAIL ') + what)
    if not cond:
        FAILS.append(what)


def costume(n):
    p = gap.find_costume(f"CO_{n:03d}")
    return gap.load_costume(p) if p else None


def test_serialiser():
    print("serialiser round-trip")
    seqs = [
        {'name': 'rest', 'chore': ps.REST_CHORE, 'obj': 1654, 'frames': 1,
         'tick': 1, 'mode': ps.MODE_LOOP, 'overlay': False},
        {'name': '4', 'chore': 4, 'obj': 1655, 'frames': 5, 'tick': 2,
         'mode': ps.MODE_LOOP, 'overlay': True},
        {'name': '6', 'chore': 6, 'obj': 1660, 'frames': 3, 'tick': 4,
         'mode': ps.MODE_ONCE, 'overlay': False},
    ]
    sq = bytes(ps.SQ_MAGIC) + bytes([3]) + b''.join(
        ps.sq_row_bytes(s, single_blit=(s['name'] == '4')) for s in seqs)
    rows = ps.parse_sq_table(sq)
    check(len(sq) == 3 + 3 * ps.SQ_ROW_SIZE, "SQ table size")
    check([r['chore'] for r in rows] == [0xFE, 4, 6], "chores")
    check([r['obj'] for r in rows] == [1654, 1655, 1660], "objs")
    check([r['frames'] for r in rows] == [1, 5, 3], "frames")
    check([r['single_blit'] for r in rows] == [False, True, False], "single-blit bit")
    check([r['tick'] for r in rows] == [1, 2, 4], "ticks")
    check([r['mode'] for r in rows] == [0, 0, 1], "modes")
    check([r['overlay'] for r in rows] == [False, True, False], "overlay bit")
    pay = ps.ra_kind2_payload(0xA603, 3, 0, 1500, 1, ps.FLAG_ROOM_GATED, 1)
    check(len(pay) == 12, "kind-2 payload is 12 B")
    k2 = ps.parse_ra_kind2(pay)
    check(k2 == {'sq_addr': 0xA603, 'sq_count': 3, 'rest': 0,
                 'presence_obj': 1500, 'listen': 1, 'flags': 2, 'init': 1},
          f"kind-2 fields {k2}")
    check(pay[8] == 1, "init chore at payload byte 8 (RA byte 12, staged $034B)")
    try:
        ps.sq_row_bytes(dict(seqs[0], frames=200))
        check(False, "frames > 127 rejected")
    except ValueError:
        check(True, "frames > 127 rejected")


def test_resolve_and_derivation():
    print("resolve + mode/tick derivation")
    c20 = costume(20)
    if c20 is None:
        print("  skip (CO_020 not unpacked)")
        return
    # Measured facts (handoff §2): CO_020 anim 18 loops 10 steps, anim 22 is
    # one step, anim 26 is play-once over 10 steps.
    check(anim_cycle_len(c20, 18) == 10, "CO_020 anim 18 cycle 10")
    check(anim_cycle_len(c20, 22) == 1, "CO_020 anim 22 cycle 1")
    check(not anim_play_once(c20, 18), "CO_020 anim 18 loops")
    check(anim_play_once(c20, 26), "CO_020 anim 26 is play-once")
    entry = {'room': 57, 'actor': 5, 'costume': 20, 'base_obj_id': 1654,
             'sequences': {
                 '6': {'anim': 26, 'steps': [0, 2, 4, 6, 8]},
                 'rest': {'anim': 6, 'steps': [0]},
                 '4': {'anim': 18, 'steps': [0, 2, 4, 6, 8], 'overlay': True},
                 '5': {'anim': 22, 'steps': [0], 'overlay': True,
                       'mode': 'once_rest', 'tick': 9}}}
    seqs = ps.resolve_sequences(entry, c20)
    check([s['name'] for s in seqs] == ['rest', '6', '4', '5'],
          "rest first, then listed order")
    check([s['obj'] for s in seqs] == [1654, 1655, 1660, 1654], "contiguous ids")
    # anim 22 step 0 IS the rest pose: the overlay can only play the rest run
    check(seqs[3]['alias'] and seqs[3]['dropped'] == [(0, 'the rest pose')],
          "an overlay of nothing but the rest pose plays the rest run")
    by = {s['name']: s for s in seqs}
    check(by['rest']['mode'] == ps.MODE_LOOP and by['rest']['tick'] == 1, "rest loop tick 1")
    check(by['4']['mode'] == ps.MODE_LOOP and by['4']['tick'] == 2,
          f"talk start derived loop, tick round(10/4)=2 (got {by['4']['tick']})")
    # anim 18 step 2 shows the same picture as step 0: left out, one frame held
    check(by['4']['steps'] == [0, 4, 6, 8]
          and by['4']['dropped'] == [(2, 'same picture as step 0')],
          "a repeated picture is left out")
    check(by['6']['mode'] == ps.MODE_ONCE and by['6']['tick'] == 2,
          "gesture derived once-and-hold")
    stated = ps.resolve_sequences(dict(entry, sequences={
        'rest': {'anim': 6, 'steps': [0]},
        '9': {'anim': 38, 'steps': [0, 2], 'mode': 'once_rest', 'tick': 9}}), c20)
    check(stated[1]['mode'] == ps.MODE_ONCE_REST and stated[1]['tick'] == 9,
          "explicit mode/tick kept")
    check(by['4']['specs'][1] == ('limbs', [(6, 0), (18, 4)]),
          "chore frame = rest limbs then anim at step")
    check(by['rest']['specs'][0] == ('limbs', [(6, 0)]), "rest frame spec")
    objs = ps.frame_objs(entry, seqs)
    check(objs[(0, 0)] == 1654 and objs[(2, 3)] == 1663, "frame -> obj map")
    pres = dict(entry, presence_obj=1500)
    check(ps.frame_objs(pres, seqs)[(0, 0)] == 1500, "presence obj is rest frame 0")
    check(ps.rest_index(seqs) == 0, "rest index")
    # overlay needs a one-frame rest
    bad = {'room': 57, 'actor': 5, 'costume': 20, 'base_obj_id': 1654,
           # two different pictures (a repeated step is now one frame)
           'sequences': {'rest': {'poses': ['6:0', '26:0']},
                         '4': {'anim': 18, 'steps': [0], 'overlay': True}}}
    try:
        ps.resolve_sequences(bad, c20)
        check(False, "overlay over a looping rest rejected")
    except ValueError:
        check(True, "overlay over a looping rest rejected")
    # as_rest: a chore that shows the rest pose plays the rest run itself
    ar = ps.resolve_sequences(
        {'room': 57, 'actor': 5, 'costume': 20, 'base_obj_id': 1654,
         'sequences': {'rest': {'anim': 6, 'steps': [0]},
                       '5': {'as_rest': True},
                       '4': {'anim': 18, 'steps': [0, 1], 'overlay': True}}}, c20)
    arb = {s['name']: s for s in ar}
    check(arb['5']['alias'] and arb['5']['obj'] == 1654 and arb['5']['frames'] == 1
          and arb['5']['chore'] == 5 and not arb['5']['overlay'],
          "as_rest row points at the rest run")
    check(arb['4']['obj'] == 1655, "as_rest allocates no object ids")
    check(ps.sq_row_bytes(arb['5'])[1:] == ps.sq_row_bytes(arb['rest'])[1:],
          "as_rest SQ row = rest row but for the chore byte")
    for bad_ar, why in (({'5': {'as_rest': True}}, "without a rest sequence"),
                        ({'rest': {'anim': 6, 'steps': [0]},
                          '5': {'as_rest': True, 'tick': 3}}, "with other keys")):
        try:
            ps.resolve_sequences({'room': 57, 'actor': 5, 'costume': 20,
                                  'base_obj_id': 1654, 'sequences': bad_ar}, c20)
            check(False, f"as_rest {why} rejected")
        except ValueError:
            check(True, f"as_rest {why} rejected")
    # as: a chore that shows another chore's pose plays that chore's run
    al = ps.resolve_sequences(
        {'room': 57, 'actor': 5, 'costume': 20, 'base_obj_id': 1654,
         'sequences': {'rest': {'anim': 6, 'steps': [0]},
                       '4': {'anim': 18, 'steps': [0, 1], 'overlay': True},
                       '9': {'as': '4'},
                       '7': {'anim': 18, 'steps': [2], 'overlay': True}}}, c20)
    alb = {s['name']: s for s in al}
    check(alb['9']['alias'] and alb['9']['chore'] == 9
          and alb['9']['obj'] == alb['4']['obj'] and alb['9']['overlay'],
          "`as` row points at the named chore's run")
    check(alb['7']['obj'] == alb['4']['obj'] + alb['4']['frames'],
          "`as` allocates no object ids")
    check(ps.sq_row_bytes(alb['9'])[1:] == ps.sq_row_bytes(alb['4'])[1:],
          "`as` SQ row = the named row but for the chore byte")
    for bad_as, why in (({'rest': {'anim': 6, 'steps': [0]}, '9': {'as': '4'}},
                         "naming no sequence"),
                        ({'rest': {'anim': 6, 'steps': [0]}, '9': {'as': '4'},
                          '4': {'anim': 18, 'steps': [0]}}, "naming a later one"),
                        ({'rest': {'anim': 6, 'steps': [0]},
                          '9': {'as': 'rest', 'tick': 3}}, "with other keys")):
        try:
            ps.resolve_sequences({'room': 57, 'actor': 5, 'costume': 20,
                                  'base_obj_id': 1654, 'sequences': bad_as}, c20)
            check(False, f"`as` {why} rejected")
        except ValueError:
            check(True, f"`as` {why} rejected")
    # chore*4 + facing when anim is omitted
    derived = ps.resolve_sequences(
        {'room': 57, 'actor': 5, 'costume': 20, 'base_obj_id': 1654, 'facing': 2,
         'sequences': {'rest': {}, '4': {'steps': [0]}}}, c20)
    check(derived[0]['anim'] == 6 and derived[1]['anim'] == 18,
          "anim defaults to chore*4+facing (init chore 1 -> 6, talk 4 -> 18)")
    # poses (fid) form
    fid = ps.resolve_sequences(
        {'room': 57, 'actor': 5, 'costume': 20, 'base_obj_id': 1654,
         'sequences': {'rest': {'poses': ['6:0']}}}, c20)
    check(fid[0]['specs'] == [('fids', [6], 0)], "poses form")
    # no costume + nothing stated -> error; stated -> fine
    try:
        ps.resolve_sequences(entry, None)
        check(False, "derivation without a costume rejected")
    except ValueError:
        check(True, "derivation without a costume rejected")
    stated = {'room': 57, 'actor': 5, 'costume': 20, 'base_obj_id': 1654,
              'sequences': {'rest': {'anim': 6, 'steps': [0], 'mode': 'loop',
                                     'tick': 1}}}
    check(ps.resolve_sequences(stated, None)[0]['tick'] == 1,
          "fully stated entry resolves without the costume")
    # once_clear: a play-once anim whose last step draws nothing (CO_040's
    # jump into the cannon and its explosion); the troll's play-once anim 26
    # ends on a visible pose and stays once-and-hold.
    c40 = costume(40)
    if c40 is not None:
        cl = ps.resolve_sequences(
            {'room': 51, 'actor': 1, 'costume': 40, 'base_obj_id': 1760,
             'sequences': {'8': {'anim': 34, 'steps': [0, 17]},
                           '9': {'anim': 38, 'steps': [1, 7]},
                           '6': {'anim': 26, 'steps': [0, 4]}}}, c40)
        clm = {x['name']: x['mode'] for x in cl}
        check(clm['8'] == ps.MODE_ONCE_CLEAR and clm['9'] == ps.MODE_ONCE_CLEAR,
              f"CO_040 anims 34/38 derive once_clear ({clm})")
        check(clm['6'] == ps.MODE_ONCE, "CO_040 anim 26 stays once-and-hold")
        check(ps.sq_row_bytes(cl[0])[5] & 3 == 3, "once_clear is SQ mode 3")
    for n in (40, 46, 19):
        c = costume(n)
        if c is None:
            print(f"  skip CO_{n:03d}")
            continue
        for anim in range(c.num_anim):
            limbs = [l for l in decode_anim(c, anim) if l.active and l.curpos != 0xFFFF]
            if limbs:
                po = anim_play_once(c, anim)
                check(po == all(l.curpos & 0x8000 for l in limbs),
                      f"CO_{n:03d} anim {anim} play-once={po} matches limb flags")
                break


def test_under():
    print("body under a chore with no rest pose (`under`)")
    c13 = costume(13)
    if c13 is None:
        print("  skip (no CO_013)")
        return
    base = {'room': 83, 'actor': 4, 'costume': 13, 'base_obj_id': 1}
    head = ps.resolve_sequences(dict(base, sequences={
        '4': {'anim': 16, 'steps': [0, 3]}}), c13)
    body = ps.resolve_sequences(dict(base, sequences={
        '4': {'anim': 16, 'steps': [0, 3], 'under': 4}}), c13)
    check(head[0]['specs'][0] == ('limbs', [(16, 0)]),
          "no rest, no under: the anim's own limbs (a floating head)")
    check(body[0]['specs'] == [('limbs', [(4, 0), (16, 0)]),
                               ('limbs', [(4, 0), (16, 3)])],
          "under: that anim's step 0, then the chore's limbs")
    fh = ps.frame_figure(c13, head[0]['specs'][0], False)
    fb = ps.frame_figure(c13, body[0]['specs'][0], False)
    check(fb is not None and fh is not None and fb.h > 2 * fh.h,
          f"Otis talking with a body is a whole figure ({fb and fb.h} vs {fh and fh.h} rows)")
    for bad, why in (({'rest': {'anim': 4, 'steps': [0], 'under': 8}}, "on the rest"),
                     ({'rest': {'anim': 4, 'steps': [0]},
                       '4': {'anim': 16, 'steps': [0], 'under': 4, 'overlay': True}},
                      "with overlay"),
                     ({'4': {'poses': ['4+16:0'], 'under': 4}}, "with poses"),
                     ({'4': {'anim': 16, 'steps': [0], 'under': 'x:1'}}, "malformed"),
                     ({'4': {'anim': 16, 'steps': [0], 'under': '4:-1'}}, "negative step"),
                     ({'4': {'anim': 16, 'steps': [0], 'under': '4:999'}}, "past the anim")):
        try:
            ps.resolve_sequences(dict(base, sequences=bad), c13)
            check(False, f"under {why} rejected")
        except ValueError:
            check(True, f"under {why} rejected")

    check(ps.parse_under(4) == (4, 0) and ps.parse_under('42:3') == (42, 3),
          "under: an anim is its step 0, 'anim:step' names the step")
    c78 = costume(78)
    if c78 is None:
        print("  skip (no CO_078)")
        return
    import costume_placements as cp
    spots = [(q['room'], q['x'], q['y']) for q in cp.placements(refresh=True).get(78, [])]
    check(spots == [(69, 367, 98)],
          f"CO_078 plays at the ear's walk spot in room 69, not at SC_091's "
          f"later put in room 12: {spots}")
    base78 = {'room': 69, 'actor': 1, 'costume': 78, 'base_obj_id': 1}
    last = ps.resolve_sequences(dict(base78, sequences={
        '11': {'anim': 46, 'steps': [2], 'under': '42:3'}}), c78)
    first = ps.resolve_sequences(dict(base78, sequences={
        '11': {'anim': 46, 'steps': [2], 'under': 42}}), c78)
    check(last[0]['specs'] == [('limbs', [(42, 3), (46, 2)])],
          "under 'anim:step': that step, then the chore's limbs")
    fl = ps.frame_figure(c78, last[0]['specs'][0], False)
    ff = ps.frame_figure(c78, first[0]['specs'][0], False)
    check(fl is not None and ff is not None and fl.grid != ff.grid,
          "CO_078 anim 46 over anim 42's last step differs from over step 0")


def test_offset():
    print("sequence offset (a pose held away from the entry's x/y)")
    c20 = costume(20)
    base = {'room': 57, 'actor': 5, 'costume': 20, 'base_obj_id': 1654}
    r = ps.resolve_sequences(dict(base, sequences={
        'rest': {'anim': 6, 'steps': [0]},
        '9': {'anim': 6, 'steps': [0], 'offset': [3, -19]},
        '10': {'anim': 6, 'steps': [0], 'offset': [0, -19],
               'glide': {'frames': 3, 'dy': 19}}}), c20)
    by = {s['name']: s for s in r}
    check(by['9']['specs'] == [('glide', ('limbs', [(6, 0), (6, 0)]), 3, -19, 255)],
          "offset wraps a plain frame as an unscaled shift")
    check([sp[3] for sp in by["10"]["specs"]] == [-19, -9, 0],
          "offset adds to a glide's path (19 px up, back down to the entry)")
    bent = ps.resolve_sequences(dict(base, sequences={
        'rest': {'anim': 6, 'steps': [0]},
        '11': {'anim': 6, 'steps': [0],
               'glide': {'frames': 5, 'path': [[0, 0, 255], [10, 0],
                                               [10, 10, 55]],
                         'scale': [255, 255]}}}), c20)
    check([sp[2:] for sp in {s['name']: s for s in bent}['11']['specs']] ==
          [(0, 0, 255), (5, 0, 255), (10, 0, 255), (10, 5, 155), (10, 10, 55)],
          "a glide path: frames evenly spaced along the bend, scale per point")
    f0 = ps.frame_figure(c20, by['rest']['specs'][0], False)
    f9 = ps.frame_figure(c20, by['9']['specs'][0], False)
    check(f9.oy == f0.oy + 19 and f9.ox == f0.ox - 3 and f9.grid == f0.grid,
          "the shifted frame is the same picture, its origin moved")
    sunk = ps.resolve_sequences(dict(base, sequences={
        'rest': {'anim': 6, 'steps': [0], 'offset': [0, 19]}}), c20)
    check(sunk[0]['specs'] == [('glide', ('limbs', [(6, 0)]), 0, 19, 255)],
          "the rest can sit away from the entry (a cauldron sunk by Elevation)")
    for bad, why in (({'rest': {'anim': 6, 'steps': [0], 'offset': [0, 19]},
                       '4': {'anim': 18, 'steps': [0], 'overlay': True}},
                      "under an overlay"),
                     ({'rest': {'anim': 6, 'steps': [0]},
                       '4': {'anim': 18, 'steps': [0], 'overlay': True, 'offset': [0, -1]}},
                      "on an overlay"),
                     ({'rest': {'anim': 6, 'steps': [0]},
                       '9': {'anim': 6, 'steps': [0], 'offset': [1]}}, "not a pair")):
        try:
            ps.resolve_sequences(dict(base, sequences=bad), c20)
            check(False, f"offset {why} rejected")
        except ValueError:
            check(True, f"offset {why} rejected")


def test_offset_presence():
    c20 = costume(20)
    try:
        ps.resolve_sequences({'room': 57, 'actor': 5, 'costume': 20, 'base_obj_id': 1654,
                              'presence_obj': 1500, 'sequences': {
                                  'rest': {'anim': 6, 'steps': [0], 'offset': [0, 19]}}}, c20)
        check(False, "rest offset on a presence_obj entry rejected")
    except ValueError:
        check(True, "rest offset on a presence_obj entry rejected")


def test_clip_objects():
    print("clip_objects (an object's own z-plane hides a sequence)")
    c20 = costume(20)
    base = {'room': 57, 'actor': 5, 'costume': 20, 'base_obj_id': 1654}
    r = ps.resolve_sequences(dict(base, sequences={
        'rest': {'anim': 6, 'steps': [0]},
        '9': {'anim': 6, 'steps': [0], 'clip_objects': [400]}}), c20)
    check(r[0]['clip_objects'] == [] and r[1]['clip_objects'] == [400],
          "clip_objects carried per sequence")
    try:
        ps.resolve_sequences(dict(base, sequences={
            'rest': {'anim': 6, 'steps': [0]}, '9': {'anim': 6, 'steps': [0],
                                                      'clip_objects': 400}}), c20)
        check(False, "clip_objects not a list rejected")
    except ValueError:
        check(True, "clip_objects not a list rejected")
    import gen_object_patches as gop
    try:
        ro = gop.find_room_dir(29)
    except SystemExit:
        ro = None
    if ro is None or not (Path(ro) / 'objects').exists():
        print("  skip (no room 29)")
        return
    occ = gap.load_object_zplanes(ro, [400], None, (496, 144))
    check(occ[103][330] is False and occ[106][320] and occ[135][355],
          "room 29 object 400: the socket front, at the object's (312, 104)")
    check(not any(occ[y][x] for y in range(144) for x in range(496)
                  if not (312 <= x < 360 and 104 <= y < 136)),
          "nothing outside the object's rectangle")


def test_erase_to_objects():
    print("erase_to_objects (the last frame erases to objects drawn as it leaves)")
    c20 = costume(20)
    base = {'room': 57, 'actor': 5, 'costume': 20, 'base_obj_id': 1654}
    r = ps.resolve_sequences(dict(base, sequences={
        'rest': {'anim': 6, 'steps': [0]},
        '9': {'anim': 6, 'steps': [0], 'erase_to_objects': [885]}}), c20)
    check(r[0]['erase_to_objects'] == [] and r[1]['erase_to_objects'] == [885],
          "erase_to_objects carried per sequence")
    for bad, why in (({'9': {'anim': 6, 'steps': [0], 'erase_to_objects': 885}},
                      "not a list"),
                     ({'4': {'anim': 18, 'steps': [0], 'overlay': True,
                             'erase_to_objects': [885]}}, "on an overlay"),
                     ({'9': {'anim': 6, 'steps': [0], 'unify': False,
                             'erase_to_objects': [885]}}, "with unify off")):
        try:
            ps.resolve_sequences(dict(base, sequences=dict(
                {'rest': {'anim': 6, 'steps': [0]}}, **bad)), c20)
            check(False, f"erase_to_objects {why} rejected")
        except ValueError:
            check(True, f"erase_to_objects {why} rejected")


def test_delta():
    print("delta (key frame + changes)")
    c20 = costume(20)
    base = {'room': 57, 'actor': 5, 'costume': 20, 'base_obj_id': 1654}
    r = ps.resolve_sequences(dict(base, sequences={
        'rest': {'anim': 6, 'steps': [0]},
        '10': {'anim': 42, 'steps': [0, 2, 5, 9], 'delta': True}}), c20)
    by = {s['name']: s for s in r}
    check(by['10']['delta'] and not by['rest']['delta'], "delta carried per sequence")
    row = ps.sq_row_bytes(by['10'], True)
    back = ps.parse_sq_table(ps.SQ_MAGIC + bytes([1]) + row)[0]
    check(back['delta'] and back['single_blit'] and back['mode'] == by['10']['mode'] & 3,
          "SQ mode bit 3 round-trips, single blit set")
    for bad, why in (({'4': {'anim': 18, 'steps': [0, 1], 'overlay': True,
                             'delta': True}}, "on an overlay"),
                     ({'10': {'anim': 42, 'steps': [0, 2], 'unify': False,
                              'delta': True}}, "with unify off")):
        try:
            ps.resolve_sequences(dict(base, sequences=dict(
                {'rest': {'anim': 6, 'steps': [0]}}, **bad)), c20)
            check(False, f"delta {why} rejected")
        except ValueError:
            check(True, f"delta {why} rejected")
    # delta + unify_all (the room-35 pirates): only the key frame
    # joins the shared cell set; delta_tail_objs names the frames left out.
    uni = ps.resolve_sequences(dict(base, unify_all=True, sequences={
        'rest': {'anim': 6, 'steps': [0]},
        '10': {'anim': 42, 'steps': [0, 2], 'delta': True},
        '11': {'as': '10'}}), c20)
    d10 = [s for s in uni if s['name'] == '10'][0]
    check(ps.delta_tail_objs(uni) == {d10['obj'] + 1},
          "delta with unify_all accepted; only the tail is outside the cell set")
    # The ego's row may be delta since 2026-10-26 (ra_lookup_nth($FF) finds it).
    ego = ps.resolve_sequences(dict(base, actor=1, sequences={
        'rest': {'anim': 6, 'steps': [0]},
        '10': {'anim': 42, 'steps': [0, 2], 'delta': True}}), c20)
    check({s['name']: s for s in ego}['10']['delta'], "delta on the ego's row accepted")
    ok = ps.resolve_sequences(dict(base, sequences={
        'rest': {'anim': 6, 'steps': [0]},
        '10': {'anim': 42, 'steps': [0, 2], 'delta': True,
               'erase_to_objects': [885]}}), c20)
    check(ok[1]['erase_to_objects'] == [885], "erase_to_objects goes with delta")


def test_over_objects():
    print("over_objects (a sequence baked over objects the scripts drew)")
    c20 = costume(20)
    base = {'room': 57, 'actor': 5, 'costume': 20, 'base_obj_id': 1654}
    r = ps.resolve_sequences(dict(base, sequences={
        'rest': {'anim': 6, 'steps': [0]},
        '9': {'anim': 6, 'steps': [0], 'over_objects': [885], 'delta': True}}), c20)
    check(r[0]['over_objects'] == [] and r[1]['over_objects'] == [885],
          "over_objects carried per sequence")
    for bad, why in (({'9': {'anim': 6, 'steps': [0], 'over_objects': 885}}, "not a list"),
                     ({'4': {'anim': 18, 'steps': [0], 'overlay': True,
                             'over_objects': [885]}}, "on an overlay")):
        try:
            ps.resolve_sequences(dict(base, sequences=dict(
                {'rest': {'anim': 6, 'steps': [0]}}, **bad)), c20)
            check(False, f"over_objects {why} rejected")
        except ValueError:
            check(True, f"over_objects {why} rejected")
    import gen_object_patches as gop
    ro = gop.find_room_dir(53)
    if ro is None:
        print("  skip (no room 53)")
        return
    bg, W, H = gop.ega_indices_from_ppm(ro / 'BM.ppm')
    pix = gap._room_with_objects(bg, [885], ro)
    diff = {(x, y) for y in range(H) for x in range(W) if pix[y][x] != bg[y][x]}
    check(diff and all(248 <= x < 320 and 32 <= y < 128 for x, y in diff),
          "room 53 with object 885: changed only inside its rectangle")


def test_group():
    print("group (several standing actors drawn as one row)")
    c20 = costume(20)
    base = {'room': 57, 'actor': 5, 'costume': 20, 'x': 135, 'y': 120,
            'base_obj_id': 1654}
    mem = [{'actor': 5, 'anim': 6, 'x': 135, 'y': 120, 'steps': [0, 0, 0]},
           {'actor': 6, 'anim': 6, 'x': 175, 'y': 118, 'steps': [0, 0, 0]}]
    r = ps.resolve_sequences(dict(base, sequences={
        'rest': {'group': {'members': mem}, 'tick': 2},
        '6': {'as_rest': True}}), c20)
    check(r[0]['frames'] == 3 and r[0]['unify'] and r[0]['tick'] == 2
          and r[0]['mode'] == ps.MODE_NAMES['loop'],
          "group rest: one frame per step, unified, loops, tick kept")
    check(r[1]['alias'], "a chore can play the group's run (as_rest)")
    spec = r[0]['specs'][0]
    check(spec[0] == 'group' and [m[4:] for m in spec[1]] == [(0, 0), (40, -2)],
          "members placed relative to the entry's anchor")
    fig = ps.frame_figure(c20, spec, False)
    one = render_anim(c20, 6)
    check(fig is not None and fig.w >= 40 + one.w - 1,
          "one figure holds both members")
    try:
        ps.resolve_sequences(dict(base, sequences={'rest': {'group': {'members': [
            dict(mem[0], steps=[0]), mem[1]]}}}), c20)
        check(False, "members with different step counts rejected")
    except ValueError:
        check(True, "members with different step counts rejected")


def test_limb_state_render():
    print("limb-persistent render")
    c20 = costume(20)
    if c20 is None:
        print("  skip")
        return
    a = render_anim(c20, 6, step=0, mirror=False)
    b = render_limb_state(c20, [(6, 0)], mirror=False)
    check(a is not None and b is not None and a.grid == b.grid and
          (a.ox, a.oy) == (b.ox, b.oy), "single anim == render_anim")
    # the troll's shipped rest pose: composite_layers([6], step 0) is what M0
    # baked; the v2 path must produce the same figure
    m0 = gap.composite_layers(c20, [6], 0, 1, False, explicit_step=0)
    v2 = ps.frame_figure(c20, ('limbs', [(6, 0)]), False)
    check(m0.grid == v2.grid and (m0.ox, m0.oy) == (v2.ox, v2.oy),
          "troll rest: v2 frame == M0 composite (byte-identical figure)")
    # talk frame = rest body + head: differs from the bare talk anim but
    # shares every rest pixel outside the head
    talk = render_limb_state(c20, [(6, 0), (18, 2)], mirror=False)
    bare = render_anim(c20, 18, step=2, mirror=False)
    check(talk is not None and bare is not None, "talk frames render")
    if talk and bare and a:
        rest_px = sum(1 for row in a.grid for v in row if v >= 0)
        talk_px = sum(1 for row in talk.grid for v in row if v >= 0)
        bare_px = sum(1 for row in bare.grid for v in row if v >= 0)
        check(bare_px < talk_px and abs(talk_px - rest_px) < rest_px // 4,
              f"talk composite keeps the body (rest {rest_px}, talk {talk_px}, "
              f"head-only {bare_px} px)")


def test_chore_map_conversion():
    print("kind-1 -> kind-2 conversion")
    e = {'room': 35, 'actor': 10, 'costume': 41,
         'chore_map': {'base_obj_id': 1540, 'chores': [{'chore': 6}, 10]}}
    seqs = ps.sequences_from_chore_map(e, 1508)
    check([s['chore'] for s in seqs] == [ps.REST_CHORE, 6, 10], "rest + chores")
    check(seqs[0]['obj'] == 1508 and seqs[0]['frames'] == 1, "static pose = rest")
    check(seqs[1]['obj'] == 1546 and seqs[1]['mode'] == ps.MODE_ONCE, "chore hold")
    e2 = {'room': 28, 'actor': 3, 'costume': 24, 'presence_obj': 1500,
          'chore_map': {'base_obj_id': 1620, 'chores': []},
          'idle': {'frames': 4, 'base_obj_id': 1620, 'tick': 8}}
    seqs = ps.sequences_from_chore_map(e2, 0)
    check(seqs[0]['obj'] == 1620 and seqs[0]['frames'] == 4 and seqs[0]['tick'] == 8,
          "idle = rest loop")
    objs = ps.frame_objs(e2, seqs)
    check(objs[(0, 0)] == 1500 and objs[(0, 1)] == 1621, "presence frame 0")
    check(ps.sequences_from_chore_map(
        {'chore_map': {'base_obj_id': 1540, 'chores': []}}, 0) == [],
        "no idle, no static -> no rest")


def test_shipped_tables():
    """build_crt on the shipped data: every kind-2 row's SQ run resolves and
    every frame object it names is baked (or is the hook's presence object)."""
    print("shipped RA/SQ tables")
    import os
    argv = sys.argv
    sys.argv = ['build_crt.py']
    try:
        import build_crt
    finally:
        sys.argv = argv
    ra, off, sq = build_crt.build_render_anim_table()
    rows = ps.parse_sq_table(sq)
    n = ra[2]
    for i in range(n):
        r = ra[3 + i * 16:3 + (i + 1) * 16]
        room, co, actor, kind = r[:4]
        check(kind != 1, f"room {room} actor {actor}: no kind-1 row (retired at M4)")
        if kind != ps.RA_KIND_SEQ:
            continue
        k2 = ps.parse_ra_kind2(r[4:])
        if actor == 1:
            check(k2['flags'] & ps.FLAG_COSTUME_GATED,
                  f"room {room}: the ego row is costume-gated")
        first = (k2['sq_addr'] - build_crt.SQ_ROMH_ADDR - 3) // ps.SQ_ROW_SIZE
        check(0 <= first and first + k2['sq_count'] <= len(rows),
              f"room {room} actor {actor}: SQ run in range")
        check(k2['rest'] == 0xFF or k2['rest'] < k2['sq_count'],
              f"room {room} actor {actor}: rest index")
        check((k2['init'] == ps.NO_INIT) == (k2['rest'] == ps.NO_REST),
              f"room {room} actor {actor}: init chore {k2['init']} iff a rest")
        for j in range(k2['sq_count']):
            s = rows[first + j]
            for k in range(s['frames']):
                o = s['obj'] + k
                if k == 0 and j == k2['rest'] and k2['presence_obj']:
                    o = k2['presence_obj']
                check(build_crt._cycle_cells_match.cells(room, o) is not None,
                      f"room {room} actor {actor} chore {s['chore']} frame {k}: "
                      f"obj {o} baked")
    check(sq[:2] == ps.SQ_MAGIC and 3 + sq[2] * ps.SQ_ROW_SIZE == len(sq),
          "SQ table framing")


def main():
    test_serialiser()
    test_resolve_and_derivation()
    test_under()
    test_offset()
    test_offset_presence()
    test_clip_objects()
    test_erase_to_objects()
    test_delta()
    test_over_objects()
    test_group()
    test_limb_state_render()
    test_chore_map_conversion()
    test_shipped_tables()
    print(f"\n{len(FAILS)} failure(s)")
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
