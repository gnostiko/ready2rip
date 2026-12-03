# SPDX-License-Identifier: GPL-3.0-or-later
"""Pick the rip progress colour from the album artwork (gi-free; PIL optional).

Method
------
1. **Sample.** The cover is downscaled to at most 48 px on its long edge.
2. **Candidates.** Pixels that are near-black, near-white or neutral grey
   (OKLab lightness outside 0.18–0.95, or OKLCH chroma below 0.04) are set
   aside; borders, letterboxing and blown highlights never vote.
3. **Quantise.** The remaining pixels are clustered in OKLab with median cut
   (8 boxes) refined by three k-means passes.
4. **Score.** Each cluster scores ``population × chroma`` (with a mild bias
   toward mid-tones). Population is a share of *all* sampled pixels, and a
   cluster under 2 % of the cover is ignored, so one tiny vivid logo on a
   mostly white or black cover does not win. If the colourful pixels are
   under 3 % of the cover (greyscale, sepia-grey), there is no colour and
   the caller keeps the system accent.
5. **Fit.** The winner keeps its hue and chroma. Only OKLCH lightness is moved,
   separately for the light and dark style, until the fill reaches 3:1
   (WCAG 1.4.11) against the progress trough; chroma is reduced only when
   the sRGB gamut forces it.

Extraction results are cached per cover (hash of the image bytes); fitting is
cheap and is redone whenever the style changes.
"""

from __future__ import annotations

import hashlib
import io
import logging
import math
from collections import OrderedDict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ready2rip.artwork.fetch import ArtworkImage

log = logging.getLogger(__name__)

RGB = tuple[int, int, int]
# OKLCH: lightness 0..1, chroma ~0..0.4, hue in degrees.
OKLCH = tuple[float, float, float]

_SAMPLE_EDGE = 48
_MIN_L, _MAX_L = 0.18, 0.95
_MIN_CHROMA = 0.04
_BOXES = 8
_KMEANS_PASSES = 3
_MIN_CLUSTER_SHARE = 0.02
_MIN_COLOURFUL_SHARE = 0.03
_CACHE_SIZE = 32

# Adwaita progress trough = 15 % of the foreground over the window background
# (libadwaita base.css: color-mix(in srgb, currentColor 15%, transparent)).
# Light: #000006 @80 % on #fafafb; dark: #ffffff on #222226.
PROGRESS_TROUGH_RGB: dict[bool, RGB] = {
    False: (220, 220, 221),
    True: (67, 67, 71),
}
# WCAG 2.1 SC 1.4.11 (non-text contrast): UI components need 3:1.
MIN_PROGRESS_CONTRAST = 3.0
# Fit a hair above the minimum so 8-bit rounding can never land under it.
_FIT_CONTRAST = MIN_PROGRESS_CONTRAST + 0.05


# —— colour maths ——


def _to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _from_linear(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def relative_luminance(rgb: RGB) -> float:
    r, g, b = (_to_linear(max(0, min(255, int(c))) / 255.0) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a: RGB, b: RGB) -> float:
    la, lb = relative_luminance(a), relative_luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def rgb_to_oklab(rgb: RGB) -> tuple[float, float, float]:
    r, g, b = (_to_linear(c / 255.0) for c in rgb)
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_,
    )


def _oklab_to_linear(lab: tuple[float, float, float]) -> tuple[float, float, float]:
    big_l, a, b = lab
    l_ = big_l + 0.3963377774 * a + 0.2158037573 * b
    m_ = big_l - 0.1055613458 * a - 0.0638541728 * b
    s_ = big_l - 0.0894841775 * a - 1.2914855480 * b
    cl, cm, cs = l_**3, m_**3, s_**3
    return (
        4.0767416621 * cl - 3.3077115913 * cm + 0.2309699292 * cs,
        -1.2684380046 * cl + 2.6097574011 * cm - 0.3413193965 * cs,
        -0.0041960863 * cl - 0.7034186147 * cm + 1.7076147010 * cs,
    )


def oklab_to_oklch(lab: tuple[float, float, float]) -> OKLCH:
    big_l, a, b = lab
    return (big_l, math.hypot(a, b), math.degrees(math.atan2(b, a)) % 360.0)


def rgb_to_oklch(rgb: RGB) -> OKLCH:
    return oklab_to_oklch(rgb_to_oklab(rgb))


def _oklch_to_linear(lch: OKLCH) -> tuple[float, float, float]:
    big_l, c, h = lch
    rad = math.radians(h)
    return _oklab_to_linear((big_l, c * math.cos(rad), c * math.sin(rad)))


def _in_gamut(lin: tuple[float, float, float], eps: float = 1e-4) -> bool:
    return all(-eps <= v <= 1.0 + eps for v in lin)


def oklch_to_rgb(lch: OKLCH) -> RGB:
    """sRGB for an OKLCH colour; chroma is reduced if it is outside the gamut."""
    big_l, c, h = lch
    big_l = max(0.0, min(1.0, big_l))
    if not _in_gamut(_oklch_to_linear((big_l, c, h))):
        lo, hi = 0.0, c
        for _ in range(24):
            mid = (lo + hi) / 2
            if _in_gamut(_oklch_to_linear((big_l, mid, h))):
                lo = mid
            else:
                hi = mid
        c = lo
    lin = _oklch_to_linear((big_l, c, h))
    r, g, b = (round(_from_linear(v) * 255) for v in lin)
    return (int(r), int(g), int(b))


