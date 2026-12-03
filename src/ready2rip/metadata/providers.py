# SPDX-License-Identifier: GPL-3.0-or-later
"""Metadata providers: MusicBrainz."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from typing import Any

from ready2rip import config
from ready2rip.metadata.mb_credits import (
    credits_from_recording,
    credits_from_release,
    release_group_is_compilation,
    release_group_primary_type,
)
from ready2rip.metadata.mb_parse import _mb_primary_genre, _mb_style_genres
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.util import (
    drain_http_error,
    is_safe_http_url,
    normalize_release_date,
    read_limited,
)

log = logging.getLogger(__name__)

USER_AGENT = (
    f'{config.APPLICATION_NAME}/{config.APPLICATION_VERSION} '
    f'( https://github.com/gnostiko/ready2rip )'
)
MB_BASE = 'https://musicbrainz.org/ws/2'
# MusicBrainz asks for ≤1 request/second for anonymous clients.
_MB_MIN_INTERVAL = 1.1
_MB_LOCK = threading.Lock()
_MB_LAST_REQUEST = 0.0

# Release fetch: identity + recording/work credit graph (+media for tracks).
# Relation includes are valid on /release only — /discid rejects them (HTTP 400).
_MB_RELEASE_INC = (
    'artists+recordings+release-groups+labels'
    '+artist-credits+genres+tags+isrcs'
    '+recording-level-rels+work-level-rels+work-rels+artist-rels'
    '+release-rels'
)
_MB_RELEASE_INC_MEDIA = _MB_RELEASE_INC + '+media'
# DiscID lookup: do NOT pass +media (MB returns HTTP 400). Request
# recordings so nested media/tracks are populated; no *-rels here either
# (those are /release-only). Hydrate credits via get_release afterward.
_MB_DISCID_INC = 'artists+recordings+release-groups+labels+artist-credits+genres+tags+isrcs'


# MusicBrainz release UUID (with optional URL / release: prefix).
_MB_RELEASE_ID_RE = re.compile(
    r'(?:https?://(?:www\.)?musicbrainz\.org/release/)?'
    r'(?:release:)?'
    r'([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})',
    re.IGNORECASE,
)

# Re-exported for ``from ready2rip.metadata.providers import …``.
__all__ = [
    'MB_BASE',
    'USER_AGENT',
    'AlbumMetadata',
    'LookupCancelled',
    'MetadataProvider',
    'MusicBrainzProvider',
    'TrackMetadata',
    'fetch_album_from_musicbrainz_link',
    'lookup_metadata',
    'parse_musicbrainz_release_id',
]


class LookupCancelled(Exception):
    """Raised between requests when the caller cancelled the lookup."""


class MetadataProvider(ABC):
    @abstractmethod
    def lookup_by_discid(self, discid: str) -> list[AlbumMetadata]:
        """Return zero or more candidate albums for a MusicBrainz DiscID."""


class MusicBrainzProvider(MetadataProvider):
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

    def lookup_by_discid(self, discid: str) -> list[AlbumMetadata]:
        if not discid:
            return []
        self.last_error = None
        # DiscID rejects +media and *-rels (HTTP 400). recordings fills tracks;
        # get_release then loads composer/work relations.
        params = {'fmt': 'json', 'inc': _MB_DISCID_INC}
        url = f'{MB_BASE}/discid/{urllib.parse.quote(discid)}?{urllib.parse.urlencode(params)}'
        data = self._get_json(url)
        if not data:
            return []

        releases = data.get('releases') or []
        # When the discid is not in MB, API may return an empty list or error object.
        albums: list[AlbumMetadata] = []
        for release in releases:
            rid = release.get('id') if isinstance(release, dict) else None
            track_hint = 0
            if isinstance(release, dict):
                for medium in release.get('media') or []:
                    discs = medium.get('discs') or []
                    if any(d.get('id') == discid for d in discs if isinstance(d, dict)):
                        track_hint = len(medium.get('tracks') or [])
                        break
            if rid:
                full = self.get_release(
                    rid,
                    discid=discid,
                    preferred_track_count=track_hint,
                )
                if full is not None:
                    albums.append(full)
                    continue
            album = self._release_to_album(release, discid)
            if album is not None:
                albums.append(album)
        self._fill_missing_genres(albums)
        return albums

    def _fill_missing_genres(self, albums: list[AlbumMetadata]) -> None:
        """One release-group genres fetch per unique RG when nested data omitted it."""
        cache: dict[str, tuple[str, str]] = {}
        for album in albums:
            need_genre = not album.genre
            need_style = self.rich_credits and not album.style
            if (not need_genre and not need_style) or not album.musicbrainz_release_group_id:
                continue
            rg_id = album.musicbrainz_release_group_id
            if rg_id not in cache:
                cache[rg_id] = self.get_release_group_genres(rg_id)
            genre, style = cache[rg_id]
            if need_genre:
                album.genre = genre
            if need_style:
                album.style = style

    def search(self, artist: str, album_title: str, limit: int = 10) -> list[AlbumMetadata]:
        query_parts = []
        if artist:
            query_parts.append(f'artist:"{artist}"')
        if album_title:
            query_parts.append(f'release:"{album_title}"')
        if not query_parts:
            return []
        params = {
            'query': ' AND '.join(query_parts),
            'fmt': 'json',
            'limit': str(limit),
        }
        url = f'{MB_BASE}/release?{urllib.parse.urlencode(params)}'
        data = self._get_json(url)
        if not data:
            return []
        albums: list[AlbumMetadata] = []
        for release in data.get('releases') or []:
            # Search hits are shallow (no media/tracks). Only keep full fetches.
            rid = release.get('id')
            if not rid:
                continue
            full = self.get_release(rid)
            if full is not None:
                albums.append(full)
        return albums

    def get_release(
        self,
        release_id: str,
        *,
        discid: str = '',
        preferred_track_count: int = 0,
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
        global _MB_LAST_REQUEST
        with _MB_LOCK:
            now = time.monotonic()
            wait = _MB_MIN_INTERVAL - (now - _MB_LAST_REQUEST)
            if wait > 0:
                self._sleep(wait)
            self._check_cancelled()
            _MB_LAST_REQUEST = time.monotonic()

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
        if not is_safe_http_url(url):
            log.warning('Refusing non-http(s) metadata URL: %s', url)
            self.last_error = 'invalid MusicBrainz URL'
            return None

        last_err: str | None = None
        # Retry transient overload (503 / 429); MB is often briefly busy.
        for attempt in range(5):
            self._throttle()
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
                    final = response.geturl()
                    if final and not is_safe_http_url(final):
                        log.warning('Refusing metadata redirect to unsafe URL: %s', final)
                        self.last_error = 'unsafe MusicBrainz redirect'
                        return None
                    body = read_limited(response).decode('utf-8')
                    self.last_error = None
                    return json.loads(body)
            except urllib.error.HTTPError as exc:
                code = exc.code
                retry_after = exc.headers.get('Retry-After') if exc.headers else None
                detail = ''
                try:
                    raw = exc.read().decode('utf-8', errors='replace').strip()
                    if raw.startswith('{'):
                        err_obj = json.loads(raw)
                        detail = str(err_obj.get('error') or '').strip()
                    elif raw:
                        detail = raw.splitlines()[0][:160]
                except Exception:
                    drain_http_error(exc)
                    detail = ''
                else:
                    # Body already consumed; still clear any residual.
                    pass
                if code in (429, 503) and attempt + 1 < 5:
                    delay = _retry_delay_seconds(retry_after, attempt)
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
                last_err = f'HTTP {code}' + (f': {detail}' if detail else '')
                log.warning('MusicBrainz HTTP %s for %s (%s)', code, url, detail or 'no body')
                break
            except (
                urllib.error.URLError,
                TimeoutError,
                json.JSONDecodeError,
                OSError,
                ValueError,
            ) as exc:
                last_err = _short_network_error(exc)
                if attempt + 1 < 5 and _is_transient_network(exc):
                    delay = _retry_delay_seconds(None, attempt)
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
    ) -> AlbumMetadata | None:
        if not release:
            return None

        title = release.get('title') or ''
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
        for medium in media:
            discs = medium.get('discs') or []
            if any(d.get('id') == discid for d in discs if discid):
                chosen = medium
                medium_position = int(medium.get('position') or 1)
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
                tracks.append(
                    TrackMetadata(
                        number=number,
                        title=recording.get('title') or track.get('title') or '',
                        artist=_artist_credit(
                            track.get('artist-credit') or recording.get('artist-credit')
                        )
                        or artist,
                        musicbrainz_recording_id=recording.get('id') or '',
                        isrc=isrc,
                        length_ms=_length_ms(track.get('length') or recording.get('length')),
                        composer=str(credits.get('composer') or ''),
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
            discid=discid,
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


def _retry_delay_seconds(retry_after: str | None, attempt: int) -> float:
    if retry_after:
        try:
            return max(1.0, min(30.0, float(retry_after.strip())))
        except ValueError:
            pass
    return min(16.0, 1.0 * (2**attempt))


def _is_transient_network(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    text = str(exc).casefold()
    return any(
        s in text
        for s in (
            'timed out',
            'temporary failure',
            'network is unreachable',
            'connection reset',
            'broken pipe',
        )
    )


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
    from ready2rip.tags.artists import join_artists, normalize_artists

    if not credit:
        return ''
    if isinstance(credit, str):
        # Already a string — normalize if it used joinphrases/semicolons.
        if ';' in credit:
            return normalize_artists(credit)
        return credit.strip()
    names: list[str] = []
    for item in credit:
        if not isinstance(item, dict):
            continue
        name = item.get('name')
        if not name and isinstance(item.get('artist'), dict):
            name = item['artist'].get('name')
        if name:
            names.append(str(name).strip())
    return join_artists(names)


def _is_connection_refused(exc: Exception | None) -> bool:
    if exc is None:
        return False
    reason = getattr(exc, 'reason', exc)
    errno = getattr(reason, 'errno', None)
    if errno == 111:
        return True
    text = str(exc).casefold()
    return 'connection refused' in text or 'errno 111' in text


def parse_musicbrainz_release_id(text: str) -> str | None:
    """Extract a MusicBrainz *release* UUID from a URL or bare id.

    Accepts forms such as::

        https://musicbrainz.org/release/xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
        musicbrainz.org/release/xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx/…
        xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx

    Returns ``None`` for empty input, release-group links without a release
    UUID, or unrecognised text.
    """
    if not text or not str(text).strip():
        return None
    raw = str(text).strip()
    # Refuse release-group-only links (different entity).
    if re.search(r'musicbrainz\.org/release-group/', raw, re.I) and not re.search(
        r'musicbrainz\.org/release/[0-9a-f-]{36}', raw, re.I
    ):
        return None
    match = _MB_RELEASE_ID_RE.search(raw)
    if not match:
        return None
    return match.group(1).lower()


def fetch_album_from_musicbrainz_link(
    text: str,
    *,
    discid: str = '',
    preferred_track_count: int = 0,
    rich_credits: bool = True,
) -> AlbumMetadata | None:
    """Load one album from a MusicBrainz release URL or UUID.

    Raises:
        ValueError: when the text is not a valid release link/id.
    """
    release_id = parse_musicbrainz_release_id(text)
    if not release_id:
        raise ValueError(
            'Not a MusicBrainz release link. Use musicbrainz.org/release/… (not release-group).'
        )
    provider = MusicBrainzProvider(rich_credits=rich_credits)
    album = provider.get_release(
        release_id,
        discid=discid,
        preferred_track_count=preferred_track_count,
    )
    if album is None:
        raise ValueError(provider.last_error or 'Could not load that MusicBrainz release')
    if discid and not album.discid:
        album.discid = discid
    return album


def lookup_metadata(
    musicbrainz_discid: str | None,
    *,
    use_musicbrainz: bool = True,
    rich_credits: bool = True,
) -> tuple[list[AlbumMetadata], list[str]]:
    """Query MusicBrainz; return ``(candidates, provider_errors)``.

    Provider failures are collected so the UI can distinguish “no match”
    from “service busy / unreachable”.
    """
    results: list[AlbumMetadata] = []
    errors: list[str] = []
    seen_keys: set[str] = set()

    def _add(items: list[AlbumMetadata]) -> None:
        for album in items:
            key = (
                album.musicbrainz_release_id
                or f'{album.source}:{album.artist}:{album.title}:{len(album.tracks)}'
            )
            if key in seen_keys:
                continue
            seen_keys.add(key)
            results.append(album)

    if use_musicbrainz and musicbrainz_discid:
        try:
            mb = MusicBrainzProvider(rich_credits=rich_credits)
            _add(mb.lookup_by_discid(musicbrainz_discid))
            if not results and mb.last_error:
                errors.append(mb.last_error)
        except Exception as exc:
            log.exception('MusicBrainz lookup failed')
            errors.append(f'MusicBrainz: {exc}')

    return results, errors
