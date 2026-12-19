# SPDX-License-Identifier: GPL-3.0-or-later
"""GTK helpers for showing album artwork in the UI."""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from collections.abc import Callable

from ready2rip.artwork.image_ops import ArtworkImage

log = logging.getLogger(__name__)

# Decoding and scaling a cover is by far the heaviest thing the window does
# while it is being resized, so both steps are cached: the decoded source once
# per image, and the finished texture per (image, slot size).
_SOURCE_DECODE_MAX = 4096
_COVER_TEXTURE_CACHE_SIZE = 4
_source_cache: tuple[ArtworkImage, int, object] | None = None
_cover_texture_cache: OrderedDict[tuple[int, int, int], tuple[ArtworkImage, object]] = OrderedDict()
_cover_apply_serial = 0
_LOGICAL_PAINTABLE_CLASS = None


def widget_scale_factor(widget) -> int:
    """Return a widget's integer scale factor, or 1 when it cannot be read."""
    try:
        return max(1, int(widget.get_scale_factor()))
    except Exception:
        log.debug('Could not read widget scale factor', exc_info=True)
        return 1


def clear_cover_caches() -> None:
    """Drop cached decodes and textures (tests, or after artwork is replaced)."""
    global _source_cache, _cover_apply_serial
    _source_cache = None
    _cover_texture_cache.clear()
    # Invalidate in-flight async cover applies.
    _cover_apply_serial += 1


def pixbuf_from_artwork(image: ArtworkImage, display_max: int = 256):
    """Create a GdkPixbuf for UI display (scaled down if needed)."""
    import gi

    gi.require_version('GdkPixbuf', '2.0')
    from gi.repository import GdkPixbuf, GLib

    loader = GdkPixbuf.PixbufLoader()
    try:
        loader.write(image.data)
        loader.close()
    except GLib.Error:
        try:
            loader.close()
        except GLib.Error:
            pass
        return None

    pixbuf = loader.get_pixbuf()
    if pixbuf is None:
        return None

    w, h = pixbuf.get_width(), pixbuf.get_height()
    if display_max > 0 and max(w, h) > display_max:
        scale = display_max / max(w, h)
        pixbuf = pixbuf.scale_simple(
            max(1, int(w * scale)),
            max(1, int(h * scale)),
            GdkPixbuf.InterpType.HYPER,
        )
    return pixbuf


def _texture_from_pixbuf(pixbuf):
    """Build a ``Gdk.Texture`` from a pixbuf without deprecated APIs."""
    import gi

    gi.require_version('Gdk', '4.0')
    from gi.repository import Gdk, GLib

    width = pixbuf.get_width()
    height = pixbuf.get_height()
    stride = pixbuf.get_rowstride()
    # Copy pixel data; MemoryTexture keeps a reference to the bytes.
    data = bytes(pixbuf.get_pixels())
    gbytes = GLib.Bytes.new(data)

    if pixbuf.get_has_alpha():
        memory_format = Gdk.MemoryFormat.R8G8B8A8
    else:
        memory_format = Gdk.MemoryFormat.R8G8B8

    try:
        return Gdk.MemoryTexture.new(width, height, memory_format, gbytes, stride)
    except (TypeError, AttributeError, GLib.Error):
        if hasattr(Gdk.Texture, 'new_for_pixbuf'):
            return Gdk.Texture.new_for_pixbuf(pixbuf)
    return None


def texture_from_artwork(image: ArtworkImage, display_max: int = 0):
    """Build a ``Gdk.Texture`` suitable for ``Gtk.Picture`` / ``Gtk.Image``.

    Prefers decoding the encoded image bytes (JPEG/PNG/…) via
    ``Gdk.Texture.new_from_bytes``, which is reliable on GTK 4. Falls back to
    a scaled pixbuf when needed.
    """
    import gi

    gi.require_version('Gdk', '4.0')
    from gi.repository import Gdk, GLib

    # Fast path: decode file bytes directly (no manual MemoryFormat).
    if image.data and display_max <= 0:
        try:
            return Gdk.Texture.new_from_bytes(GLib.Bytes.new(image.data))
        except GLib.Error:
            pass
        except Exception:
            log.debug('Direct artwork texture decode failed', exc_info=True)

    pixbuf = pixbuf_from_artwork(image, display_max=display_max if display_max > 0 else 4096)
    if pixbuf is None:
        # Last try: raw decode without prior scale limit.
        if image.data:
            try:
                return Gdk.Texture.new_from_bytes(GLib.Bytes.new(image.data))
            except Exception:
                log.debug('Fallback artwork texture decode failed', exc_info=True)
                return None
        return None

    return _texture_from_pixbuf(pixbuf)


