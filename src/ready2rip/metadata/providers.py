# SPDX-License-Identifier: GPL-3.0-or-later
"""Metadata providers: MusicBrainz."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.parse
from typing import Any

from ready2rip.http_util import (
    USER_AGENT,
    HttpFetchError,
    RateLimiter,
    http_get_bytes,
    is_transient_network,
    retry_delay_seconds,
)
from ready2rip.metadata.mb_credits import (
    credits_from_recording,
    credits_from_release,
    release_group_is_compilation,
    release_group_primary_type,
)
from ready2rip.metadata.mb_parse import _mb_primary_genre, _mb_style_genres
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.tags.artists import join_artists, normalize_artists
from ready2rip.util import normalize_release_date

log = logging.getLogger(__name__)

MB_BASE = 'https://musicbrainz.org/ws/2'
# MusicBrainz asks for ≤1 request/second for anonymous clients.
_MB_MIN_INTERVAL = 1.1
_MB_RATE = RateLimiter(_MB_MIN_INTERVAL)

# Release fetch: identity + recording/work credit graph (+media for tracks).
# Relation includes are valid on /release only — /discid rejects them (HTTP 400).
_MB_RELEASE_INC = (
    'artists+recordings+release-groups+labels'
    '+artist-credits+genres+tags+isrcs'
    '+recording-level-rels+work-level-rels+work-rels+artist-rels'
    '+release-rels'
)
_MB_RELEASE_INC_MEDIA = _MB_RELEASE_INC + '+media'

# Re-exported for ``from ready2rip.metadata.providers import …``.
__all__ = [
    'MB_BASE',
    'USER_AGENT',
    'AlbumMetadata',
    'LookupCancelled',
    'MusicBrainzProvider',
    'TrackMetadata',
]


class LookupCancelled(Exception):
    """Raised between requests when the caller cancelled the lookup."""


class MusicBrainzProvider:
    """MusicBrainz Web Service v2 (JSON)."""

    def __init__(
        self,
        user_agent: str = USER_AGENT,
        timeout: float = 20.0,
        *,
        rich_credits: bool = True,
    ) -> None:
        self.user_agent = user_agent
        self.timeout = timeout
        self.rich_credits = bool(rich_credits)
        self.last_error: str | None = None
        # Set by ReleaseSearchClient; checked while waiting for the rate limit.
        self.cancel_event: threading.Event | None = None

    def get_release(
        self,
        release_id: str,
        *,
        discid: str = '',
        preferred_track_count: int = 0,
        preferred_medium_position: int = 0,
    ) -> AlbumMetadata | None:
        params = {'fmt': 'json', 'inc': _MB_RELEASE_INC_MEDIA}
        url = f'{MB_BASE}/release/{urllib.parse.quote(release_id)}?{urllib.parse.urlencode(params)}'
        data = self._get_json(url)
        if not data:
            return None
        album = self._release_to_album(
            data,
            discid=discid,
            preferred_track_count=preferred_track_count,
            preferred_medium_position=preferred_medium_position,
        )
        # Nested release-group payloads sometimes omit genres; one extra call.
        if album is not None and album.musicbrainz_release_group_id:
            need_genre = not album.genre
            need_style = self.rich_credits and not album.style
            if need_genre or need_style:
                genre, style = self.get_release_group_genres(album.musicbrainz_release_group_id)
                if need_genre:
                    album.genre = genre
                if need_style:
                    album.style = style
        return album

    def get_release_group_genres(self, release_group_id: str) -> tuple[str, str]:
        """Return ``(primary_genre, style)`` for a release-group."""
        if not release_group_id:
            return '', ''
        params = {'fmt': 'json', 'inc': 'genres+tags'}
        url = (
            f'{MB_BASE}/release-group/{urllib.parse.quote(release_group_id)}'
            f'?{urllib.parse.urlencode(params)}'
        )
        data = self._get_json(url)
        if not data:
            return '', ''
        return _mb_primary_genre(data), _mb_style_genres(data)

    def _throttle(self) -> None:
        """Respect MusicBrainz anonymous rate limit (≈1 req/s)."""
        _MB_RATE.wait(sleep=self._sleep, check_cancel=self._check_cancelled)

    def _check_cancelled(self) -> None:
        event = self.cancel_event
        if event is not None and event.is_set():
            raise LookupCancelled

    def _sleep(self, seconds: float) -> None:
        """Sleep, waking early (and raising) when the lookup is cancelled."""
        event = self.cancel_event
        if event is None:
            time.sleep(seconds)
            return
        if event.wait(seconds):
            raise LookupCancelled

    def _get_json(self, url: str) -> dict[str, Any] | None:
        last_err: str | None = None
        # Retry transient overload (503 / 429); MB is often briefly busy.
        for attempt in range(5):
            try:
                resp = http_get_bytes(
                    url,
                    user_agent=self.user_agent,
                    timeout=self.timeout,
                    accept='application/json',
                    rate_limiter=_MB_RATE,
                    sleep=self._sleep,
                    check_cancel=self._check_cancelled,
                )
                self.last_error = None
                return json.loads(resp.body.decode('utf-8'))
            except LookupCancelled:
                raise
            except json.JSONDecodeError as exc:
                last_err = str(exc)
                log.warning('MusicBrainz request failed: %s', exc)
                break
            except HttpFetchError as exc:
                if 'refused unsafe URL' in str(exc):
                    log.warning('Refusing non-http(s) metadata URL: %s', url)
                    self.last_error = 'invalid MusicBrainz URL'
                    return None
                if 'refused unsafe redirect' in str(exc):
                    log.warning('Refusing metadata redirect to unsafe URL')
                    self.last_error = 'unsafe MusicBrainz redirect'
                    return None
                code = exc.status
                if code in (429, 503) and attempt + 1 < 5:
                    delay = retry_delay_seconds(exc.retry_after, attempt)
                    log.warning(
                        'MusicBrainz HTTP %s — retry %s/%s in %.1fs',
                        code,
                        attempt + 1,
                        4,
                        delay,
                    )
                    self._sleep(delay)
                    last_err = f'HTTP {code} (service busy)'
                    continue
                if code is None and attempt + 1 < 5 and is_transient_network(exc):
                    last_err = _short_network_error(exc)
                    delay = retry_delay_seconds(None, attempt)
                    log.warning(
                        'MusicBrainz %s — retry %s/%s in %.1fs',
                        last_err,
                        attempt + 1,
                        4,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                if code is not None:
                    last_err = f'HTTP {code}' + (f': {exc.detail}' if exc.detail else '')
                    log.warning(
                        'MusicBrainz HTTP %s for %s (%s)',
                        code,
                        url,
                        exc.detail or 'no body',
                    )
                else:
                    last_err = _short_network_error(exc)
                    log.warning('MusicBrainz request failed: %s', exc)
                break
            except (OSError, ValueError, UnicodeDecodeError) as exc:
                last_err = _short_network_error(exc)
                if attempt + 1 < 5 and is_transient_network(exc):
                    delay = retry_delay_seconds(None, attempt)
                    log.warning(
                        'MusicBrainz %s — retry %s/%s in %.1fs',
                        last_err,
                        attempt + 1,
                        4,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                log.warning('MusicBrainz request failed: %s', exc)
                break

        self.last_error = f'MusicBrainz: {last_err}' if last_err else 'MusicBrainz failed'
        return None

    def _release_to_album(
        self,
        release: dict[str, Any],
        discid: str,
        *,
        preferred_track_count: int = 0,
        preferred_medium_position: int = 0,
    ) -> AlbumMetadata | None:
        if not release:
            return None

        title = release.get('title') or ''
        album_credit = _credit_parts(release.get('artist-credit'))
        artist = _artist_credit(release.get('artist-credit'))
        artist_id = _first_artist_id(release.get('artist-credit'))
        barcode = release.get('barcode') or ''
        country = release.get('country') or ''
        status = release.get('status') or ''
        disambiguation = release.get('disambiguation') or ''
        release_id = release.get('id') or ''

        rg = release.get('release-group') or {}
        rg_id = rg.get('id') or ''
        # Genres live mainly on the release-group; fall back to release (+ tags).
        genre = _mb_primary_genre(rg) or _mb_primary_genre(release)
        style = ''
        if self.rich_credits:
            style = _mb_style_genres(rg) or _mb_style_genres(release)
        # Prefer the most complete of release date vs RG first-release-date
        # (YYYY / YYYY-MM / YYYY-MM-DD).
        date = normalize_release_date(
            release.get('date') or '',
            rg.get('first-release-date') or '',
        )
        release_credits = credits_from_release(release, rich=self.rich_credits)

        label = ''
        catalog = ''
        label_info = release.get('label-info') or []
        if label_info:
            first = label_info[0] or {}
            catalog = first.get('catalog-number') or ''
            lab = first.get('label') or {}
            label = lab.get('name') or ''

        tracks: list[TrackMetadata] = []
        media = release.get('media') or []
        medium_position = 1
        # Prefer medium with this discid, else matching track count, else first.
        chosen = None
        disc_listed = ''
        for medium in media:
            discs = medium.get('discs') or []
            if any(d.get('id') == discid for d in discs if discid):
                chosen = medium
                medium_position = int(medium.get('position') or 1)
                disc_listed = discid
                break
        if chosen is None and preferred_medium_position > 0 and media:
            for medium in media:
                if int(medium.get('position') or 0) != int(preferred_medium_position):
                    continue
                n = len(medium.get('tracks') or [])
                if preferred_track_count > 0 and n != preferred_track_count:
                    break
                chosen = medium
                medium_position = int(medium.get('position') or preferred_medium_position)
                break
        if chosen is None and preferred_track_count > 0 and media:
            for medium in media:
                n = len(medium.get('tracks') or [])
                if n == preferred_track_count:
                    chosen = medium
                    medium_position = int(medium.get('position') or 1)
                    break
        if chosen is None and media:
            chosen = media[0]
            medium_position = int(chosen.get('position') or 1)

        if chosen is not None:
            for track in chosen.get('tracks') or []:
                recording = track.get('recording') or {}
                number_raw = track.get('number') or track.get('position') or '0'
                try:
                    number = int(re.sub(r'\D', '', str(number_raw)) or track.get('position') or 0)
                except (TypeError, ValueError):
                    number = int(track.get('position') or 0)
                isrcs = recording.get('isrcs') or []
                isrc = ''
                if isinstance(isrcs, list) and isrcs:
                    raw = str(isrcs[0] or '').strip().upper()
                    cleaned = ''.join(ch for ch in raw if ch.isalnum())
                    if len(cleaned) == 12:
                        isrc = cleaned
                credits = credits_from_recording(recording, rich=self.rich_credits)
                track_credit = _credit_parts(
                    track.get('artist-credit') or recording.get('artist-credit')
                )
                tracks.append(
                    TrackMetadata(
                        number=number,
                        title=recording.get('title') or track.get('title') or '',
                        artist=_credit_names(track_credit) or artist,
                        musicbrainz_recording_id=recording.get('id') or '',
                        musicbrainz_track_id=track.get('id') or '',
                        artist_sort=_credit_sort_names(track_credit),
                        musicbrainz_artist_ids=_credit_ids(track_credit),
                        isrc=isrc,
                        length_ms=_length_ms(track.get('length') or recording.get('length')),
                        composer=str(credits.get('composer') or ''),
                        composer_sort=str(credits.get('composersort') or ''),
                        lyricist=str(credits.get('lyricist') or ''),
                        conductor=str(credits.get('conductor') or ''),
                        work=str(credits.get('work') or ''),
                        movement=str(credits.get('movement') or ''),
                        movementnumber=int(credits.get('movementnumber') or 0),
                        movementtotal=int(credits.get('movementtotal') or 0),
                        showmovement=bool(credits.get('showmovement')),
                        producer=str(credits.get('producer') or ''),
                        engineer=str(credits.get('engineer') or ''),
                        mixer=str(credits.get('mixer') or ''),
                        performer=str(credits.get('performer') or ''),
                        ensemble=str(credits.get('ensemble') or ''),
                        orchestra=str(credits.get('orchestra') or ''),
                    )
                )

        # cover_url left empty: ArtworkFetcher uses musicbrainz_release_id +
        # Cover Art Archive JSON to download the original front image.

        # Only the MB secondary-type flag is sticky on the model; VA album
        # artists are detected at tag time so editing away from VA clears cpil.
        compilation = release_group_is_compilation(rg)

        return AlbumMetadata(
            title=title,
            artist=artist,
            date=date,
            genre=genre,
            style=style,
            barcode=barcode,
            label=label,
            catalog_number=catalog,
            musicbrainz_release_id=release_id,
            musicbrainz_release_group_id=rg_id,
            discid=disc_listed,
            tracks=tracks,
            cover_url='',
            source='musicbrainz',
            country=country,
            status=status,
            disambiguation=disambiguation,
            medium_count=len(media) if media else 1,
            medium_position=medium_position,
            compilation=compilation,
            musicbrainz_album_artist_id=artist_id,
            artist_sort=_credit_sort_names(album_credit),
            musicbrainz_album_artist_ids=_credit_ids(album_credit),
            original_date=normalize_release_date(rg.get('first-release-date') or ''),
            media=str((chosen or {}).get('format') or '').strip(),
            release_group_primary_type=release_group_primary_type(rg),
            producer=str(release_credits.get('producer') or ''),
            engineer=str(release_credits.get('engineer') or ''),
            mixer=str(release_credits.get('mixer') or ''),
            ensemble=str(release_credits.get('ensemble') or ''),
            orchestra=str(release_credits.get('orchestra') or ''),
        )


def _length_ms(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _short_network_error(exc: BaseException) -> str:
    if isinstance(exc, Exception) and _is_connection_refused(exc):
        return 'connection refused (server unreachable)'
    reason = getattr(exc, 'reason', None)
    if isinstance(reason, BaseException) and getattr(reason, 'errno', None) == 111:
        return 'connection refused (server unreachable)'
    if reason is not None:
        return str(reason)
    return str(exc)


def _first_artist_id(credit: Any) -> str:
    """MusicBrainz id of the first artist in an artist-credit (or '')."""
    if not credit or isinstance(credit, str):
        return ''
    for item in credit:
        artist = item.get('artist') if isinstance(item, dict) else None
        if isinstance(artist, dict) and artist.get('id'):
            return str(artist['id']).strip()
    return ''


def _artist_credit(credit: Any) -> str:
    """Build a multi-artist string from MusicBrainz artist-credit.

    Names are joined with ``; `` so tags stay multi-value. Join phrases from
    the credit (for example `` feat. ``) are not kept in the stored string.
    """
    if not credit:
        return ''
    if isinstance(credit, str):
        # Already a string — normalize if it used joinphrases/semicolons.
        if ';' in credit:
            return normalize_artists(credit)
        return credit.strip()
    return _credit_names(_credit_parts(credit))


def _credit_parts(credit: Any) -> list[tuple[str, str, str]]:
    """``(name, sort name, MusicBrainz id)`` for each artist in an artist-credit."""
    if not credit or isinstance(credit, str):
        return []
    parts: list[tuple[str, str, str]] = []
    for item in credit:
        if not isinstance(item, dict):
            continue
        raw_artist = item.get('artist')
        artist = raw_artist if isinstance(raw_artist, dict) else {}
        name = str(item.get('name') or artist.get('name') or '').strip()
        if not name:
            continue
        parts.append(
            (
                name,
                str(artist.get('sort-name') or '').strip(),
                str(artist.get('id') or '').strip(),
            )
        )
    return parts


def _credit_names(parts: list[tuple[str, str, str]]) -> str:
    return join_artists([name for name, _sort, _id in parts])


def _credit_sort_names(parts: list[tuple[str, str, str]]) -> str:
    """Sort names in credit order (the name stands in for a missing sort name)."""
    if not any(sort for _name, sort, _id in parts):
        return ''
    return join_artists([sort or name for name, sort, _id in parts])


def _credit_ids(parts: list[tuple[str, str, str]]) -> str:
    return join_artists([artist_id for _name, _sort, artist_id in parts if artist_id])


def _is_connection_refused(exc: Exception | None) -> bool:
    if exc is None:
        return False
    reason = getattr(exc, 'reason', exc)
    errno = getattr(reason, 'errno', None)
    if errno == 111:
        return True
    text = str(exc).casefold()
    return 'connection refused' in text or 'errno 111' in text
