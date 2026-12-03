# SPDX-License-Identifier: GPL-3.0-or-later
"""Album artwork download, quality ranking, and resize for embed."""

from __future__ import annotations

import io
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ready2rip.metadata.providers import USER_AGENT, AlbumMetadata
from ready2rip.util import drain_http_error, is_safe_http_url, read_limited

log = logging.getLogger(__name__)

CAA_RELEASE = 'https://coverartarchive.org/release/{mbid}'
ITUNES_SEARCH = 'https://itunes.apple.com/search'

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


class ArtworkFetcher:
    """Fetch cover art from enabled sources and pick the highest quality.

    Candidates (when enabled):
    1. iTunes (high-res URL rewrite)
    2. Cover Art Archive original (MusicBrainz release)
    3. Any direct cover_url already on the album record
    """

    def __init__(self, user_agent: str = USER_AGENT, timeout: float = 30.0) -> None:
        self.user_agent = user_agent
        self.timeout = timeout

    def fetch_best(
        self,
        album: AlbumMetadata,
        sources: ArtworkSourceOptions | None = None,
    ) -> ArtworkImage | None:
        """Query enabled sources and return the largest usable cover."""
        opts = sources or ArtworkSourceOptions()
        candidates: list[ArtworkImage] = []

        if opts.itunes:
            itunes = self.fetch_from_itunes(album.artist, album.title)
            if itunes is not None:
                candidates.append(itunes)

        if opts.cover_art_archive and album.musicbrainz_release_id:
            caa = self.fetch_from_cover_art_archive(album.musicbrainz_release_id)
            if caa is not None:
                candidates.append(caa)

        if album.cover_url and _looks_like_image_url(album.cover_url):
            direct = self._download_image(album.cover_url, source='direct')
            if direct is not None:
                candidates.append(direct)

        if not candidates:
            return None

        best = max(
            candidates,
            key=lambda img: (img.max_edge, img.width * img.height, len(img.data)),
        )
        if len(candidates) > 1:
            summary = ', '.join(c.label for c in candidates)
            log.info(
                'Selected highest-quality cover %s from %d candidate(s): %s',
                best.label,
                len(candidates),
                summary,
            )
        else:
            log.info('Selected cover %s', best.label)
        return best

    def load_from_file(self, path: str | Path) -> ArtworkImage | None:
        """Load cover art from a local image file."""
        from ready2rip.util import MAX_DOWNLOAD_BYTES

        file_path = Path(path)
        try:
            size = file_path.stat().st_size
            if size > MAX_DOWNLOAD_BYTES:
                log.warning('Artwork file too large (%s bytes): %s', size, file_path)
                return None
            data = file_path.read_bytes()
        except OSError as exc:
            log.warning('Could not read artwork file %s: %s', file_path, exc)
            return None
        if not data or len(data) < 32:
            return None
        mime = _guess_mime(data, '')
        if mime == 'application/octet-stream':
            suffix = file_path.suffix.casefold()
            mime = {
                '.jpg': 'image/jpeg',
                '.jpeg': 'image/jpeg',
                '.png': 'image/png',
                '.webp': 'image/webp',
                '.gif': 'image/gif',
            }.get(suffix, mime)
        width, height = image_size(data)
        if width <= 0 or height <= 0:
            return None
        return ArtworkImage(
            data=data,
            mime=mime,
            width=width,
            height=height,
            source='local',
            url=str(file_path),
        )

    def fetch_from_cover_art_archive(self, release_id: str) -> ArtworkImage | None:
        """Download the original front cover from Cover Art Archive."""
        if not release_id:
            return None

        meta_url = CAA_RELEASE.format(mbid=release_id)
        data = self._get_json(meta_url)
        if not data:
            return None

        images = data.get('images') or []
        front_images = [img for img in images if img.get('front')]
        pool = front_images or images
        if not pool:
            return None

        # Prefer approved front, then largest listed thumbnail as a hint,
        # but always download the full ``image`` URL (original).
        def rank(img: dict[str, Any]) -> tuple:
            thumbs = img.get('thumbnails') or {}
            # Parse largest numeric thumbnail key if present
            sizes = []
            for key in thumbs:
                if str(key).isdigit():
                    sizes.append(int(key))
            max_thumb = max(sizes) if sizes else 0
            return (
                1 if img.get('front') else 0,
                1 if img.get('approved', True) else 0,
                max_thumb,
            )

        pool_sorted = sorted(pool, key=rank, reverse=True)
        image_url = pool_sorted[0].get('image')
        if not image_url:
            # Fall back to largest thumbnail URL
            thumbs = pool_sorted[0].get('thumbnails') or {}
            for key in ('1200', 'large', '500', 'small'):
                if key in thumbs:
                    image_url = thumbs[key]
                    break
            if not image_url and thumbs:
                image_url = next(iter(thumbs.values()))
        if not image_url:
            return None

        return self._download_image(image_url, source='coverartarchive')

    def fetch_from_itunes(self, artist: str, album: str) -> ArtworkImage | None:
        """Search the iTunes catalog and download high-res artwork."""
        term = ' '.join(p for p in (artist, album) if p).strip()
        if not term:
            return None

        params = {
            'term': term,
            'entity': 'album',
            'limit': '8',
            'media': 'music',
        }
        url = f'{ITUNES_SEARCH}?{urllib.parse.urlencode(params)}'
        payload = self._get_json(url)
        if not payload:
            return None

        results = payload.get('results') or []
        if not results:
            return None

        match = _best_itunes_result(results, artist, album)
        if match is None:
            return None

        art_url = match.get('artworkUrl100') or match.get('artworkUrl60')
        if not art_url:
            return None

        # Request a very large size; Apple serves the maximum available.
        hires = itunes_hires_url(art_url, size=10000)
        image = self._download_image(hires, source='itunes')
        if image is None and hires != art_url:
            image = self._download_image(art_url, source='itunes')
        return image

    def resize(self, image: ArtworkImage, max_edge: int) -> ArtworkImage:
        """Scale longest edge to at most *max_edge* and encode baseline JPEG Q90.

        Always re-encodes (even when already small enough / already JPEG) so
        tag embeds never keep progressive, PNG, or high-quality source bytes.
        ``max_edge <= 0`` keeps original dimensions. Never returns *image*
        unchanged — failures raise ``ValueError``.
        """
        try:
            from PIL import Image
        except ImportError:
            return self._resize_gdk(image, max_edge)

        try:
            with Image.open(io.BytesIO(image.data)) as im:
                rgb = _pil_rgb(im)
                if max_edge > 0 and max(rgb.size) > max_edge:
                    rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
                width, height = rgb.size
                data = encode_jpeg_baseline(rgb)
        except Exception as exc:
            raise ValueError(f'Could not encode artwork as JPEG Q{JPEG_EMBED_QUALITY}') from exc
        label = f'embed-{max_edge}' if max_edge > 0 else 'embed'
        return ArtworkImage(
            data=data,
            mime='image/jpeg',
            width=width,
            height=height,
            source=f'{image.source}/{label}',
            url=image.url,
        )

    def _resize_gdk(self, image: ArtworkImage, max_edge: int) -> ArtworkImage:
        import gi

        gi.require_version('GdkPixbuf', '2.0')
        from gi.repository import GdkPixbuf, GLib

        loader = GdkPixbuf.PixbufLoader()
        try:
            loader.write(image.data)
            loader.close()
        except GLib.Error as exc:
            raise ValueError('Could not decode artwork for JPEG embed') from exc
        pixbuf = loader.get_pixbuf()
        if pixbuf is None:
            raise ValueError('Could not decode artwork for JPEG embed')

        w, h = pixbuf.get_width(), pixbuf.get_height()
        if max_edge > 0 and max(w, h) > max_edge:
            scale = max_edge / max(w, h)
            nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
            scaled = pixbuf.scale_simple(nw, nh, GdkPixbuf.InterpType.BILINEAR)
            if scaled is None:
                raise ValueError('Could not scale artwork for JPEG embed')
            pixbuf = scaled
            nw, nh = scaled.get_width(), scaled.get_height()
        else:
            nw, nh = w, h
        # GdkPixbuf JPEG export is baseline; pin quality to match Pillow path.
        ok, buf = pixbuf.save_to_bufferv('jpeg', ['quality'], [str(JPEG_EMBED_QUALITY)])
        if not ok or not buf:
            raise ValueError(f'Could not encode artwork as JPEG Q{JPEG_EMBED_QUALITY}')
        label = f'embed-{max_edge}' if max_edge > 0 else 'embed'
        return ArtworkImage(
            data=bytes(buf),
            mime='image/jpeg',
            width=nw,
            height=nh,
            source=f'{image.source}/{label}',
            url=image.url,
        )

    def _get_json(self, url: str) -> dict[str, Any] | None:
        if not is_safe_http_url(url):
            log.warning('Refusing non-http(s) JSON URL: %s', url)
            return None
        request = urllib.request.Request(
            url,
            headers={
                'User-Agent': self.user_agent,
                'Accept': 'application/json',
            },
            method='GET',
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                # Cover Art Archive may redirect; urlopen follows redirects.
                final = response.geturl()
                if final and not is_safe_http_url(final):
                    log.warning('Refusing JSON redirect to unsafe URL: %s', final)
                    return None
                body = read_limited(response).decode('utf-8', errors='replace')
                return json.loads(body)
        except urllib.error.HTTPError as exc:
            log.debug('HTTP %s for %s', exc.code, url)
            _close_http_error(exc)
            return None
        except (
            urllib.error.URLError,
            TimeoutError,
            json.JSONDecodeError,
            OSError,
            ValueError,
        ) as exc:
            log.warning('JSON fetch failed (%s): %s', url, exc)
            return None

    def _download_image(self, url: str, *, source: str) -> ArtworkImage | None:
        if not is_safe_http_url(url):
            log.warning('Refusing non-http(s) image URL: %s', url)
            return None
        request = urllib.request.Request(
            url,
            headers={
                'User-Agent': self.user_agent,
                'Accept': 'image/avif,image/webp,image/apng,image/*,*/*;q=0.8',
            },
            method='GET',
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                final_url = response.geturl()
                if final_url and not is_safe_http_url(final_url):
                    log.warning('Refusing image redirect to unsafe URL: %s', final_url)
                    return None
                data = read_limited(response)
                content_type = response.headers.get_content_type() or ''
        except urllib.error.HTTPError as exc:
            log.debug('Image HTTP %s for %s', exc.code, url)
            _close_http_error(exc)
            return None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            log.warning('Image download failed (%s): %s', url, exc)
            return None

        if not data or len(data) < 100:
            return None

        mime = _guess_mime(data, content_type)
        width, height = image_size(data)
        if width <= 0 or height <= 0:
            return None

        return ArtworkImage(
            data=data,
            mime=mime,
            width=width,
            height=height,
            source=source,
            url=final_url or url,
        )


def _close_http_error(exc: urllib.error.HTTPError) -> None:
    """Drain/close HTTPError to avoid ResourceWarning on CPython."""
    drain_http_error(exc)


def _pil_rgb(im):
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


def jpeg_as_baseline(
    image: ArtworkImage,
    *,
    quality: int = JPEG_EMBED_QUALITY,
) -> ArtworkImage:
    """Re-encode *image* to baseline JPEG at *quality* (no resize).

    Never returns *image* unchanged — used when tag embeds must be JPEG Q90
    regardless of source format or prior encode.
    """
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError('Pillow is required to encode JPEG artwork') from exc
    with Image.open(io.BytesIO(image.data)) as im:
        rgb = _pil_rgb(im)
        width, height = rgb.size
        data = encode_jpeg_baseline(rgb, quality=quality)
    return ArtworkImage(
        data=data,
        mime='image/jpeg',
        width=width,
        height=height,
        source=image.source,
        url=image.url,
    )


def itunes_hires_url(url: str, size: int = 10000) -> str:
    """Rewrite an iTunes artwork URL to request a large resolution.

    Apple serves the largest available size up to the requested dimension.
    """
    # Typical: .../100x100bb.jpg  or  .../100x100bb.webp
    rewritten = re.sub(
        r'/\d+x\d+([a-z]*)\.(jpg|jpeg|png|webp)',
        f'/{size}x{size}\\1.\\2',
        url,
        count=1,
        flags=re.IGNORECASE,
    )
    return rewritten


def _best_itunes_result(
    results: list[dict[str, Any]],
    artist: str,
    album: str,
) -> dict[str, Any] | None:
    if not results:
        return None

    artist_l = artist.casefold().strip()
    album_l = album.casefold().strip()

    def score(item: dict[str, Any]) -> tuple[int, int, int]:
        ia = (item.get('artistName') or '').casefold()
        ic = (item.get('collectionName') or '').casefold()
        if artist_l and artist_l == ia:
            artist_match = 2
        elif artist_l and (artist_l in ia or ia in artist_l):
            artist_match = 1
        else:
            artist_match = 0
        if album_l and album_l == ic:
            album_match = 2
        elif album_l and (album_l in ic or ic in album_l):
            album_match = 1
        else:
            album_match = 0
        return (artist_match + album_match, album_match, artist_match)

    # iTunes already filtered by the search term; take the best-scoring hit.
    return max(results, key=score)


def _looks_like_image_url(url: str) -> bool:
    """Reject API/JSON endpoints that are not direct image files."""
    lower = url.casefold().split('?', 1)[0]
    if lower.endswith(('.json', '/release', '/release/')):
        return False
    # CAA release listing is JSON, not an image.
    if 'coverartarchive.org/release/' in lower and not lower.endswith(
        ('.jpg', '.jpeg', '.png', '.webp', '.gif')
    ):
        # Allow /front and /front-500 style image redirects.
        if re.search(r'/front(-\d+)?$', lower):
            return True
        return bool(re.search(r'/\d+\.(jpg|jpeg|png|webp)$', lower))
    return True


def _guess_mime(data: bytes, content_type: str) -> str:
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
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            return im.size
    except Exception:
        pass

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
        pass
    return 0, 0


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
            pass

    pixbuf = pixbuf_from_artwork(image, display_max=display_max if display_max > 0 else 4096)
    if pixbuf is None:
        # Last try: raw decode without prior scale limit.
        if image.data:
            try:
                return Gdk.Texture.new_from_bytes(GLib.Bytes.new(image.data))
            except Exception:
                return None
        return None

    return _texture_from_pixbuf(pixbuf)


# Decoding and scaling a cover is by far the heaviest thing the window does
# while it is being resized, so both steps are cached: the decoded source once
# per image, and the finished square texture per (image, size).
_SOURCE_DECODE_MAX = 4096
_COVER_TEXTURE_CACHE_SIZE = 4
_source_cache: tuple[ArtworkImage, int, object] | None = None
_cover_texture_cache: OrderedDict[tuple[int, int, int], tuple[ArtworkImage, object]] = OrderedDict()


def clear_cover_caches() -> None:
    """Drop cached decodes and textures (tests, or after artwork is replaced)."""
    global _source_cache
    _source_cache = None
    _cover_texture_cache.clear()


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
    """Square, center-cropped texture at *edge*×*edge* for a fixed cover widget.

    Pre-sizing avoids ``Gtk.Picture`` expanding to the image's natural size.
    Pass *edge* in **device pixels** (logical size × scale factor) for sharp
    HiDPI output. Results are cached per image and size.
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

    pixbuf = _decoded_source(image)
    if pixbuf is None:
        return texture_from_artwork(image, display_max=edge)

    w, h = pixbuf.get_width(), pixbuf.get_height()
    if w <= 0 or h <= 0:
        return None

    # Scale so the shorter side becomes *edge* (cover / crop-to-fill).
    scale = max(edge / w, edge / h)
    nw = max(edge, round(w * scale))
    nh = max(edge, round(h * scale))
    # HYPER is slower but much cleaner than BILINEAR for downscales.
    interp = GdkPixbuf.InterpType.HYPER
    scaled = pixbuf.scale_simple(nw, nh, interp)
    if scaled is None:
        return None

    x = max(0, (scaled.get_width() - edge) // 2)
    y = max(0, (scaled.get_height() - edge) // 2)
    # new_subpixbuf shares pixels; copy so the texture owns stable data.
    cropped = scaled.new_subpixbuf(x, y, edge, edge)
    if cropped is None:
        return _texture_from_pixbuf(scaled)
    try:
        cropped = cropped.copy()
    except Exception:
        pass
    return _texture_from_pixbuf(cropped)


_LOGICAL_PAINTABLE_CLASS = None


def logical_size_paintable(texture, edge: int):
    """Wrap a HiDPI *texture* so its intrinsic size is *edge* logical px.

    ``Gdk.Texture`` reports its pixel size as its intrinsic size, so a cover
    texture built at ``edge × scale_factor`` made ``Gtk.Picture`` ask for twice
    the width at 125 %/200 % scaling. The Artwork column then grew wider than
    the cover, leaving a gap before the Album list. Drawing still uses every
    texture pixel, so the cover stays sharp.
    """
    global _LOGICAL_PAINTABLE_CLASS
    if _LOGICAL_PAINTABLE_CLASS is None:
        import gi

        gi.require_version('Gdk', '4.0')
        from gi.repository import Gdk, GObject

        class _LogicalSizePaintable(GObject.Object, Gdk.Paintable):
            __gtype_name__ = 'Ready2RipLogicalSizePaintable'

            def __init__(self, tex, size: int) -> None:
                super().__init__()
                self._texture = tex
                self._edge = max(1, int(size))

            @property
            def texture(self):
                return self._texture

            def do_get_intrinsic_width(self) -> int:
                return self._edge

            def do_get_intrinsic_height(self) -> int:
                return self._edge

            def do_get_intrinsic_aspect_ratio(self) -> float:
                return 1.0

            def do_get_flags(self):
                # Static size and contents (GDK_PAINTABLE_STATIC_*).
                return Gdk.PaintableFlags.SIZE | Gdk.PaintableFlags.CONTENTS

            def do_snapshot(self, snapshot, width: float, height: float) -> None:
                self._texture.snapshot(snapshot, width, height)

        _LOGICAL_PAINTABLE_CLASS = _LogicalSizePaintable
    return _LOGICAL_PAINTABLE_CLASS(texture, edge)


def blank_cover_texture(edge: int, *, scale: int = 1):
    """Transparent *edge*×*edge* (× scale) texture to hold the cover slot size.

    An empty ``Gtk.Picture`` collapses without a paintable; this keeps the
    placeholder frame the same size as real artwork.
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


def apply_artwork_to_picture(picture_widget, image: ArtworkImage, *, edge: int = 240) -> bool:
    """Show *image* full-bleed on a fixed-size ``Gtk.Picture`` cover.

    *edge* is the logical CSS-pixel size of the cover widget. The texture is
    built at ``edge × scale_factor`` so HiDPI displays stay sharp.
    """
    scale = 1
    try:
        scale = max(1, int(picture_widget.get_scale_factor()))
    except Exception:
        pass
    texture = cover_texture_from_artwork(image, edge=max(1, int(edge) * scale))
    if texture is None:
        return False
    # Report the logical edge, not the HiDPI pixel size, as the natural size.
    picture_widget.set_paintable(logical_size_paintable(texture, int(edge)))
    # Already cropped square — avoid another soft COVER resample.
    try:
        from gi.repository import Gtk

        picture_widget.set_content_fit(Gtk.ContentFit.FILL)
    except Exception:
        pass
    return True


def rescale_cover_paintable(picture_widget, edge: int) -> bool:
    """Re-report the current cover at *edge* logical px without rebuilding it.

    Used while the window is being resized: the existing texture is simply
    drawn at the new size by the GPU, and a crisp one is built once resizing
    settles. Returns False when the picture has no cover paintable to reuse.
    """
    current = picture_widget.get_paintable()
    texture = getattr(current, 'texture', None)
    if texture is None:
        return False
    picture_widget.set_paintable(logical_size_paintable(texture, int(edge)))
    return True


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
