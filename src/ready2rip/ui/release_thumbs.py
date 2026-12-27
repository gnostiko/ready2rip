# SPDX-License-Identifier: GPL-3.0-or-later
"""Cover-art thumbnails for MusicBrainz release picker rows."""

from __future__ import annotations

import threading
from collections import deque

import gi

gi.require_version('Gtk', '4.0')

from gi.repository import GLib, Gtk

from ready2rip.i18n import _

THUMB_SIZE = 48
# Cover Art Archive thumbs; shared so reopening a picker does not refetch.
_THUMB_CACHE: dict[str, bytes | None] = {}
_THUMB_LOCK = threading.Lock()


def make_thumb_slot() -> tuple[Gtk.Box, Gtk.Box]:
    """Fixed 48×48 slot plus the inner frame that receives the cover."""
    thumb = Gtk.Image(
        icon_name='media-optical-cd-audio-symbolic',
        pixel_size=24,
        hexpand=True,
        halign=Gtk.Align.CENTER,
    )
    thumb.add_css_class('dimmed')
    slot = Gtk.Box(
        width_request=THUMB_SIZE,
        height_request=THUMB_SIZE,
        hexpand=False,
        valign=Gtk.Align.CENTER,
    )
    frame = Gtk.Box(
        width_request=THUMB_SIZE,
        height_request=THUMB_SIZE,
        hexpand=False,
        halign=Gtk.Align.CENTER,
        valign=Gtk.Align.CENTER,
        css_classes=['ready2rip-release-thumb'],
    )
    frame.set_overflow(Gtk.Overflow.HIDDEN)
    frame.append(thumb)
    slot.append(frame)
    return slot, frame


class CoverThumbLoader:
    """Fetch Cover Art Archive fronts on a daemon thread."""

    def __init__(self) -> None:
        self._closed = False
        self._lock = threading.Lock()
        self._queue: deque[tuple[str, Gtk.Widget]] = deque()
        self._thread: threading.Thread | None = None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._queue.clear()

    def queue(self, release_id: str, frame: Gtk.Box) -> None:
        if self._closed or not release_id:
            return
        with _THUMB_LOCK:
            cached = _THUMB_CACHE.get(release_id, ...)
        if cached is not ...:
            if cached:
                self._set_thumbnail(frame, cached)
            return
        with self._lock:
            if self._closed:
                return
            self._queue.append((release_id, frame))
            if self._thread is None or not self._thread.is_alive():
                thread = threading.Thread(
                    target=self._worker, daemon=True, name='ready2rip-release-thumbs'
                )
                self._thread = thread
                thread.start()

    def _worker(self) -> None:
        from ready2rip.artwork.fetch import CAA_RELEASE, ArtworkFetcher

        fetcher = ArtworkFetcher()
        fetcher.timeout = 10
        while not self._closed:
            with self._lock:
                if not self._queue:
                    self._thread = None
                    return
                release_id, frame = self._queue.popleft()
            with _THUMB_LOCK:
                known = release_id in _THUMB_CACHE
                data = _THUMB_CACHE.get(release_id)
            if not known:
                url = CAA_RELEASE.format(mbid=release_id) + '/front-250'
                image = fetcher._download_image(url, source='coverartarchive')
                data = image.data if image is not None else None
                with _THUMB_LOCK:
                    _THUMB_CACHE[release_id] = data
            if data:
                GLib.idle_add(self._set_thumbnail_idle, frame, data)

    def _set_thumbnail_idle(self, frame: Gtk.Box, data: bytes) -> bool:
        if not self._closed:
            self._set_thumbnail(frame, data)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _set_thumbnail(frame: Gtk.Box, data: bytes) -> None:
        from ready2rip.artwork.fetch import (
            ArtworkImage,
            cover_texture_from_artwork,
            logical_size_from_texture,
            logical_size_paintable,
            widget_scale_factor,
        )

        image = ArtworkImage(data, 'image/jpeg', 0, 0, 'coverartarchive')
        scale = widget_scale_factor(frame)
        texture = cover_texture_from_artwork(image, edge=THUMB_SIZE * scale)
        if texture is None:
            return
        width, height = logical_size_from_texture(texture, scale)
        frame.set_size_request(width, height)
        picture = Gtk.Picture(
            content_fit=Gtk.ContentFit.FILL,
            can_shrink=True,
            hexpand=True,
            vexpand=True,
        )
        picture.set_paintable(logical_size_paintable(texture, width, height))
        picture.update_property([Gtk.AccessibleProperty.LABEL], [_('Cover')])
        child = frame.get_first_child()
        if child is not None:
            frame.remove(child)
        frame.append(picture)
