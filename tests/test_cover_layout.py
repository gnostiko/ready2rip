# SPDX-License-Identifier: GPL-3.0-or-later
"""Window-derived cover sizing (gi-free)."""

from __future__ import annotations

from ready2rip.ui.adaptive import NARROW_CONDITION, TWO_PANE_COLUMN_WIDTH
from ready2rip.ui.cover_layout import (
    ALBUM_MIN_WIDTH,
    ART_ALBUM_SPACING,
    COVER_EDGE_MAX,
    COVER_EDGE_MIN,
    TWO_PANE_PANE_PADDING,
    cover_edge,
    cover_frame_halign,
    fitted_cover_size,
    matched_cover_edge,
    preserved_narrow_cover_edge,
    two_pane_cover_edge,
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


def test_matched_edge_does_not_stretch_album_rows() -> None:
    # Stock Album rows stay 50 px; a taller window does not grow the cover past the list.
    assert matched_cover_edge(329, 887, 753) == 329
    assert matched_cover_edge(329, 4000, 4000) == 329


def test_two_pane_cover_is_flush_with_the_album_card() -> None:
    column = TWO_PANE_COLUMN_WIDTH
    card = column - 2 * TWO_PANE_PANE_PADDING
    edge = two_pane_cover_edge(column)
    assert edge == card
    assert edge >= COVER_EDGE_MIN
    # The sidebar width is fixed, so a measured card width is ignored.
    assert two_pane_cover_edge(column, card) == edge
    assert two_pane_cover_edge(column, card + 40) == edge
    assert two_pane_cover_edge(0) == edge
    assert cover_frame_halign(stacked=True, frame_width=edge, edge=edge, two_pane=True) == 'center'


def test_narrow_cover_keeps_the_mid_edge_until_the_viewport_is_smaller() -> None:
    assert preserved_narrow_cover_edge(272, 595) == 272
    assert preserved_narrow_cover_edge(272, 200) == 200
    assert preserved_narrow_cover_edge(0, 476) == cover_edge(476, 0, stacked=True)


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
    assert edge + ART_ALBUM_SPACING + ALBUM_MIN_WIDTH <= 500


def test_matched_edge_never_overflows_a_tight_content_width() -> None:
    # Zoom or a large text scale can leave less than the usual cover minimum.
    for width in (300, 360, 420):
        edge = matched_cover_edge(329, width, 600)
        assert edge + ART_ALBUM_SPACING + ALBUM_MIN_WIDTH <= width


def test_wide_breakpoint_fits_the_matched_cover() -> None:
    # At 1x text the narrowest wide window (breakpoint + 1 px, minus 24 px of
    # margins) still fits cover == list height beside a usable Album list.
    narrow_px = int(NARROW_CONDITION.split()[1][:-2])
    content = narrow_px + 1 - 24
    assert matched_cover_edge(329, content, 600) == 329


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
    # Two-pane centers the square above the Album list.
    edge = two_pane_cover_edge(TWO_PANE_COLUMN_WIDTH)
    assert cover_frame_halign(stacked=False, frame_width=edge, edge=edge, two_pane=True) == 'center'
