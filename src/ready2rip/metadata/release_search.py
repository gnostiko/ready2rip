# SPDX-License-Identifier: GPL-3.0-or-later
"""Find Release: query parsing, MusicBrainz search/disc lookup, ranking (no GTK).

Lookup order follows MusicBrainz guidance for CD rippers
(https://musicbrainz.org/doc/MusicBrainz_API):

1. ``/discid/<id>?toc=…&cdstubs=no`` – exact Disc ID, or a fuzzy TOC match
   when the Disc ID is unknown.
2. ``/discid/<id>`` (CD stubs allowed) – only when (1) found nothing.
3. ``/release?query=…`` – text, barcode or catalogue-number search.

Every request goes through :class:`MusicBrainzProvider`, which sends the app
User-Agent and keeps to 1 request/second. Search hits are shallow; a release
is fetched in full (credits, genres) only when it is chosen or hydrated.
"""

from __future__ import annotations

import enum
import re
import threading
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from ready2rip.i18n import _, ngettext
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.metadata.providers import (
    MB_BASE,
    LookupCancelled,
    MusicBrainzProvider,
    _artist_credit,
)
from ready2rip.util import normalize_release_date

_UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
_RELEASE_URL_RE = re.compile(rf'musicbrainz\.org/release/({_UUID})', re.I)
_RG_URL_RE = re.compile(rf'musicbrainz\.org/release-group/({_UUID})', re.I)
_BARE_UUID_RE = re.compile(rf'^(?:release:)?({_UUID})$', re.I)
_CATNO_PREFIX_RE = re.compile(r'^(?:cat(?:no)?|catalog)\s*[:#]\s*(.+)$', re.I)
_BARCODE_PREFIX_RE = re.compile(r'^(?:barcode|upc|ean)\s*[:#]\s*(.+)$', re.I)
# "Artist – Album", "Artist - Album", "Artist — Album"
_ARTIST_TITLE_SEP_RE = re.compile(r'\s+[-–—]\s+')
_LUCENE_SPECIAL_RE = re.compile(r'([+\-!(){}\[\]^"~*?:\\/]|&&|\|\|)')

# Per-track tolerance for "lengths match" (seconds). Pressings differ by a
# few frames; anything beyond ~3 s is a different master or track split.
LENGTH_TOLERANCE_S = 3.0
SEARCH_PAGE_SIZE = 25
MIN_TEXT_QUERY_CHARS = 2


class QueryKind(enum.Enum):
    EMPTY = 'empty'
    RELEASE_ID = 'release-id'
    RELEASE_GROUP = 'release-group'
    BARCODE = 'barcode'
    CATNO = 'catno'
    TEXT = 'text'


@dataclass(frozen=True)
class ParsedQuery:
    kind: QueryKind
    value: str = ''
    artist: str = ''
    title: str = ''


class MatchLevel(enum.IntEnum):
    """How well a release fits the inserted disc (higher is better)."""

    UNKNOWN = 0  # no disc, or no track info
    MISMATCH = 1  # no medium with the disc's track count
    TRACKS = 2  # a medium has the same track count
    LENGTHS = 3  # same track count and every length within tolerance
    TOC = 4  # MusicBrainz fuzzy TOC match
    DISC_ID = 5  # exact MusicBrainz Disc ID


