# SPDX-License-Identifier: GPL-3.0-or-later
"""Derive Adwaita-friendly accent washes from album artwork."""

from __future__ import annotations

import colorsys
import io
import logging
import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ready2rip.artwork.fetch import ArtworkImage

log = logging.getLogger(__name__)

# Sample grid edge; small enough for UI-thread use after a rip/art change.
_SAMPLE_EDGE = 40
# Skip near-black / near-white (borders, letterboxing, blown highlights).
_MIN_LUMA = 0.12
_MAX_LUMA = 0.88
_MIN_SAT = 0.08
# Adwaita-like wash: moderate chroma, theme-aware lightness.
_CHROMA_MAX = 0.42
_LIGHT_L = 0.48
_DARK_L = 0.58


def adwaita_accent_rgb(
    image: ArtworkImage | bytes,
    *,
    dark: bool = False,
) -> tuple[int, int, int] | None:
    """Return an RGB accent wash from *image*, or None if none can be derived.

    Picks a chroma-weighted mean hue from mid-tone pixels, then clamps
    saturation/lightness so the rip banner fill reads like a soft Adwaita
    accent tint rather than a raw poster color.
    """
    data = image.data if hasattr(image, 'data') else image
    if not data:
        return None
    samples = _sample_pixels(data)
    if not samples:
        return None

    # Chroma-weighted mean in a circular hue space (degrees via unit circle).
    sum_x = 0.0
    sum_y = 0.0
    sum_w = 0.0
    for r, g, b in samples:
        h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        luma = 0.2126 * (r / 255.0) + 0.7152 * (g / 255.0) + 0.0722 * (b / 255.0)
        if luma < _MIN_LUMA or luma > _MAX_LUMA or s < _MIN_SAT:
            continue
        w = s * s * (1.0 - abs(luma - 0.5) * 1.4)
        if w <= 0:
            continue
        ang = h * 2.0 * math.pi
        sum_x += math.cos(ang) * w
        sum_y += math.sin(ang) * w
        sum_w += w

    if sum_w < 1e-6:
        # Fall back to plain mean of mid tones (greyscale covers).
        rs = [p[0] for p in samples]
        gs = [p[1] for p in samples]
        bs = [p[2] for p in samples]
        r = sum(rs) / len(rs) / 255.0
        g = sum(gs) / len(gs) / 255.0
        b = sum(bs) / len(bs) / 255.0
        h, s, _v = colorsys.rgb_to_hsv(r, g, b)
    else:
        h = (math.atan2(sum_y, sum_x) / (2.0 * math.pi)) % 1.0
        # Mean saturation of contributing samples, then clamp.
        sats: list[float] = []
        for r, g, b in samples:
            _h, s, _v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
            luma = 0.2126 * (r / 255.0) + 0.7152 * (g / 255.0) + 0.0722 * (b / 255.0)
            if _MIN_LUMA <= luma <= _MAX_LUMA and s >= _MIN_SAT:
                sats.append(s)
        s = min(_CHROMA_MAX, sum(sats) / len(sats) if sats else 0.25)

    s = max(0.18, min(_CHROMA_MAX, s))
    v = _DARK_L if dark else _LIGHT_L
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    return (
        max(0, min(255, round(r * 255))),
        max(0, min(255, round(g * 255))),
        max(0, min(255, round(b * 255))),
    )


def _sample_pixels(data: bytes) -> list[tuple[int, int, int]]:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            im = im.convert('RGB')
            im.thumbnail((_SAMPLE_EDGE, _SAMPLE_EDGE))
            return list(im.getdata())
    except Exception as exc:
        log.debug('PIL sample failed (%s); trying GdkPixbuf', exc)

    try:
        import gi

        gi.require_version('GdkPixbuf', '2.0')
        from gi.repository import GdkPixbuf

        loader = GdkPixbuf.PixbufLoader()
        loader.write(data)
        loader.close()
        pixbuf = loader.get_pixbuf()
        if pixbuf is None:
            return []
        w, h = pixbuf.get_width(), pixbuf.get_height()
        scale = min(_SAMPLE_EDGE / max(w, 1), _SAMPLE_EDGE / max(h, 1), 1.0)
        if scale < 1.0:
            pixbuf = pixbuf.scale_simple(
                max(1, int(w * scale)),
                max(1, int(h * scale)),
                GdkPixbuf.InterpType.BILINEAR,
            )
        if pixbuf is None:
            return []
        pixels = pixbuf.get_pixels()
        n_ch = pixbuf.get_n_channels()
        rowstride = pixbuf.get_rowstride()
        pw, ph = pixbuf.get_width(), pixbuf.get_height()
        out: list[tuple[int, int, int]] = []
        for y in range(ph):
            row = y * rowstride
            for x in range(pw):
                i = row + x * n_ch
                out.append((pixels[i], pixels[i + 1], pixels[i + 2]))
        return out
    except Exception as exc:
        log.debug('GdkPixbuf sample failed: %s', exc)
        return []
