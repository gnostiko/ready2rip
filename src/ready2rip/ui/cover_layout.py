# SPDX-License-Identifier: GPL-3.0-or-later
"""Cover-art sizing from available window space (gi-free for unit tests)."""

from __future__ import annotations

# Logical px (GTK already applies the display scale). The cap keeps the
# Tracks list on screen at 1000×700 even with large text / 125 % scaling.
COVER_EDGE_MIN = 128
COVER_EDGE_MAX = 320
# Two-pane sidebar: inset around the cover and Album card, matching left_pane_box.
TWO_PANE_PANE_PADDING = 24
# Fraction of the content width / visible height the square may take.
_WIDE_WIDTH_SHARE = 0.32
_WIDE_HEIGHT_SHARE = 0.40
_STACKED_WIDTH_SHARE = 0.60
_STACKED_HEIGHT_SHARE = 0.35


def fitted_cover_size(src_width: int, src_height: int, edge: int) -> tuple[int, int]:
    """Width and height of *src* fitted into an *edge*×*edge* box.

    The image keeps its aspect ratio and never exceeds *edge* on either side.
    Wide covers keep the full width and become shorter; tall covers keep the
    full height and become narrower; square covers stay *edge*×*edge*.
    """
    edge = max(1, int(edge))
    width, height = int(src_width), int(src_height)
    if width <= 0 or height <= 0:
        return edge, edge
    if width >= height:
        return edge, max(1, min(edge, round(edge * height / width)))
    return max(1, min(edge, round(edge * width / height))), edge


def cover_frame_halign(
    *,
    stacked: bool,
    frame_width: int,
    edge: int,
    two_pane: bool = False,
) -> str:
    """Horizontal align of the cover frame in the Artwork column.

    Tall covers are narrower than the slot and are centered so they do not
    hug the leading edge. Wide and square covers fill the slot width, so
    ``start`` and ``center`` look the same; the stacked-wide layout still
    reports ``start``. Narrow, stacked, and two-pane layouts center the frame.
    """
    if two_pane or stacked or int(frame_width) < int(edge):
        return 'center'
    return 'start'


def two_pane_cover_edge(column_width: int = 0, card_width: int = 0) -> int:
    """Square cover edge for the fixed two-pane sidebar.

    *column_width* is the sidebar width. The framed square fills that width
    minus the 24 px side padding. *card_width* is ignored: the sidebar does
    not resize from the Album card.
    """
    from ready2rip.ui.adaptive import TWO_PANE_COLUMN_WIDTH

    del card_width
    width = int(column_width) if column_width > 0 else TWO_PANE_COLUMN_WIDTH
    card = max(1, width - 2 * TWO_PANE_PANE_PADDING)
    fit = card
    target = max(COVER_EDGE_MIN, fit)
    return max(1, min(target, fit))


def preserved_narrow_cover_edge(mid_edge: int, content_width: int) -> int:
    """Keep the mid-layout cover size when the window collapses to narrow.

    *mid_edge* is the side-by-side square. The narrow view keeps that edge
    unless the content width, already inside the horizontal margins, is
    smaller. A missing mid size falls back to the stacked cover rule.
    """
    edge = int(mid_edge)
    if edge <= 0:
        return cover_edge(content_width, 0, stacked=True)
    if content_width > 0:
        edge = min(edge, int(content_width))
    return max(1, edge)


def cover_edge(content_width: int, visible_height: int, *, stacked: bool) -> int:
    """Square cover edge for the given content width and scrolled-view height.

    *stacked* is the narrow layout (Artwork above Album). The result is even,
    so HiDPI textures stay pixel-aligned.
    """
    w_share, h_share = (
        (_STACKED_WIDTH_SHARE, _STACKED_HEIGHT_SHARE)
        if stacked
        else (_WIDE_WIDTH_SHARE, _WIDE_HEIGHT_SHARE)
    )
    candidates = []
    if content_width > 0:
        candidates.append(content_width * w_share)
    if visible_height > 0:
        candidates.append(visible_height * h_share)
    if not candidates:
        return 280 if not stacked else 200
    edge = int(min(candidates))
    edge = max(COVER_EDGE_MIN, min(COVER_EDGE_MAX, edge))
    return edge - (edge % 2)


# Album entries stay readable beside the cover (else the breakpoint stacks).
ALBUM_MIN_WIDTH = 240
ART_ALBUM_SPACING = 18


def matched_cover_edge(list_height: int, content_width: int, visible_height: int) -> int:
    """Stacked-wide cover edge that matches the Album list height.

    *list_height* is the list's natural height with stock rows. The cover
    follows that height and does not stretch the rows. It shrinks only when
    the width cannot fit the cover beside a usable Album list.
    """
    del visible_height  # bottom-edge resize must not shift the cover
    if list_height <= 0:
        target = cover_edge(content_width, 0, stacked=False)
    else:
        target = int(list_height)
    if content_width > 0:
        # cover + 18 + Album minimum must stay inside the content width,
        # including when text scale or zoom shrinks the usable width.
        fit = int(content_width) - ART_ALBUM_SPACING - ALBUM_MIN_WIDTH
        target = min(target, fit)
    return max(1, int(target))
