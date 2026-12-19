# SPDX-License-Identifier: GPL-3.0-or-later
"""Non-GTK image helpers for artwork (size, MIME, JPEG encode)."""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass

log = logging.getLogger(__name__)

# Tag embeds only: baseline (not progressive) JPEG at a fixed quality.
# Folder cover.jpg/png keeps the original downloaded bytes (full size, no re-encode).
# Progressive JPEGs break some car/DAP tag parsers; Q90 is the library sweet spot.
JPEG_EMBED_QUALITY = 90


@dataclass
class ArtworkImage:
    """In-memory cover image (full download quality unless resized)."""

    data: bytes
    mime: str
    width: int
    height: int
    source: str
    url: str = ''

    @property
    def max_edge(self) -> int:
        return max(self.width, self.height)

    @property
    def label(self) -> str:
        return f'{self.width}×{self.height} · {self.source}'


@dataclass
class ArtworkSourceOptions:
    """Which online cover sources may be queried."""

    itunes: bool = True
    cover_art_archive: bool = True

    @property
    def any_enabled(self) -> bool:
        return self.itunes or self.cover_art_archive


def pil_rgb(im):
    """Flatten/convert a Pillow image to RGB for JPEG encode."""
    from PIL import Image

    if im.mode in ('RGBA', 'LA', 'P'):
        rgba = im.convert('RGBA')
        background = Image.new('RGB', rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[-1])
        return background
    if im.mode != 'RGB':
        return im.convert('RGB')
    return im.copy()


def encode_jpeg_baseline(im, *, quality: int = JPEG_EMBED_QUALITY) -> bytes:
    """Encode *im* as a baseline (non-progressive) JPEG at *quality*."""
    buf = io.BytesIO()
    im.save(
        buf,
        format='JPEG',
        quality=int(quality),
        optimize=True,
        progressive=False,
        subsampling='4:2:0',
    )
    return buf.getvalue()


def guess_mime(data: bytes, content_type: str) -> str:
    """Guess an image MIME type from magic bytes, then Content-Type."""
    if data[:3] == b'\xff\xd8\xff':
        return 'image/jpeg'
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return 'image/png'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    if data[:6] in (b'GIF87a', b'GIF89a'):
        return 'image/gif'
    if content_type.startswith('image/'):
        return content_type.split(';')[0].strip()
    return 'application/octet-stream'


def image_size(data: bytes) -> tuple[int, int]:
    """Return ``(width, height)`` for encoded image bytes, or ``(0, 0)``."""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            return im.size
    except Exception:
        log.debug('Pillow could not read image size', exc_info=True)

    try:
        import gi

        gi.require_version('GdkPixbuf', '2.0')
        from gi.repository import GdkPixbuf

        loader = GdkPixbuf.PixbufLoader()
        loader.write(data)
        loader.close()
        pixbuf = loader.get_pixbuf()
        if pixbuf:
            return pixbuf.get_width(), pixbuf.get_height()
    except Exception:
        log.debug('GdkPixbuf could not read image size', exc_info=True)
    return 0, 0
