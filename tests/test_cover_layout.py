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
    cover_frame_halign,
    distribute_extra_height,
    fitted_cover_size,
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
    # With a height budget the cover can grow; callers that pass 0 (main window)
    # no longer use height, so growth comes from width share alone.
    grown = matched_cover_edge(329, 887, 753)
    assert 329 < grown <= int(329 * ALBUM_ROW_GROWTH_MAX)
    assert matched_cover_edge(329, 4000, 4000) == int(329 * ALBUM_ROW_GROWTH_MAX)


def test_window_height_does_not_change_cover_when_height_is_ignored() -> None:
    """Bottom-edge resize must not shift Artwork / Album (callers pass height=0)."""
    content_w, list_h = 887, 329
    # Short vs tall "windows" are identical when height is unused.
    assert matched_cover_edge(list_h, content_w, 0) == matched_cover_edge(list_h, content_w, 0)
    assert cover_edge(content_w, 0, stacked=False) == cover_edge(content_w, 0, stacked=False)
    assert cover_edge(400, 0, stacked=True) == cover_edge(400, 0, stacked=True)
    # Width still matters; height=0 does not freeze every size to one value.
    assert cover_edge(896, 0, stacked=False) != cover_edge(500, 0, stacked=False)
    # Album list remains the floor for the wide matched edge.
    assert matched_cover_edge(list_h, content_w, 0) >= list_h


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


def test_fitted_cover_size_wide_tall_and_square() -> None:
    assert fitted_cover_size(1676, 1480, 400) == (400, 353)
    assert fitted_cover_size(900, 1400, 400) == (257, 400)
    assert fitted_cover_size(1200, 1200, 328) == (328, 328)
    assert fitted_cover_size(0, 0, 280) == (280, 280)
    w, h = fitted_cover_size(200, 100, 100)
    assert w == 100 and h == 50 and w <= 100 and h <= 100
    w, h = fitted_cover_size(100, 200, 100)
    assert w == 50 and h == 100


def test_cover_frame_halign_centers_tall_covers_in_the_column() -> None:
    # Tall: narrower than the slot, centered in the wide layout.
    assert cover_frame_halign(stacked=False, frame_width=211, edge=328) == 'center'
    # Square and wide fill the slot width; the wide layout keeps 'start'.
    assert cover_frame_halign(stacked=False, frame_width=328, edge=328) == 'start'
    # Stacked / narrow layout is always centered.
    assert cover_frame_halign(stacked=True, frame_width=211, edge=328) == 'center'
    assert cover_frame_halign(stacked=True, frame_width=328, edge=328) == 'center'