@dataclass
class ReleaseCandidate:
    """One row in the Find Release list."""

    release_id: str = ''
    title: str = ''
    artist: str = ''
    date: str = ''
    country: str = ''
    status: str = ''
    disambiguation: str = ''
    barcode: str = ''
    labels: list[str] = field(default_factory=list)
    catalog_numbers: list[str] = field(default_factory=list)
    formats: list[str] = field(default_factory=list)
    medium_track_counts: list[int] = field(default_factory=list)
    score: int = 0
    match: MatchLevel = MatchLevel.UNKNOWN
    is_stub: bool = False  # MusicBrainz CD stub (no release, no MBID)
    album: AlbumMetadata | None = None  # full metadata once loaded
    max_length_delta_s: float | None = None

    @property
    def year(self) -> str:
        return self.date[:4] if len(self.date) >= 4 else self.date

    @property
    def format_label(self) -> str:
        """``CD``, ``2×CD``, ``CD + DVD`` (MusicBrainz media formats)."""
        if not self.formats:
            return ''
        counts: dict[str, int] = {}
        for fmt in self.formats:
            counts[fmt or _('Unknown')] = counts.get(fmt or _('Unknown'), 0) + 1
        parts = [f'{n}×{fmt}' if n > 1 else fmt for fmt, n in counts.items()]
        return ' + '.join(parts)

    @property
    def track_count_label(self) -> str:
        if not self.medium_track_counts:
            return ''
        if len(self.medium_track_counts) == 1:
            n = self.medium_track_counts[0]
            return ngettext('{n} track', '{n} tracks', n).format(n=n)
        discs = len(self.medium_track_counts)
        tracks = ' + '.join(str(n) for n in self.medium_track_counts)
        # Translators: {discs} is the disc count; {tracks} is a list like "10 + 9".
        return ngettext(
            '{discs} disc · {tracks} tracks',
            '{discs} discs · {tracks} tracks',
            discs,
        ).format(discs=discs, tracks=tracks)

    @property
    def is_cd(self) -> bool:
        return any('CD' in (f or '') for f in self.formats)

    def subtitle(self) -> str:
        """Row subtitle: artist · year · country · label · format · tracks."""
        bits = [self.artist or _('Unknown Artist')]
        for value in (
            self.year,
            self.country,
            self.labels[0] if self.labels else '',
            self.catalog_numbers[0] if self.catalog_numbers else '',
            self.format_label,
            self.track_count_label,
        ):
            if value:
                bits.append(value)
        if self.status and self.status.casefold() not in ('official', ''):
            bits.append(self.status)
        return ' · '.join(bits)


# —— Query parsing ——


