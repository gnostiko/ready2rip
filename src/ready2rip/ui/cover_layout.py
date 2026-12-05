# SPDX-License-Identifier: GPL-3.0-or-later
"""Cover-art sizing from available window space (gi-free for unit tests)."""

from __future__ import annotations

# Logical px (GTK already applies the display scale). The cap keeps the
# Tracks list on screen at 1000×700 even with large text / 125 % scaling.
COVER_EDGE_MIN = 128
COVER_EDGE_MAX = 320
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


def cover_frame_halign(*, stacked: bool, frame_width: int, edge: int) -> str:
    """Horizontal align of the cover frame in the Artwork column.

    Tall covers are narrower than the slot and are centered so they do not
    hug the leading edge. Wide and square covers fill the slot width, so
    ``start`` and ``center`` look the same; the wide layout still reports
    ``start``. When the groups are stacked the frame is always centered,
    like the Artwork column itself.
    """
    if stacked or int(frame_width) < int(edge):
        return 'center'
    return 'start'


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


# Wide layout: the cover matches the Album list. The list keeps stock Adwaita
# row heights (AdwEntryRow header min-height 50 px, a comfortable touch
# target), so it is the floor; with room to spare the cover grows with the
# window and the rows share the extra height evenly, up to this factor.
ALBUM_ROW_GROWTH_MAX = 1.2
# Album entries stay readable beside the cover (else the breakpoint stacks).
ALBUM_MIN_WIDTH = 240
ART_ALBUM_SPACING = 18
_WIDE_MATCH_WIDTH_SHARE = 0.38
_WIDE_MATCH_HEIGHT_SHARE = 0.50


def matched_cover_edge(list_height: int, content_width: int, visible_height: int) -> int:
    """Wide-layout cover edge that equals the Album list height or exceeds it.

    *list_height* is the list's natural height with stock rows. The window may
    make the cover larger (rows then grow to match, at most
    ALBUM_ROW_GROWTH_MAX); it is never smaller than the list unless the width
    cannot fit both, which the narrow breakpoint normally prevents.
    """
    if list_height <= 0:
        return cover_edge(content_width, visible_height, stacked=False)
    target = list_height
    room = []
    if content_width > 0:
        room.append(content_width * _WIDE_MATCH_WIDTH_SHARE)
    if visible_height > 0:
        room.append(visible_height * _WIDE_MATCH_HEIGHT_SHARE)
    if room:
        target = max(list_height, min(int(min(room)), int(list_height * ALBUM_ROW_GROWTH_MAX)))
    if content_width > 0:
        fit = content_width - ART_ALBUM_SPACING - ALBUM_MIN_WIDTH
        target = min(target, max(COVER_EDGE_MIN, fit))
    return max(COVER_EDGE_MIN, int(target))


def distribute_extra_height(base_heights: list[int], extra: int) -> list[int]:
    """Row heights that add *extra* px to *base_heights*, spread evenly.

    The remainder goes to the first rows so the total is exact.
    """
    n = len(base_heights)
    if n == 0 or extra <= 0:
        return list(base_heights)
    share, rem = divmod(int(extra), n)
    return [h + share + (1 if i < rem else 0) for i, h in enumerate(base_heights)]
