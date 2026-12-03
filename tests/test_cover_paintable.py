# SPDX-License-Identifier: GPL-3.0-or-later
"""HiDPI cover paintable reports logical size (requires PyGObject + Gdk)."""

from __future__ import annotations

import pytest

gi = pytest.importorskip('gi')
try:
    gi.require_version('Gdk', '4.0')
    gi.require_version('GdkPixbuf', '2.0')
except ValueError:
    pytest.skip('Gdk 4 not available', allow_module_level=True)

from ready2rip.artwork.fetch import blank_cover_texture, logical_size_paintable


def test_blank_cover_reports_logical_edge_at_scale_2() -> None:
    paintable = blank_cover_texture(252, scale=2)
    assert paintable is not None
    assert paintable.get_intrinsic_width() == 252
    assert paintable.get_intrinsic_height() == 252
    # Underlying texture keeps the HiDPI pixels for sharp drawing.
    assert paintable.texture.get_width() == 504


def test_wrapper_keeps_square_aspect() -> None:
    inner = blank_cover_texture(10, scale=1).texture
    wrapped = logical_size_paintable(inner, 40)
    assert wrapped.get_intrinsic_aspect_ratio() == pytest.approx(1.0)


def _png_artwork(px: int = 200):
    from gi.repository import GdkPixbuf

    from ready2rip.artwork.fetch import ArtworkImage

    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, px, px)
    pixbuf.fill(0x3060C0FF)
    ok, data = pixbuf.save_to_bufferv('png', [], [])
    assert ok
    return ArtworkImage(bytes(data), 'image/png', px, px, 'test')


def test_cover_texture_is_cached_per_image_and_size(monkeypatch) -> None:
    import ready2rip.artwork.fetch as fetch

    fetch.clear_cover_caches()
    decodes = []
    real = fetch.pixbuf_from_artwork
    monkeypatch.setattr(
        fetch, 'pixbuf_from_artwork', lambda *a, **k: decodes.append(1) or real(*a, **k)
    )
    image = _png_artwork()
    first = fetch.cover_texture_from_artwork(image, edge=120)
    assert first.get_width() == 120
    # Same size: same texture, no new decode.
    assert fetch.cover_texture_from_artwork(image, edge=120) is first
    # Another size reuses the decoded source instead of decoding again.
    assert fetch.cover_texture_from_artwork(image, edge=90).get_width() == 90
    assert len(decodes) == 1
    # A different image is not confused with the cached one.
    other = _png_artwork(64)
    assert fetch.cover_texture_from_artwork(other, edge=120) is not first
    assert len(decodes) == 2
    fetch.clear_cover_caches()
    fetch.cover_texture_from_artwork(image, edge=120)
    assert len(decodes) == 3


def test_cover_texture_cache_is_bounded() -> None:
    import ready2rip.artwork.fetch as fetch

    fetch.clear_cover_caches()
    image = _png_artwork()
    for edge in range(50, 50 + 3 * fetch._COVER_TEXTURE_CACHE_SIZE):
        fetch.cover_texture_from_artwork(image, edge=edge)
    assert len(fetch._cover_texture_cache) == fetch._COVER_TEXTURE_CACHE_SIZE
    fetch.clear_cover_caches()
