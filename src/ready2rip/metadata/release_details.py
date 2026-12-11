# SPDX-License-Identifier: GPL-3.0-or-later
"""Release Details: field specs, normalisation and the filled-field count.

Kept free of GTK so the rules (which rows show, what counts as filled, how
status / type / country are normalised) are unit-tested without a display.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ready2rip.metadata.models import AlbumMetadata

MB_SITE = 'https://musicbrainz.org'

# MusicBrainz release statuses (https://musicbrainz.org/doc/Release#Status).
RELEASE_STATUSES: tuple[str, ...] = (
    'Official',
    'Promotion',
    'Bootleg',
    'Pseudo-Release',
    'Withdrawn',
    'Cancelled',
)

# Release-group primary types (https://musicbrainz.org/doc/Release_Group/Type).
RELEASE_TYPES: tuple[str, ...] = ('Album', 'Single', 'EP', 'Broadcast', 'Other')

NOT_SET = 'Not Set'


@dataclass(frozen=True)
class TextField:
    """An editable text row: AlbumMetadata attribute and row title."""

    attr: str
    title: str


TEXT_FIELDS_TOP: tuple[TextField, ...] = (
    TextField('style', 'Style'),
    TextField('label', 'Label'),
    TextField('catalog_number', 'Catalog Number'),
    TextField('barcode', 'Barcode'),
    TextField('country', 'Release Country'),
    TextField('original_date', 'Original Date'),
    TextField('media', 'Media'),
)

TEXT_FIELDS_EDITION: tuple[TextField, ...] = (TextField('disambiguation', 'Edition'),)

TEXT_FIELDS_ARTIST: tuple[TextField, ...] = (TextField('artist_sort', 'Album Artist Sort Name'),)

# Release-level fields only. Per-track credits (producer, engineer, mixer,
# ensemble, orchestra, conductor, performers …) are edited per track and are
# not shown here; they are still written to every track by the tag writer.
ALL_TEXT_FIELDS = TEXT_FIELDS_TOP + TEXT_FIELDS_EDITION + TEXT_FIELDS_ARTIST

_UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.I)
# MusicBrainz Disc IDs are 28 characters of base64 with ``._-`` as the last three.
_DISCID_RE = re.compile(r'^[A-Za-z0-9._-]{28}$')


def _canonical(value: str, choices: tuple[str, ...]) -> str:
    text = (value or '').strip()
    if not text:
        return ''
    folded = text.casefold().replace('_', '-').replace(' ', '-')
    for choice in choices:
        if choice.casefold() == folded or choice.casefold().replace(' ', '-') == folded:
            return choice
    return text


def normalize_status(value: str) -> str:
    """'official' / 'OFFICIAL' → 'Official'; unknown values pass through."""
    return _canonical(value, RELEASE_STATUSES)


def normalize_release_type(value: str) -> str:
    """'ep' → 'EP', 'album' → 'Album'; unknown values pass through."""
    return _canonical(value, RELEASE_TYPES)


def normalize_country(value: str) -> str:
    text = (value or '').strip()
    return text.upper() if len(text) == 2 and text.isalpha() else text


def choice_list(choices: tuple[str, ...], current: str) -> list[str]:
    """Combo items: Not Set, the known choices, plus an unknown current value."""
    items = [NOT_SET, *choices]
    if current and current not in choices:
        items.append(current)
    return items


def is_mbid(value: str) -> bool:
    return bool(_UUID_RE.match((value or '').strip()))


def is_discid(value: str) -> bool:
    return bool(_DISCID_RE.match((value or '').strip()))


def album_artist_ids(album: AlbumMetadata | None) -> tuple[str, ...]:
    """MusicBrainz ids of the album artists (valid ones only), in artist order."""
    if album is None:
        return ()
    from ready2rip.tags.artists import split_artists

    ids = tuple(i for i in split_artists(album.musicbrainz_album_artist_ids) if is_mbid(i))
    if not ids and len(split_artists(album.artist)) <= 1:
        # Albums cached before every artist id was kept: the first id is the artist.
        ids = tuple(i for i in split_artists(album.musicbrainz_album_artist_id) if is_mbid(i))
    return ids


def release_url(album: AlbumMetadata | None) -> str:
    rid = (album.musicbrainz_release_id if album else '') or ''
    return f'{MB_SITE}/release/{rid}' if is_mbid(rid) else ''


# MusicBrainz "Various Artists" special-purpose artist.
VARIOUS_ARTISTS_MBID = '89ad4ac3-39f7-470e-963a-56509c546377'

# Why Compilation is on (see compilation_reason).
REASON_VARIOUS = 'various'  # album artist is Various Artists
REASON_TYPE = 'type'  # MusicBrainz release-group secondary type Compilation
REASON_ARTISTS = 'artists'  # tracks by different artists than the album artist
REASON_MANUAL = 'manual'  # the user switched it on
_REASON_TEXT = {
    REASON_VARIOUS: 'Always on for Various Artists',
    REASON_TYPE: 'Detected: MusicBrainz compilation',
    REASON_ARTISTS: 'Detected: tracks by different artists',
}


def is_various_artists(album: AlbumMetadata | None) -> bool:
    """Album artist is "Various Artists" (by name) or MusicBrainz' VA artist."""
    if album is None:
        return False
    from ready2rip.metadata.mb_credits import is_va_album_artist

    mbid = (album.musicbrainz_album_artist_id or '').strip().casefold()
    return bool(is_va_album_artist(album.artist)) or mbid == VARIOUS_ARTISTS_MBID


