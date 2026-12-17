#!/usr/bin/env python3
"""How an iMUSE fade becomes a SID release.

The SID has no per-voice volume, so a fade to nothing lets go of the song's voices at a
release rate chosen to match the fade's length.  Shared by the converter, the Format C
spec and the switch lab; no imports, because the converter runs it.
"""
#: The SID's release times in seconds, by nibble.
RELEASE_S = (.006, .024, .048, .072, .114, .168, .204, .240, .300, .75, 1.5, 2.4, 3.0, 9.0,
             15.0, 24.0)
#: A release is steeper than iMUSE's fade: measured on the map door's song 107.
RELEASE_STRETCH = 1.6


def release_nibble(seconds):
    """A fade's length -> the release nibble nearest it."""
    return min(range(len(RELEASE_S)),
               key=lambda i: abs(RELEASE_S[i] - RELEASE_STRETCH * seconds))


def fade_nibble(time):
    """iMUSE's fade time, in 1/60 s -> the release nibble."""
    return release_nibble(time / 60.0)
