# SPDX-License-Identifier: GPL-3.0-or-later
"""MusicBrainz sort names, IDs, original date and media for one file.

The tag each value goes to in every format is in ``tags.tag_table`` (the
attribute names here are its row names).

This module always builds the full set of values. ``tag_values`` applies the
Tag Detail and Sort Names preferences before writing. Values that are not
valid (a malformed ID, no date) are left out and any earlier value is removed.
"""

from __future__ import annotations

from dataclasses import dataclass

from ready2rip.metadata.models import AlbumMetadata
from ready2rip.metadata.release_details import album_artist_ids, is_discid, is_mbid
from ready2rip.paths import track_meta_for
from ready2rip.tags.artists import (
    ARTIST_STYLE_FEAT,
    ARTIST_STYLE_FEAT_TITLE,
    ARTIST_STYLE_SEMICOLON,
    ARTIST_STYLE_SEPARATE,
    DEFAULT_ARTIST_STYLE,
    format_artists,
    join_artists,
    normalize_artist_style,
    normalize_artists,
    split_artists,
)
from ready2rip.util import normalize_release_date


@dataclass(frozen=True)
class MusicBrainzTags:
    """Tag values for one file; an empty value means "remove the tag"."""

    artist_sort: tuple[str, ...] = ()
    album_artist_sort: tuple[str, ...] = ()
    composer_sort: tuple[str, ...] = ()
    recording_id: tuple[str, ...] = ()
    release_track_id: tuple[str, ...] = ()
    artist_ids: tuple[str, ...] = ()
    album_artist_ids: tuple[str, ...] = ()
    disc_id: tuple[str, ...] = ()
    original_date: tuple[str, ...] = ()
    original_year: tuple[str, ...] = ()
    media: tuple[str, ...] = ()


def _sort_values(value: str | None, style: str) -> tuple[str, ...]:
    """Sort names laid out like the artist tags for *style*."""
    names = split_artists(value)
    if not names:
        return ()
    kind = normalize_artist_style(style)
    if kind == ARTIST_STYLE_FEAT:
        return (format_artists(value, ARTIST_STYLE_FEAT),)
    if kind == ARTIST_STYLE_SEMICOLON:
        return (join_artists(names),)
    if kind == ARTIST_STYLE_FEAT_TITLE:
        return (names[0],)
    return tuple(names)


def _mbids(value: str | None) -> tuple[str, ...]:
    return tuple(i for i in split_artists(value) if is_mbid(i))


def musicbrainz_tags(
    album: AlbumMetadata | None,
    track_number: int = 0,
    *,
    style: str | None = DEFAULT_ARTIST_STYLE,
) -> MusicBrainzTags:
    """Values for *track_number* (0 = album-level image: no per-track IDs).

    Always returns sort names when the album has them. ``tag_values`` clears
    them when Sort Names is off.
    """
    if album is None:
        return MusicBrainzTags()
    track = track_meta_for(album, track_number) if track_number > 0 else None
    style = normalize_artist_style(style)

    album_ids = album_artist_ids(album)
    artist_sort_text = album.artist_sort
    artist_ids = album_ids
    if track is not None:
        track_artist = normalize_artists(track.artist)
        other_artist = bool(track_artist) and (
            track_artist.casefold() != normalize_artists(album.artist).casefold()
        )
        if track.artist_sort or track.musicbrainz_artist_ids:
            track_ids = _mbids(track.musicbrainz_artist_ids)
            # Track ids win when present. Empty track ids for another artist
            # clear the album ids; for the same artist keep the album ids
            # (sort-without-ids must not wipe them).
            if track_ids or other_artist:
                artist_ids = track_ids
            # Ids without a sort name: the album artist's sort name fits only
            # when the track is by the album artist.
            artist_sort_text = track.artist_sort or ('' if other_artist else album.artist_sort)
        elif other_artist:
            # A different artist than the album's: its sort name and ids are unknown.
            artist_sort_text = ''
            artist_ids = ()

    composer_sort = ()
    recording_id = release_track_id = ()
    if track is not None:
        if (track.composer or '').strip():
            composer_sort = _sort_values(track.composer_sort, ARTIST_STYLE_SEPARATE)
        recording_id = _mbids(track.musicbrainz_recording_id)[:1]
        release_track_id = _mbids(track.musicbrainz_track_id)[:1]

    disc = (album.discid or '').strip()
    original = normalize_release_date(album.original_date or '')
    return MusicBrainzTags(
        artist_sort=_sort_values(artist_sort_text, style),
        album_artist_sort=_sort_values(album.artist_sort, style),
        composer_sort=composer_sort,
        recording_id=recording_id,
        release_track_id=release_track_id,
        artist_ids=artist_ids,
        album_artist_ids=album_ids,
        disc_id=(disc,) if is_discid(disc) else (),
        original_date=(original,) if original else (),
        original_year=(original[:4],) if original else (),
        media=((album.media or '').strip(),) if (album.media or '').strip() else (),
    )