def parse_query(text: str) -> ParsedQuery:
    """Classify what the user typed or pasted."""
    raw = (text or '').strip()
    if not raw:
        return ParsedQuery(QueryKind.EMPTY)
    if m := _RELEASE_URL_RE.search(raw):
        return ParsedQuery(QueryKind.RELEASE_ID, m.group(1).lower())
    if m := _RG_URL_RE.search(raw):
        return ParsedQuery(QueryKind.RELEASE_GROUP, m.group(1).lower())
    if m := _BARE_UUID_RE.match(raw):
        return ParsedQuery(QueryKind.RELEASE_ID, m.group(1).lower())
    if m := _BARCODE_PREFIX_RE.match(raw):
        digits = re.sub(r'[\s-]', '', m.group(1))
        return ParsedQuery(QueryKind.BARCODE, digits)
    if m := _CATNO_PREFIX_RE.match(raw):
        return ParsedQuery(QueryKind.CATNO, m.group(1).strip())
    compact = re.sub(r'[\s-]', '', raw)
    # UPC-E (8), UPC-A (12), EAN-13, GTIN-14.
    if compact.isdigit() and len(compact) in (8, 12, 13, 14):
        return ParsedQuery(QueryKind.BARCODE, compact)
    parts = _ARTIST_TITLE_SEP_RE.split(raw, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        return ParsedQuery(QueryKind.TEXT, raw, artist=parts[0].strip(), title=parts[1].strip())
    return ParsedQuery(QueryKind.TEXT, raw)


def prefill_text(album: AlbumMetadata | None) -> str:
    """Search text from the current Album fields (``Artist – Album``)."""
    if album is None:
        return ''
    artist = (album.artist or '').replace(';', ',').strip()
    title = (album.title or '').strip()
    if artist and title:
        return f'{artist} – {title}'
    return title or artist


def lucene_escape(text: str) -> str:
    return _LUCENE_SPECIAL_RE.sub(r'\\\1', text)


def build_search_query(query: ParsedQuery) -> str:
    """Lucene query for ``/ws/2/release`` (empty for non-search kinds)."""
    if query.kind is QueryKind.BARCODE:
        return f'barcode:{query.value}'
    if query.kind is QueryKind.CATNO:
        return f'catno:"{lucene_escape(query.value)}"'
    if query.kind is not QueryKind.TEXT:
        return ''
    if query.artist and query.title:
        title = lucene_escape(query.title)
        artist = lucene_escape(query.artist)
        # Phrase match boosted over loose word match, so exact titles lead.
        return (
            f'(release:"{title}"^3 OR release:({title})) AND '
            f'(artist:"{artist}"^2 OR artist:({artist}) OR artistname:({artist}))'
        )
    words = lucene_escape(query.value)
    return f'release:({words}) OR artist:({words}) OR catno:({words}) OR barcode:({words})'


# —— Parsing MusicBrainz JSON ——


def _labels(release: dict[str, Any]) -> tuple[list[str], list[str]]:
    labels: list[str] = []
    catnos: list[str] = []
    for info in release.get('label-info') or []:
        if not isinstance(info, dict):
            continue
        name = ((info.get('label') or {}).get('name') or '').strip()
        cat = (info.get('catalog-number') or '').strip()
        if name and name not in labels:
            labels.append(name)
        if cat and cat not in catnos and cat.casefold() != '[none]':
            catnos.append(cat)
    return labels, catnos


def candidate_from_release_json(release: dict[str, Any]) -> ReleaseCandidate | None:
    """Search hit, browse item or disc-lookup release → candidate."""
    if not isinstance(release, dict) or not release.get('id'):
        return None
    labels, catnos = _labels(release)
    media = [m for m in release.get('media') or [] if isinstance(m, dict)]
    formats = [str(m.get('format') or '') for m in media]
    counts: list[int] = []
    for m in media:
        n = m.get('track-count')
        if n is None:
            n = len(m.get('tracks') or [])
        try:
            counts.append(int(n))
        except (TypeError, ValueError):
            counts.append(0)
    try:
        score = int(release.get('score') or 0)
    except (TypeError, ValueError):
        score = 0
    return ReleaseCandidate(
        release_id=str(release['id']).lower(),
        title=str(release.get('title') or ''),
        artist=_artist_credit(release.get('artist-credit')),
        date=normalize_release_date(release.get('date') or ''),
        country=str(release.get('country') or ''),
        status=str(release.get('status') or ''),
        disambiguation=str(release.get('disambiguation') or ''),
        barcode=str(release.get('barcode') or ''),
        labels=labels,
        catalog_numbers=catnos,
        formats=formats,
        medium_track_counts=counts,
        score=score,
    )


def parse_release_list(data: dict[str, Any] | None) -> tuple[list[ReleaseCandidate], int]:
    """``/release?query=`` or browse JSON → (candidates, total count)."""
    if not data:
        return [], 0
    out = [c for r in data.get('releases') or [] if (c := candidate_from_release_json(r))]
    try:
        total = int(data.get('count', data.get('release-count', len(out))))
    except (TypeError, ValueError):
        total = len(out)
    return out, total


def medium_has_disc_id(release: dict[str, Any], discid: str) -> bool:
    for medium in release.get('media') or []:
        for disc in (medium or {}).get('discs') or []:
            if isinstance(disc, dict) and disc.get('id') == discid:
                return True
    return False


def parse_cdstub(data: dict[str, Any] | None, discid: str = '') -> ReleaseCandidate | None:
    """CD stub JSON (``/discid`` when no release exists) → candidate."""
    if not data or data.get('releases') or not (data.get('title') or data.get('tracks')):
        return None
    tracks_json = [t for t in data.get('tracks') or [] if isinstance(t, dict)]
    artist = str(data.get('artist') or '')
    tracks = [
        TrackMetadata(
            number=i,
            title=str(t.get('title') or ''),
            artist=str(t.get('artist') or '') or artist,
            length_ms=int(t.get('length') or 0),
        )
        for i, t in enumerate(tracks_json, start=1)
    ]
    count = int(data.get('track-count') or len(tracks))
    album = AlbumMetadata(
        title=str(data.get('title') or ''),
        artist=artist,
        barcode=str(data.get('barcode') or ''),
        disambiguation=str(data.get('disambiguation') or ''),
        discid=discid,
        tracks=tracks,
        source='musicbrainz-cdstub',
    )
    return ReleaseCandidate(
        title=album.title,
        artist=artist,
        barcode=album.barcode,
        disambiguation=album.disambiguation,
        formats=['CD'],
        medium_track_counts=[count],
        is_stub=True,
        match=MatchLevel.DISC_ID,
        album=album,
    )


# —— Matching and ranking ——


def disc_track_lengths_s(disc: Any) -> list[float]:
    """Track lengths of the inserted disc in seconds (75 frames per second)."""
    if disc is None:
        return []
    return [max(0, int(t.length_sectors)) / 75.0 for t in getattr(disc, 'tracks', [])]


def length_delta_s(album: AlbumMetadata | None, disc_lengths: list[float]) -> float | None:
    """Largest per-track length difference, or None when it cannot be told."""
    if album is None or not disc_lengths or len(album.tracks) != len(disc_lengths):
        return None
    lengths = [int(t.length_ms or 0) for t in album.tracks]
    if not all(lengths):
        return None
    return max(abs(ms / 1000.0 - s) for ms, s in zip(lengths, disc_lengths, strict=True))


def assess_match(
    candidate: ReleaseCandidate, disc_track_count: int, disc_lengths: list[float]
) -> MatchLevel:
    """Match level from what is known (disc lookup flags beat counts)."""
    if candidate.match in (MatchLevel.DISC_ID, MatchLevel.TOC):
        return candidate.match
    if disc_track_count <= 0:
        return MatchLevel.UNKNOWN
    delta = length_delta_s(candidate.album, disc_lengths)
    candidate.max_length_delta_s = delta
    if delta is not None and delta <= LENGTH_TOLERANCE_S:
        return MatchLevel.LENGTHS
    counts = candidate.medium_track_counts
    if candidate.album is not None and candidate.album.tracks:
        counts = counts or [len(candidate.album.tracks)]
    if not counts:
        return MatchLevel.UNKNOWN
    return MatchLevel.TRACKS if disc_track_count in counts else MatchLevel.MISMATCH


def rank_key(candidate: ReleaseCandidate) -> tuple:
    """Sort key: match level, then official CD releases, then MB score."""
    official = (candidate.status or '').casefold() == 'official'
    return (
        -int(candidate.match),
        0 if candidate.is_cd else 1,
        0 if official else 1,
        -candidate.score,
        1 if candidate.is_stub else 0,
        candidate.date or '9999',
    )


def rank_candidates(
    candidates: list[ReleaseCandidate],
    *,
    disc_track_count: int = 0,
    disc_lengths: list[float] | None = None,
) -> list[ReleaseCandidate]:
    lengths = disc_lengths or []
    seen: set[str] = set()
    unique: list[ReleaseCandidate] = []
    for cand in candidates:
        key = cand.release_id or f'stub:{cand.title}:{cand.artist}'
        if key in seen:
            continue
        seen.add(key)
        cand.match = assess_match(cand, disc_track_count, lengths)
        unique.append(cand)
    return sorted(unique, key=rank_key)


def best_candidates(
    candidates: list[ReleaseCandidate],
    *,
    disc_track_count: int = 0,
    disc_lengths: list[float] | None = None,
) -> list[ReleaseCandidate]:
    """Disc-lookup results, closest match first (for silent auto-apply).

    Order: exact Disc ID, then fuzzy TOC, then CD stubs. Within a level, CD
    releases beat other formats, official beats unofficial, the smallest
    track-length difference to the disc wins, then the earliest date.
    """
    lengths = disc_lengths or []
    seen: set[str] = set()
    unique: list[ReleaseCandidate] = []
    for cand in candidates:
        key = cand.release_id or f'stub:{cand.title}:{cand.artist}'
        if key in seen:
            continue
        seen.add(key)
        if cand.match not in (MatchLevel.DISC_ID, MatchLevel.TOC):
            cand.match = assess_match(cand, disc_track_count, lengths)
        cand.max_length_delta_s = length_delta_s(cand.album, lengths)
        unique.append(cand)

    def key_of(cand: ReleaseCandidate) -> tuple:
        official = (cand.status or '').casefold() == 'official'
        delta = cand.max_length_delta_s
        return (
            1 if cand.is_stub else 0,
            -int(cand.match),
            0 if cand.is_cd else 1,
            0 if official else 1,
            delta if delta is not None else 1e9,
            cand.date or '9999',
        )

    return sorted(unique, key=key_of)


def disc_match_pool(
    candidates: list[ReleaseCandidate],
    *,
    disc_track_count: int = 0,
    disc_lengths: list[float] | None = None,
) -> list[ReleaseCandidate]:
    """The results the disc-insert lookup chooses from, closest first.

    Same rule as v0.5.7 (one result is applied, several are offered in the
    Choose Release pop-up), over the strongest tier only: exact Disc ID
    matches; else fuzzy TOC matches; else CD stubs. Weaker hits never turn a
    single exact match into a question.
    """
    ranked = best_candidates(
        candidates, disc_track_count=disc_track_count, disc_lengths=disc_lengths
    )
    tiers = (
        [c for c in ranked if not c.is_stub and c.match is MatchLevel.DISC_ID],
        [c for c in ranked if not c.is_stub and c.match is MatchLevel.TOC],
        [c for c in ranked if c.is_stub],
        [c for c in ranked if not c.is_stub],
    )
    for tier in tiers:
        if tier:
            return tier
    return []


def match_badge(candidate: ReleaseCandidate, disc_track_count: int) -> tuple[str, str]:
    """(label, style) for the row's match indicator. Style: success/warning/dim."""
    level = candidate.match
    if candidate.is_stub:
        return _('CD Stub'), 'warning'
    if level is MatchLevel.DISC_ID:
        return _('Disc ID Match'), 'success'
    if level is MatchLevel.TOC:
        return _('TOC Match'), 'success'
    if level is MatchLevel.LENGTHS:
        return _('Lengths Match'), 'success'
    if level is MatchLevel.TRACKS:
        # Translators: {n} is the disc track count.
        return ngettext('{n} Track', '{n} Tracks', disc_track_count).format(
            n=disc_track_count
        ), 'dim'
    if level is MatchLevel.MISMATCH:
        counts = candidate.medium_track_counts or (
            [len(candidate.album.tracks)] if candidate.album else []
        )
        if len(counts) == 1:
            # Translators: {release} and {disc} are track counts.
            return _('{release} ≠ {disc} Tracks').format(
                release=counts[0], disc=disc_track_count
            ), 'warning'
        return _('Track Count Differs'), 'warning'
    return '', 'dim'


def match_tooltip(candidate: ReleaseCandidate, disc_track_count: int) -> str:
    level = candidate.match
    if candidate.is_stub:
        return _('Unverified CD stub submitted for this Disc ID; it is not a MusicBrainz release')
    if level is MatchLevel.DISC_ID:
        return _('This release lists the inserted disc’s Disc ID')
    if level is MatchLevel.TOC:
        return _('MusicBrainz matched the disc’s table of contents (track count and lengths)')
    if level is MatchLevel.LENGTHS:
        delta = candidate.max_length_delta_s or 0.0
        # Translators: {seconds} is the largest track-length difference, in seconds.
        return _('Track count and lengths match the disc (within {seconds} s)').format(
            seconds=f'{delta:.0f}'
        )
    if level is MatchLevel.TRACKS:
        # Translators: {n} is the inserted disc track count.
        return ngettext(
            'A medium of this release has {n} track, like the disc',
            'A medium of this release has {n} tracks, like the disc',
            disc_track_count,
        ).format(n=disc_track_count)
    if level is MatchLevel.MISMATCH:
        # Translators: {n} is the inserted disc track count.
        return ngettext(
            'No medium of this release has {n} track',
            'No medium of this release has {n} tracks',
            disc_track_count,
        ).format(n=disc_track_count)
    return ''


# —— Disc helpers ——


def toc_string(ids: Any) -> str:
    """MusicBrainz TOC: ``first last leadout off1 … offN`` (space-separated)."""
    offsets = tuple(getattr(ids, 'offsets', ()) or ())
    last = int(getattr(ids, 'last_track', 0) or 0)
    if last < 1 or len(offsets) < last + 1:
        return ''
    return ' '.join(str(n) for n in (1, last, *offsets[: last + 1]))


def submission_url(ids: Any) -> str:
    """``musicbrainz.org/cdtoc/attach`` link to add this disc to MusicBrainz."""
    discid = getattr(ids, 'musicbrainz_discid', '') or ''
    toc = toc_string(ids)
    if not discid or not toc:
        return ''
    last = int(getattr(ids, 'last_track', 0) or 0)
    query = urllib.parse.urlencode({'id': discid, 'tracks': str(last), 'toc': toc})
    return f'https://musicbrainz.org/cdtoc/attach?{query}'


# —— Network client ——


class SearchError(Exception):
    """A lookup failed. ``offline`` is True for network-unreachable errors."""

    def __init__(self, message: str, *, offline: bool = False) -> None:
        super().__init__(message)
        self.offline = offline


_OFFLINE_HINTS = (
    'name or service not known',
    'temporary failure in name resolution',
    'network is unreachable',
    'no address associated',
    'nodename nor servname',
    'getaddrinfo failed',
)


def friendly_error(message: str) -> str:
    """Turn a provider error string into a sentence for a status page or toast."""
    text = (message or '').strip()
    low = text.lower()
    if '503' in low or '429' in low or 'busy' in low or 'rate' in low:
        return _('MusicBrainz is busy right now. Try again in a minute.')
    if 'timed out' in low or 'timeout' in low:
        return _('MusicBrainz took too long to respond. Check your connection and try again.')
    if not text:
        return _('Something went wrong while talking to MusicBrainz.')
    # Translators: {detail} is the underlying error text.
    return _('Something went wrong while talking to MusicBrainz ({detail}).').format(detail=text)


def is_offline_error(message: str | None) -> bool:
    text = (message or '').casefold()
    return any(h in text for h in _OFFLINE_HINTS)


class ReleaseSearchClient:
    """Cancellable MusicBrainz lookups for one Find Release dialog."""

    def __init__(
        self, *, rich_credits: bool = True, provider: MusicBrainzProvider | None = None
    ) -> None:
        self.cancel_event = threading.Event()
        self.provider = provider or MusicBrainzProvider(rich_credits=rich_credits)
        self.provider.cancel_event = self.cancel_event

    def cancel(self) -> None:
        self.cancel_event.set()

    def _get(self, path: str, params: dict[str, str]) -> dict[str, Any] | None:
        if self.cancel_event.is_set():
            raise LookupCancelled
        url = f'{MB_BASE}/{path}?{urllib.parse.urlencode(params)}'
        data = self.provider._get_json(url)
        if self.cancel_event.is_set():
            raise LookupCancelled
        return data

    def _raise_if_failed(self, data: dict[str, Any] | None, *, allow_404: bool = False) -> None:
        if data is not None:
            return
        err = self.provider.last_error or _('MusicBrainz request failed')
        if allow_404 and 'HTTP 404' in err:
            return
        raise SearchError(err, offline=is_offline_error(err))

    def lookup_disc(self, ids: Any, disc_track_count: int = 0) -> list[ReleaseCandidate]:
        """Disc ID → exact or fuzzy-TOC releases; CD stub only if none."""
        discid = getattr(ids, 'musicbrainz_discid', '') or ''
        toc = toc_string(ids)
        if not discid and not toc:
            return []
        params = {
            'fmt': 'json',
            'inc': 'artists+recordings+release-groups+labels+artist-credits',
            'cdstubs': 'no',
        }
        if toc:
            params['toc'] = toc
        data = self._get(f'discid/{urllib.parse.quote(discid or "-")}', params)
        self._raise_if_failed(data, allow_404=True)
        out: list[ReleaseCandidate] = []
        for release in (data or {}).get('releases') or []:
            cand = candidate_from_release_json(release)
            if cand is None:
                continue
            exact = bool(discid) and medium_has_disc_id(release, discid)
            cand.match = MatchLevel.DISC_ID if exact else MatchLevel.TOC
            # Tracks come with the lookup: keep a shallow album for lengths.
            cand.album = self.provider._release_to_album(
                release, discid if exact else '', preferred_track_count=disc_track_count
            )
            out.append(cand)
        if out or not discid:
            return out
        stub = self._get(f'discid/{urllib.parse.quote(discid)}', {'fmt': 'json'})
        self._raise_if_failed(stub, allow_404=True)
        cand = parse_cdstub(stub, discid)
        return [cand] if cand else []

    def search(self, query: ParsedQuery, *, offset: int = 0) -> tuple[list[ReleaseCandidate], int]:
        """Text / barcode / catalogue search, or browse a release group."""
        if query.kind is QueryKind.RELEASE_GROUP:
            data = self._get(
                'release',
                {
                    'release-group': query.value,
                    'inc': 'media+labels+artist-credits+release-groups',
                    'fmt': 'json',
                    'limit': str(SEARCH_PAGE_SIZE),
                    'offset': str(offset),
                },
            )
            self._raise_if_failed(data)
            return parse_release_list(data)
        lucene = build_search_query(query)
        if not lucene:
            return [], 0
        data = self._get(
            'release',
            {
                'query': lucene,
                'fmt': 'json',
                'limit': str(SEARCH_PAGE_SIZE),
                'offset': str(offset),
            },
        )
        self._raise_if_failed(data)
        return parse_release_list(data)

    def load_release(
        self,
        release_id: str,
        *,
        discid: str = '',
        disc_track_count: int = 0,
        disc_position: int = 0,
    ) -> AlbumMetadata:
        """Full release (credits per Detailed credits, genres)."""
        if self.cancel_event.is_set():
            raise LookupCancelled
        album = self.provider.get_release(
            release_id,
            discid=discid,
            preferred_track_count=disc_track_count,
            preferred_medium_position=disc_position,
        )
        if self.cancel_event.is_set():
            raise LookupCancelled
        if album is None:
            err = self.provider.last_error or _('Could not load that release')
            raise SearchError(err, offline=is_offline_error(err))
        return album

    def load_tracklist(self, release_id: str, *, disc_track_count: int = 0) -> AlbumMetadata | None:
        """Light release fetch (tracks and lengths only) to compare with the TOC."""
        data = self._get(
            f'release/{urllib.parse.quote(release_id)}',
            {'fmt': 'json', 'inc': 'recordings+artist-credits'},
        )
        if not data:
            return None
        return self.provider._release_to_album(data, '', preferred_track_count=disc_track_count)

    def lookup_release_id(self, release_id: str, *, disc_track_count: int = 0) -> ReleaseCandidate:
        album = self.load_release(release_id, disc_track_count=disc_track_count)
        return candidate_from_album(album)


def candidate_from_album(
    album: AlbumMetadata, match: MatchLevel = MatchLevel.UNKNOWN
) -> ReleaseCandidate:
    """Wrap an already-loaded album (e.g. a pasted MBID) as a row."""
    return ReleaseCandidate(
        release_id=album.musicbrainz_release_id,
        title=album.title,
        artist=album.artist,
        date=album.date,
        country=album.country,
        status=album.status,
        disambiguation=album.disambiguation,
        barcode=album.barcode,
        labels=[album.label] if album.label else [],
        catalog_numbers=[album.catalog_number] if album.catalog_number else [],
        formats=[],
        medium_track_counts=[len(album.tracks)] if album.tracks else [],
        score=100,
        match=match,
        album=album,
    )
