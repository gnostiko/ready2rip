# SPDX-License-Identifier: GPL-3.0-or-later
"""Window-derived cover sizing (gi-free)."""

from __future__ import annotations

from ready2rip.ui.adaptive import NARROW_CONDITION
from ready2rip.ui.cover_layout import (
    ALBUM_MIN_WIDTH,
    ALBUM_ROW_GROWTH_MAX,
    ART_ALBUM_SPACING,
    COVER_EDGE_MAX,
    COVER_EDGE_MIN,
    cover_edge,
    distribute_extra_height,
    matched_cover_edge,
)


def test_default_window_matches_previous_first_paint() -> None:
    # 1000×700 window: ~896 px content, ~650 px below the header bar.
    assert 250 <= cover_edge(896, 650, stacked=False) <= 290


def test_short_window_shrinks_cover() -> None:
    assert cover_edge(896, 400, stacked=False) == 160


def test_clamped_and_even() -> None:
    assert cover_edge(4000, 4000, stacked=False) == COVER_EDGE_MAX
    assert cover_edge(100, 100, stacked=True) == COVER_EDGE_MIN
    assert cover_edge(901, 2000, stacked=False) % 2 == 0


def test_unknown_size_has_fallback() -> None:
    assert cover_edge(0, 0, stacked=False) == 280


# Wide layout: cover matches the Album list (6 stock rows ≈ 329 px).
def test_matched_edge_equals_list_at_default_window() -> None:
    assert matched_cover_edge(329, 887, 653) == 329


def test_matched_edge_never_below_list_height() -> None:
    # A short window does not shrink the cover below the list (rows stay stock).
    assert matched_cover_edge(329, 887, 300) == 329


def test_matched_edge_grows_with_window_up_to_cap() -> None:
    grown = matched_cover_edge(329, 887, 753)
    assert 329 < grown <= int(329 * ALBUM_ROW_GROWTH_MAX)
    assert matched_cover_edge(329, 4000, 4000) == int(329 * ALBUM_ROW_GROWTH_MAX)


def test_matched_edge_leaves_album_room() -> None:
    edge = matched_cover_edge(329, 500, 653)
    assert edge <= 500 - ART_ALBUM_SPACING - ALBUM_MIN_WIDTH


def test_wide_breakpoint_fits_the_matched_cover() -> None:
    # At 1x text the narrowest wide window (breakpoint + 1 px, minus 24 px of
    # margins) still fits cover == list height beside a usable Album list.
    narrow_px = int(NARROW_CONDITION.split()[1][:-2])
    content = narrow_px + 1 - 24
    assert matched_cover_edge(329, content, 600) == 329


def test_distribute_extra_height_is_exact_and_even() -> None:
    rows = distribute_extra_height([50] * 6, 8)
    assert sum(rows) == 308
    assert max(rows) - min(rows) <= 1
    assert distribute_extra_height([50, 50], 0) == [50, 50]
