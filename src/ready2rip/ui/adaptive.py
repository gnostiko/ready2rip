# SPDX-License-Identifier: GPL-3.0-or-later
"""Adaptive-layout rules for the main window (gi-free so CI can test them).

Thresholds use ``sp`` so they follow the text scale factor, as libadwaita
recommends for breakpoints (Adw.BreakpointCondition, "Adaptive Layouts").
Only one Adw.Breakpoint is active at a time, so each condition below carries
every setting for its size class.
"""

from __future__ import annotations

# Artwork stacks above Album. Side by side, the cover matches the Album list
# height (~330 px at 1x text), so it needs ~cover + 18 + 240 px of content.
NARROW_CONDITION = 'max-width: 620sp'
# Phone / split-screen width: track rows reflow (artist under title) and the
# header bar drops its title so the actions and window controls still fit.
COMPACT_CONDITION = 'max-width: 480sp'
# Minimum width: the extras chevron and the lyrics button leave the track rows
# (tap a row to reach its extras and Lyrics). A row with every column (check,
# #, Title, Time, Verify, chevron, lyrics) measures 351 px at 1x text, wider
# than the 350 px content of a minimum-size window, so it would clip there;
# 380sp starts the class just above that with a margin for wider fonts.
TIGHT_CONDITION = 'max-width: 380sp'

LAYOUT_WIDE = 'wide'
LAYOUT_NARROW = 'narrow'

# Track list: Title and Artist share the flexible width 3 : 2 in every row,
# so columns line up and neither leaves a large dead gap (HIG: "the width of
# each container always feels good").
TITLE_SPAN = 3
ARTIST_SPAN = 2
# Spacing between every track column (#, Title, Artist, Time, Verify):
# Adwaita's 12 px row spacing.
TRACK_COLUMN_SPACING = 12
