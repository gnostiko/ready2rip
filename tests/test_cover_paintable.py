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
    assert wrapped.get_intrinsic_width() == 40
    assert wrapped.get_intrinsic_height() == 40


def test_wrapper_reports_non_square_aspect() -> None:
    inner = blank_cover_texture(10, scale=1).texture
    wrapped = logical_size_paintable(inner, 40, 30)
    assert wrapped.get_intrinsic_width() == 40
    assert wrapped.get_intrinsic_height() == 30
    assert wrapped.get_intrinsic_aspect_ratio() == pytest.approx(40 / 30)


def _png_artwork(px: int = 200):
    from gi.repository import GdkPixbuf

    from ready2rip.artwork.fetch import ArtworkImage

    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, px, px)
    pixbuf.fill(0x3060C0FF)
    ok, data = pixbuf.save_to_bufferv('png', [], [])
    assert ok
    return ArtworkImage(bytes(data), 'image/png', px, px, 'test')


def test_cover_texture_is_cached_per_image_and_size(monkeypatch) -> None:
    import ready2rip.artwork.display as display
    import ready2rip.artwork.fetch as fetch

    fetch.clear_cover_caches()
    decodes = []
    real = display.pixbuf_from_artwork
    monkeypatch.setattr(
        display, 'pixbuf_from_artwork', lambda *a, **k: decodes.append(1) or real(*a, **k)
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
    import ready2rip.artwork.display as display
    import ready2rip.artwork.fetch as fetch

    fetch.clear_cover_caches()
    image = _png_artwork()
    for edge in range(50, 50 + 3 * display._COVER_TEXTURE_CACHE_SIZE):
        fetch.cover_texture_from_artwork(image, edge=edge)
    assert len(display._cover_texture_cache) == display._COVER_TEXTURE_CACHE_SIZE
    fetch.clear_cover_caches()


def _rect_artwork(width: int, height: int, *, left, right, fill=(40, 40, 40, 255)):
    """RGB edges that make crop-vs-fit easy to see."""
    import io

    from PIL import Image

    from ready2rip.artwork.fetch import ArtworkImage

    im = Image.new('RGBA', (width, height), fill)
    px = im.load()
    band = max(1, min(width, height) // 8)
    for y in range(height):
        for x in range(band):
            px[x, y] = left
        for x in range(width - band, width):
            px[x, y] = right
    buf = io.BytesIO()
    im.save(buf, 'PNG')
    data = buf.getvalue()
    return ArtworkImage(data, 'image/png', width, height, 'test'), data


def _texture_to_image(texture):
    import tempfile
    from pathlib import Path

    from PIL import Image

    with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as fh:
        path = Path(fh.name)
    try:
        texture.save_to_png(str(path))
        return Image.open(path).convert('RGBA')
    finally:
        path.unlink(missing_ok=True)


def _pixel(im, x, y):
    return im.getpixel((int(x), int(y)))


def test_wide_cover_texture_matches_aspect_and_keeps_edges() -> None:
    import ready2rip.artwork.fetch as fetch

    fetch.clear_cover_caches()
    image, original = _rect_artwork(200, 100, left=(255, 0, 0, 255), right=(0, 0, 255, 255))
    tex = fetch.cover_texture_from_artwork(image, edge=100)
    assert tex.get_width() == 100 and tex.get_height() == 50
    im = _texture_to_image(tex)
    assert im.size == (100, 50)
    # No padding: every row is image pixels, and both source edges survive.
    left = _pixel(im, 2, 25)
    right = _pixel(im, 97, 25)
    mid = _pixel(im, 50, 25)
    assert left[0] > 200
    assert right[2] > 200
    assert mid[0] < 80
    assert image.data == original
    fetch.clear_cover_caches()


def test_tall_cover_texture_matches_aspect_and_keeps_edges() -> None:
    import ready2rip.artwork.fetch as fetch

    fetch.clear_cover_caches()
    image, _ = _rect_artwork(100, 200, left=(255, 0, 0, 255), right=(0, 0, 255, 255))
    im = _texture_to_image(fetch.cover_texture_from_artwork(image, edge=100))
    assert im.size == (50, 100)
    left = _pixel(im, 2, 50)
    right = _pixel(im, 47, 50)
    assert left[0] > 200
    assert right[2] > 200
    fetch.clear_cover_caches()


def test_square_cover_still_fills_the_slot() -> None:
    import ready2rip.artwork.fetch as fetch

    fetch.clear_cover_caches()
    image, _ = _rect_artwork(120, 120, left=(255, 0, 0, 255), right=(0, 0, 255, 255))
    im = _texture_to_image(fetch.cover_texture_from_artwork(image, edge=90))
    assert im.size == (90, 90)
    assert _pixel(im, 0, 45)[0] > 200
    assert _pixel(im, 89, 45)[2] > 200
    fetch.clear_cover_caches()


def test_example_live_in_the_lbc_cover_fits_slot_width() -> None:
    from pathlib import Path

    import ready2rip.artwork.fetch as fetch
    from ready2rip.artwork.fetch import ArtworkImage
    from ready2rip.ui.cover_layout import fitted_cover_size

    path = Path('/workspace/ready2rip-fixes/cover-aspect/a7x-lbc.png')
    if not path.is_file():
        pytest.skip('example cover not on this machine')
    data = path.read_bytes()
    image = ArtworkImage(data, 'image/png', 1676, 1480, 'file')
    fetch.clear_cover_caches()
    tex = fetch.cover_texture_from_artwork(image, edge=400)
    assert (tex.get_width(), tex.get_height()) == fitted_cover_size(1676, 1480, 400)
    assert tex.get_width() == 400 and tex.get_height() == 353
    im = _texture_to_image(tex)
    # A crop would drop the left 98 source pixels; the far-left column still
    # has artwork (the DVD logo area is not empty).
    mid_left = _pixel(im, 2, im.size[1] // 2)
    assert sum(mid_left[:3]) > 20
    assert image.data == data
    fetch.clear_cover_caches()


class _FakePicture:
    def __init__(self, scale: int = 2) -> None:
        self._scale = scale
        self.paintable = None
        self.content_fit = None

    def get_scale_factor(self) -> int:
        return self._scale

    def set_paintable(self, paintable) -> None:
        self.paintable = paintable

    def get_paintable(self):
        return self.paintable

    def set_content_fit(self, fit) -> None:
        self.content_fit = fit


def test_apply_artwork_logical_size_follows_texture_on_hidpi() -> None:
    """Logical size comes from the texture / scale, not a second source fit.

    300×100 into a 100 px slot is 100×33 at 1×, but the 2× texture is
    200×67, so the paintable must be 100×34 or FILL would stretch.
    """
    import ready2rip.artwork.fetch as fetch
    from ready2rip.ui.cover_layout import fitted_cover_size

    fetch.clear_cover_caches()
    image, _ = _rect_artwork(300, 100, left=(255, 0, 0, 255), right=(0, 0, 255, 255))
    assert fitted_cover_size(300, 100, 100) == (100, 33)
    tex = fetch.cover_texture_from_artwork(image, edge=200)
    assert (tex.get_width(), tex.get_height()) == (200, 67)
    assert fetch.logical_size_from_texture(tex, 2) == (100, 34)

    picture = _FakePicture(scale=2)
    assert fetch.apply_artwork_to_picture(picture, image, edge=100)
    assert picture.paintable is not None
    assert picture.paintable.get_intrinsic_width() == 100
    assert picture.paintable.get_intrinsic_height() == 34
    fetch.clear_cover_caches()