def _decoded_source(image: ArtworkImage):
    """Decoded pixbuf for *image*, decoded once and reused for every size."""
    global _source_cache
    size = len(image.data or b'')
    if _source_cache is not None and _source_cache[0] is image and _source_cache[1] == size:
        return _source_cache[2]
    pixbuf = pixbuf_from_artwork(image, display_max=_SOURCE_DECODE_MAX)
    if pixbuf is not None:
        _source_cache = (image, size, pixbuf)
    return pixbuf


def cover_texture_from_artwork(image: ArtworkImage, edge: int = 240):
    """Texture of *image* fitted into an *edge*×*edge* box, aspect preserved.

    Wide covers are *edge* wide and shorter; tall covers are *edge* tall and
    narrower. Pass *edge* in **device pixels** (logical size × scale factor)
    for sharp HiDPI output. Results are cached per image and slot size. The
    source bytes are not modified.
    """
    edge = max(1, int(edge))
    key = (id(image), edge, len(image.data or b''))
    hit = _cover_texture_cache.get(key)
    if hit is not None and hit[0] is image:
        _cover_texture_cache.move_to_end(key)
        return hit[1]
    texture = _build_cover_texture(image, edge)
    if texture is not None:
        _cover_texture_cache[key] = (image, texture)
        while len(_cover_texture_cache) > _COVER_TEXTURE_CACHE_SIZE:
            _cover_texture_cache.popitem(last=False)
    return texture


def _build_cover_texture(image: ArtworkImage, edge: int):
    import gi

    gi.require_version('GdkPixbuf', '2.0')
    from gi.repository import GdkPixbuf

    from ready2rip.ui.cover_layout import fitted_cover_size

    pixbuf = _decoded_source(image)
    if pixbuf is None:
        return texture_from_artwork(image, display_max=edge)

    w, h = pixbuf.get_width(), pixbuf.get_height()
    if w <= 0 or h <= 0:
        return None
    nw, nh = fitted_cover_size(w, h, edge)
    if (nw, nh) != (w, h):
        # HYPER is slower but much cleaner than BILINEAR for downscales.
        pixbuf = pixbuf.scale_simple(nw, nh, GdkPixbuf.InterpType.HYPER)
        if pixbuf is None:
            return None
    return _texture_from_pixbuf(pixbuf)


def logical_size_from_texture(texture, scale: int) -> tuple[int, int]:
    """Logical CSS pixel size of a device-pixel *texture* at *scale*.

    Rounding the texture's own dimensions (instead of fitting the source
    image into the slot again) keeps the paintable aspect identical to the
    texture under ``ContentFit.FILL`` on HiDPI, where integer scaling can
    differ from ``fitted_cover_size(src, edge)`` by a pixel.
    """
    scale = max(1, int(scale))
    return (
        max(1, round(int(texture.get_width()) / scale)),
        max(1, round(int(texture.get_height()) / scale)),
    )


def logical_size_paintable(texture, width: int, height: int | None = None):
    """Wrap a HiDPI *texture* so its intrinsic size is logical CSS pixels.

    ``Gdk.Texture`` reports its pixel size as its intrinsic size, so a cover
    texture built at ``size × scale_factor`` made ``Gtk.Picture`` ask for twice
    the width at 125 %/200 % scaling. The Artwork column then grew wider than
    the cover, leaving a gap before the Album list. Drawing still uses every
    texture pixel, so the cover stays sharp. *height* defaults to *width*
    (square placeholder).
    """
    global _LOGICAL_PAINTABLE_CLASS
    if _LOGICAL_PAINTABLE_CLASS is None:
        import gi

        gi.require_version('Gdk', '4.0')
        from gi.repository import Gdk, GObject

        class _LogicalSizePaintable(GObject.Object, Gdk.Paintable):
            __gtype_name__ = 'Ready2RipLogicalSizePaintable'

            def __init__(self, tex, width: int, height: int | None = None) -> None:
                super().__init__()
                self._texture = tex
                self._width = max(1, int(width))
                self._height = max(1, int(height if height is not None else width))

            @property
            def texture(self):
                return self._texture

            def do_get_intrinsic_width(self) -> int:
                return self._width

            def do_get_intrinsic_height(self) -> int:
                return self._height

            def do_get_intrinsic_aspect_ratio(self) -> float:
                return self._width / self._height

            def do_get_flags(self):
                # Static size and contents (GDK_PAINTABLE_STATIC_*).
                return Gdk.PaintableFlags.SIZE | Gdk.PaintableFlags.CONTENTS

            def do_snapshot(self, snapshot, width: float, height: float) -> None:
                self._texture.snapshot(snapshot, width, height)

        _LOGICAL_PAINTABLE_CLASS = _LogicalSizePaintable
    return _LOGICAL_PAINTABLE_CLASS(texture, width, height)


