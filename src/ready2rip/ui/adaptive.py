# SPDX-License-Identifier: GPL-3.0-or-later
"""Adaptive-layout rules for the main window (gi-free so CI can test them).

Thresholds use ``sp`` so they follow the text scale factor, as libadwaita
recommends for breakpoints (Adw.BreakpointCondition, "Adaptive Layouts").
Only one Adw.Breakpoint is active at a time, so each condition below carries
every setting for its size class.
"""

from __future__ import annotations

from ready2rip.i18n import _

# Two-pane desktop: cover + Album on the left, Tracks on the right.
# Below this width the disc view returns to the single-scroll layout.
# The left sidebar, divider, and right Tracks pane need about 894 px together.
# 930sp starts two-pane above that combined minimum, with headroom for wider fonts.
TWO_PANE_CONDITION = 'min-width: 930sp'
# Left sidebar width, including the 24 px inset around the cover and Album card.
# 360 px leaves a 312 px card, so the cover can sit flush with that card.
TWO_PANE_COLUMN_WIDTH = 360
# Artwork stacks above Album. Side by side, the cover matches the Album list
# height (~330 px at 1x text), so it needs ~cover + 18 + 240 px of content.
NARROW_CONDITION = 'max-width: 620sp'
# Phone / split-screen width: track rows reflow (artist under title) and the
# header bar drops its title so the actions and window controls still fit.
COMPACT_CONDITION = 'max-width: 480sp'
# Minimum width: the extras chevron and the lyrics button leave the track rows
# (tap a row to reach its extras and Lyrics). With those columns still shown,
# the track row plus the page margins measures about 403 px, which is wider
# than a shrinking window and makes AdwToolbarView warn. 430sp starts the
# class above that measurement, with headroom for wider fonts.
TIGHT_CONDITION = 'max-width: 430sp'

LAYOUT_WIDE = 'wide'
LAYOUT_NARROW = 'narrow'
LAYOUT_TWO_PANE = 'two-pane'
LAYOUT_STACKED = 'stacked'

# Track list: Title and Artist share the flexible width 5 : 4 in every row,
# so multi-artist credits have room before they ellipsize and titles stay
# readable (HIG: "the width of each container always feels good").
TITLE_SPAN = 5
ARTIST_SPAN = 4
# Spacing between every track column (#, Title, Artist, Time, Verify):
# Adwaita's 12 px row spacing.
TRACK_COLUMN_SPACING = 12


def tracks_header_title(count: int, runtime: str = '', *, show_runtime: bool = True) -> str:
    """Tracks group title. Wide layouts append the disc runtime; narrow ones omit it."""
    n = int(count or 0)
    clock = (runtime or '').strip()
    if n <= 0:
        return _('Tracks')
    if show_runtime and clock:
        # Translators: {n} is the track count; {runtime} is the disc length, e.g. 1:06:14.
        return _('Tracks · {n} · {runtime}').format(n=n, runtime=clock)
    # Translators: {n} is the number of tracks on the disc.
    return _('Tracks · {n}').format(n=n)
