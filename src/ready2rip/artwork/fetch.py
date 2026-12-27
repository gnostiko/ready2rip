# SPDX-License-Identifier: GPL-3.0-or-later
"""Album artwork download, quality ranking, and resize for embed.

Public imports remain stable: callers may keep using
``from ready2rip.artwork.fetch import …`` for image ops and GTK display helpers.
"""

from __future__ import annotations

import io
import json
import logging
import re
import urllib.parse
from pathlib import Path
from typing import Any

from ready2rip.artwork.display import (
    apply_artwork_to_picture,
    blank_cover_texture,
    clear_cover_caches,
    cover_texture_from_artwork,
    logical_size_from_texture,
    logical_size_paintable,
    pixbuf_from_artwork,
    rescale_cover_paintable,
    texture_from_artwork,
    widget_scale_factor,
)
from ready2rip.artwork.image_ops import (
    JPEG_EMBED_QUALITY,
    ArtworkImage,
    ArtworkSourceOptions,
    encode_jpeg_baseline,
    guess_mime,
    image_size,
    pil_rgb,
)
from ready2rip.http_util import USER_AGENT, HttpFetchError, http_get_bytes
from ready2rip.metadata.models import AlbumMetadata
from ready2rip.util import MAX_DOWNLOAD_BYTES

log = logging.getLogger(__name__)

CAA_RELEASE = 'https://coverartarchive.org/release/{mbid}'
ITUNES_SEARCH = 'https://itunes.apple.com/search'

__all__ = [
    'CAA_RELEASE',
    'ITUNES_SEARCH',
    'JPEG_EMBED_QUALITY',
    'ArtworkFetcher',
    'ArtworkImage',
    'ArtworkSourceOptions',
    'apply_artwork_to_picture',
    'blank_cover_texture',
    'clear_cover_caches',
    'cover_texture_from_artwork',
    'encode_jpeg_baseline',
    'image_size',
    'itunes_hires_url',
    'logical_size_from_texture',
    'logical_size_paintable',
    'pixbuf_from_artwork',
    'rescale_cover_paintable',
    'texture_from_artwork',
    'widget_scale_factor',
]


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
        mime = guess_mime(data, '')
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

        # Request a very large size; the iTunes Search API serves the maximum available.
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
                rgb = pil_rgb(im)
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
        try:
            resp = http_get_bytes(
                url,
                user_agent=self.user_agent,
                timeout=self.timeout,
                accept='application/json',
            )
            return json.loads(resp.body.decode('utf-8', errors='replace'))
        except HttpFetchError as exc:
            if 'refused unsafe' in str(exc):
                log.warning('Refusing non-http(s) JSON URL: %s', url)
            elif exc.status is not None:
                log.debug('HTTP %s for %s', exc.status, url)
            else:
                log.warning('JSON fetch failed (%s): %s', url, exc)
            return None
        except (json.JSONDecodeError, OSError, ValueError) as exc:
            log.warning('JSON fetch failed (%s): %s', url, exc)
            return None

    def _download_image(self, url: str, *, source: str) -> ArtworkImage | None:
        try:
            resp = http_get_bytes(
                url,
                user_agent=self.user_agent,
                timeout=self.timeout,
                accept='image/avif,image/webp,image/apng,image/*,*/*;q=0.8',
            )
        except HttpFetchError as exc:
            if 'refused unsafe' in str(exc):
                log.warning('Refusing non-http(s) image URL: %s', url)
            elif exc.status is not None:
                log.debug('Image HTTP %s for %s', exc.status, url)
            else:
                log.warning('Image download failed (%s): %s', url, exc)
            return None
        except (OSError, ValueError) as exc:
            log.warning('Image download failed (%s): %s', url, exc)
            return None

        data = resp.body
        final_url = resp.final_url
        content_type = resp.content_type
        if not data or len(data) < 100:
            return None

        mime = guess_mime(data, content_type)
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


def itunes_hires_url(url: str, size: int = 10000) -> str:
    """Rewrite an iTunes artwork URL to request a large resolution.

    The iTunes Search API serves the largest available size up to the requested dimension.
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