def blank_cover_texture(edge: int, *, scale: int = 1):
    """Transparent *edge*×*edge* (× scale) texture to hold the placeholder slot.

    An empty ``Gtk.Picture`` collapses without a paintable; this keeps the
    placeholder frame the same size as a square cover.
    """
    import gi

    gi.require_version('GdkPixbuf', '2.0')
    from gi.repository import GdkPixbuf

    px = max(1, int(edge) * max(1, int(scale)))
    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, px, px)
    if pixbuf is None:
        return None
    pixbuf.fill(0x00000000)
    texture = _texture_from_pixbuf(pixbuf)
    return logical_size_paintable(texture, int(edge)) if texture is not None else None


def _set_picture_texture(picture_widget, texture, *, scale: int) -> None:
    width, height = logical_size_from_texture(texture, scale)
    picture_widget.set_paintable(logical_size_paintable(texture, width, height))
    try:
        import gi

        gi.require_version('Gtk', '4.0')
        from gi.repository import Gtk

        picture_widget.set_content_fit(Gtk.ContentFit.FILL)
    except Exception:
        log.debug('Could not set cover content fit', exc_info=True)


def apply_artwork_to_picture(
    picture_widget,
    image: ArtworkImage,
    *,
    edge: int = 240,
    is_current: Callable[[], bool] | None = None,
    on_applied: Callable[[], None] | None = None,
) -> bool:
    """Show *image* in a ``Gtk.Picture`` fitted to an *edge*×*edge* slot.

    Cache hits and the mid-resize GPU path (``rescale_cover_paintable``) stay on
    the main thread. A cache miss decodes/scales on a worker thread and applies
    the texture back on the main loop. *is_current* (when set) must return True
    for the result to be applied, so a newer disc/cover/size can cancel a stale
    decode. *on_applied* runs on the main loop after a texture is set (sync or
    async). Returns True when a texture was applied or a decode was started.
    """
    global _cover_apply_serial
    scale = widget_scale_factor(picture_widget)
    dev = max(1, int(edge) * scale)
    key = (id(image), dev, len(image.data or b''))
    hit = _cover_texture_cache.get(key)
    if hit is not None and hit[0] is image:
        _cover_texture_cache.move_to_end(key)
        _set_picture_texture(picture_widget, hit[1], scale=scale)
        if on_applied is not None:
            on_applied()
        return True

    _cover_apply_serial += 1
    serial = _cover_apply_serial

    def worker() -> None:
        texture = cover_texture_from_artwork(image, edge=dev)

        def apply() -> bool:
            if serial != _cover_apply_serial:
                return False
            if is_current is not None and not is_current():
                return False
            if texture is None:
                return False
            _set_picture_texture(picture_widget, texture, scale=scale)
            if on_applied is not None:
                on_applied()
            return False

        from gi.repository import GLib

        GLib.idle_add(apply)

    threading.Thread(target=worker, daemon=True, name='ready2rip-cover-scale').start()
    return True


def rescale_cover_paintable(picture_widget, width: int, height: int | None = None) -> bool:
    """Re-report the current cover at a new logical size without rebuilding it.

    Used while the window is being resized: the existing texture is simply
    drawn at the new size by the GPU, and a crisp one is built once resizing
    settles. Returns False when the picture has no cover paintable to reuse.
    """
    current = picture_widget.get_paintable()
    texture = getattr(current, 'texture', None)
    if texture is None:
        return False
    picture_widget.set_paintable(logical_size_paintable(texture, int(width), height))
    return True