def _names(value: str | None) -> frozenset[str]:
    from ready2rip.tags.artists import split_artists

    return frozenset(n.casefold() for n in split_artists(value))


def tracks_by_different_artists(album: AlbumMetadata | None) -> bool:
    """True when the tracks are credited to clearly different artists.

    A track agrees with the album artist when its credited names are the
    album's names or a subset (one member of "A; B") or a superset (a guest on
    the album artist's track). Picard itself decides from the Various Artists
    id and the release-group type; this extra check catches compilations that
    MusicBrainz has credited to a single artist. It needs three tracks with an
    artist, and at least half of them (and two distinct artists) disagreeing.
    """
    if album is None:
        return False
    credited = [_names(t.artist) for t in album.tracks if (t.artist or '').strip()]
    if len(credited) < 3:
        return False
    base = _names(album.artist)
    if base:
        differing = [n for n in credited if not (n <= base or base <= n)]
    else:
        differing = credited
    distinct = {n for n in differing}
    if base:
        return len(differing) * 2 >= len(credited) and len(distinct) >= 2
    return len(distinct) >= 3


def compilation_reason(album: AlbumMetadata | None) -> str:
    """Why Compilation is on: one of the REASON_* constants, or '' when off."""
    if album is None:
        return ''
    if is_various_artists(album):
        return REASON_VARIOUS
    if album.compilation_manual:
        return REASON_MANUAL if album.compilation else ''
    if album.compilation:
        return REASON_TYPE
    if tracks_by_different_artists(album):
        return REASON_ARTISTS
    return ''


def compilation_effective(album: AlbumMetadata | None) -> tuple[bool, bool]:
    """``(active, forced)``: forced when the album artist is Various Artists.

    The single rule the Release Details switch and the tag writer share:
    Various Artists is always a compilation; otherwise the user's own choice
    wins once they flipped the switch; until then it follows MusicBrainz and
    the tracks' artists.
    """
    reason = compilation_reason(album)
    return bool(reason), reason == REASON_VARIOUS


def compilation_note(album: AlbumMetadata | None) -> str:
    """Subtitle for the Compilation row (empty when the user chose it)."""
    return _REASON_TEXT.get(compilation_reason(album), '')


# —— Tag values (Picard / MusicBrainz tag mapping) ——
# https://picard-docs.musicbrainz.org/en/latest/appendices/tag_mapping.html
# Edition has no Picard tag; beets/mediafile's "albumdisambig" mapping is used.


@dataclass(frozen=True)
class ReleaseTag:
    vorbis: str
    id3_txxx: str
    mp4: str


RELEASE_TAGS: dict[str, ReleaseTag] = {
    'country': ReleaseTag(
        'RELEASECOUNTRY',
        'MusicBrainz Album Release Country',
        'MusicBrainz Album Release Country',
    ),
    'status': ReleaseTag('RELEASESTATUS', 'MusicBrainz Album Status', 'MusicBrainz Album Status'),
    'release_group_primary_type': ReleaseTag(
        'RELEASETYPE', 'MusicBrainz Album Type', 'MusicBrainz Album Type'
    ),
    'disambiguation': ReleaseTag(
        'MUSICBRAINZ_ALBUMCOMMENT', 'MusicBrainz Album Comment', 'MusicBrainz Album Comment'
    ),
    'musicbrainz_release_id': ReleaseTag(
        'MUSICBRAINZ_ALBUMID', 'MusicBrainz Album Id', 'MusicBrainz Album Id'
    ),
    'musicbrainz_release_group_id': ReleaseTag(
        'MUSICBRAINZ_RELEASEGROUPID',
        'MusicBrainz Release Group Id',
        'MusicBrainz Release Group Id',
    ),
}


def release_tag_values(album: AlbumMetadata | None) -> dict[str, str]:
    """Attribute → tag value for the release-level tags (empty = remove).

    Status and type are written lowercase, as Picard does ("official", "album").
    """
    out = dict.fromkeys(RELEASE_TAGS, '')
    if album is None:
        return out
    out['country'] = normalize_country(album.country)
    out['status'] = normalize_status(album.status).lower()
    out['release_group_primary_type'] = normalize_release_type(
        album.release_group_primary_type
    ).lower()
    out['disambiguation'] = (album.disambiguation or '').strip()
    rid = (album.musicbrainz_release_id or '').strip()
    gid = (album.musicbrainz_release_group_id or '').strip()
    out['musicbrainz_release_id'] = rid if is_mbid(rid) else ''
    out['musicbrainz_release_group_id'] = gid if is_mbid(gid) else ''
    return out