def hue_distance(a: float, b: float) -> float:
    """Shortest distance between two hues in degrees (0–180)."""
    d = abs(a - b) % 360.0
    return min(d, 360.0 - d)


# —— extraction ——


def _median_cut(points: list[tuple[float, float, float]], boxes: int) -> list[list]:
    groups = [points]
    while len(groups) < boxes:
        best, best_score = -1, 0.0
        for i, g in enumerate(groups):
            if len(g) < 2:
                continue
            spread = max(max(p[k] for p in g) - min(p[k] for p in g) for k in range(3))
            score = spread * math.sqrt(len(g))
            if score > best_score:
                best, best_score = i, score
        if best < 0:
            break
        g = groups.pop(best)
        axis = max(range(3), key=lambda k: max(p[k] for p in g) - min(p[k] for p in g))
        g.sort(key=lambda p: p[axis])
        mid = len(g) // 2
        groups.extend([g[:mid], g[mid:]])
    return groups


def _kmeans(
    points: list[tuple[float, float, float]],
    centers: list[tuple[float, float, float]],
) -> tuple[list[tuple[float, float, float]], list[int]]:
    counts = [0] * len(centers)
    for _ in range(_KMEANS_PASSES):
        sums = [[0.0, 0.0, 0.0] for _ in centers]
        counts = [0] * len(centers)
        for p in points:
            j = min(
                range(len(centers)),
                key=lambda i, p=p: (
                    (p[0] - centers[i][0]) ** 2
                    + (p[1] - centers[i][1]) ** 2
                    + (p[2] - centers[i][2]) ** 2
                ),
            )
            counts[j] += 1
            for k in range(3):
                sums[j][k] += p[k]
        centers = [
            (s[0] / n, s[1] / n, s[2] / n) if n else centers[i]
            for i, (s, n) in enumerate(zip(sums, counts, strict=True))
        ]
    return centers, counts


def dominant_color(pixels: list[RGB]) -> OKLCH | None:
    """Most characteristic vivid colour of *pixels* as OKLCH, or None.

    None means "no usable colour" (greyscale or almost so, or empty input).
    """
    total = len(pixels)
    if total == 0:
        return None
    candidates: list[tuple[float, float, float]] = []
    for rgb in pixels:
        lab = rgb_to_oklab(rgb)
        if _MIN_L <= lab[0] <= _MAX_L and math.hypot(lab[1], lab[2]) >= _MIN_CHROMA:
            candidates.append(lab)
    if len(candidates) < max(1, total * _MIN_COLOURFUL_SHARE):
        return None

    groups = _median_cut(candidates, _BOXES)
    seeds = [
        (
            sum(p[0] for p in g) / len(g),
            sum(p[1] for p in g) / len(g),
            sum(p[2] for p in g) / len(g),
        )
        for g in groups
        if g
    ]
    centers, counts = _kmeans(candidates, seeds)

    best: OKLCH | None = None
    best_score = 0.0
    for center, count in zip(centers, counts, strict=True):
        share = count / total
        if share < _MIN_CLUSTER_SHARE:
            continue
        big_l, chroma, hue = oklab_to_oklch(center)
        if chroma < _MIN_CHROMA:
            continue
        score = share * chroma * (1.0 - 0.6 * abs(big_l - 0.65))
        if score > best_score:
            best, best_score = (big_l, chroma, hue), score
    return best


_SEEDS: OrderedDict[bytes, OKLCH | None] = OrderedDict()


def cover_color(image: ArtworkImage | bytes) -> OKLCH | None:
    """Characteristic colour of a cover (cached per cover), or None."""
    data = image.data if hasattr(image, 'data') else image
    if not data:
        return None
    key = hashlib.blake2b(data, digest_size=16).digest()
    if key in _SEEDS:
        _SEEDS.move_to_end(key)
        return _SEEDS[key]
    seed = dominant_color(_sample_pixels(data))
    _SEEDS[key] = seed
    while len(_SEEDS) > _CACHE_SIZE:
        _SEEDS.popitem(last=False)
    return seed


# —— fit to the style ——


def fit_progress_color(seed: OKLCH, *, dark: bool, background: RGB | None = None) -> RGB:
    """Seed colour with only its lightness moved to reach 3:1 on the trough.

    Light style darkens, dark style lightens; a seed that already passes is
    left untouched. Hue and chroma are kept (chroma shrinks only where the
    sRGB gamut requires it).
    """
    bg = background or PROGRESS_TROUGH_RGB[bool(dark)]
    big_l, chroma, hue = seed
    big_l = max(0.0, min(1.0, big_l))
    step = 0.004 if dark else -0.004
    for _ in range(260):
        rgb = oklch_to_rgb((big_l, chroma, hue))
        if contrast_ratio(rgb, bg) >= _FIT_CONTRAST:
            return rgb
        big_l += step
        if big_l < 0.0 or big_l > 1.0:
            break
    return (255, 255, 255) if dark else (0, 0, 0)


def _sample_pixels(data: bytes) -> list[tuple[int, int, int]]:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            im = im.convert('RGB')
            im.thumbnail((_SAMPLE_EDGE, _SAMPLE_EDGE))
            flat = getattr(im, 'get_flattened_data', None) or im.getdata
            return list(flat())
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
