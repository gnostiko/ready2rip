# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure album-edit helpers (no GTK)."""

from __future__ import annotations

from dataclasses import replace

from ready2rip.metadata.models import AlbumMetadata, TrackMetadata


def mark_album_edited(album: AlbumMetadata) -> None:
    """Annotate metadata source after a manual edit."""
    source = album.source or ''
    if source in ('musicbrainz', 'cd-text', 'cdtext') and not source.endswith('+manual'):
        album.source = f'{source}+manual'
    elif not source:
        album.source = 'manual'


def _same_text(a: str | None, b: str | None) -> bool:
    return (a or '').strip().casefold() == (b or '').strip().casefold()


def set_album_artist(album: AlbumMetadata, artist: str) -> bool:
    """Set the album artist; changing it drops the sort names and ids of the old one.

    Returns True when sort names or ids were dropped.
    """
    stale = not _same_text(album.artist, artist) and bool(
        album.artist_sort or album.musicbrainz_album_artist_ids
    )
    album.artist = artist
    if stale:
        album.artist_sort = ''
        album.musicbrainz_album_artist_ids = ''
    return stale


def set_track_credits(track: TrackMetadata, *, artist: str, composer: str) -> None:
    """Set a track's artist and composer, dropping sort names and ids that no longer fit."""
    if not _same_text(track.artist, artist):
        track.artist_sort = ''
        track.musicbrainz_artist_ids = ''
    if not _same_text(track.composer, composer):
        track.composer_sort = ''
    track.artist = artist
    track.composer = composer


def gap_fill_album(target: AlbumMetadata, donor: AlbumMetadata) -> AlbumMetadata:
    """Copy empty identity/credit fields from *donor* into *target*."""
    changed = False
    title = target.title or donor.title
    artist = target.artist or donor.artist
    genre = target.genre or donor.genre
    style = target.style or donor.style
    barcode = target.barcode or donor.barcode
    label = target.label or donor.label
    catalog_number = target.catalog_number or donor.catalog_number
    date = target.date or donor.date
    country = target.country or donor.country
    status = target.status or donor.status
    disambiguation = target.disambiguation or donor.disambiguation
    musicbrainz_release_id = target.musicbrainz_release_id or donor.musicbrainz_release_id
    musicbrainz_release_group_id = (
        target.musicbrainz_release_group_id or donor.musicbrainz_release_group_id
    )
    release_group_primary_type = (
        target.release_group_primary_type or donor.release_group_primary_type
    )
    producer = target.producer or donor.producer
    engineer = target.engineer or donor.engineer
    mixer = target.mixer or donor.mixer
    ensemble = target.ensemble or donor.ensemble
    orchestra = target.orchestra or donor.orchestra
    # The user's own Compilation choice wins; otherwise prefer an explicit MB flag.
    compilation = (
        target.compilation
        if target.compilation_manual
        else bool(target.compilation or donor.compilation)
    )
    album_artist_id = target.musicbrainz_album_artist_id or donor.musicbrainz_album_artist_id
    # Sort names and ids describe the artist string, so they only come along
    # when the target has no artist of its own or the same one.
    same_artist = not target.artist or target.artist.casefold() == donor.artist.casefold()
    artist_sort = target.artist_sort or (donor.artist_sort if same_artist else '')
    album_artist_ids = target.musicbrainz_album_artist_ids or (
        donor.musicbrainz_album_artist_ids if same_artist else ''
    )
    original_date = target.original_date or donor.original_date
    media = target.media or donor.media
    if (
        title != target.title
        or artist != target.artist
        or genre != target.genre
        or style != target.style
        or barcode != target.barcode
        or label != target.label
        or catalog_number != target.catalog_number
        or date != target.date
        or country != target.country
        or status != target.status
        or disambiguation != target.disambiguation
        or musicbrainz_release_id != target.musicbrainz_release_id
        or musicbrainz_release_group_id != target.musicbrainz_release_group_id
        or release_group_primary_type != target.release_group_primary_type
        or producer != target.producer
        or engineer != target.engineer
        or mixer != target.mixer
        or ensemble != target.ensemble
        or orchestra != target.orchestra
        or compilation != target.compilation
        or album_artist_id != target.musicbrainz_album_artist_id
        or artist_sort != target.artist_sort
        or album_artist_ids != target.musicbrainz_album_artist_ids
        or original_date != target.original_date
        or media != target.media
    ):
        changed = True

    donor_tracks = {t.number: t for t in donor.tracks}
    new_tracks: list[TrackMetadata] = []
    seen: set[int] = set()
    for track in target.tracks:
        seen.add(track.number)
        other = donor_tracks.get(track.number)
        if other is None:
            new_tracks.append(track)
            continue
        same_track_artist = not track.artist or track.artist.casefold() == other.artist.casefold()
        same_composer = not track.composer or track.composer.casefold() == other.composer.casefold()
        merged = replace(
            track,
            title=track.title or other.title,
            artist=track.artist or other.artist,
            isrc=track.isrc or other.isrc,
            musicbrainz_recording_id=(
                track.musicbrainz_recording_id or other.musicbrainz_recording_id
            ),
            musicbrainz_track_id=track.musicbrainz_track_id or other.musicbrainz_track_id,
            artist_sort=track.artist_sort or (other.artist_sort if same_track_artist else ''),
            musicbrainz_artist_ids=track.musicbrainz_artist_ids
            or (other.musicbrainz_artist_ids if same_track_artist else ''),
            composer=track.composer or other.composer,
            composer_sort=track.composer_sort or (other.composer_sort if same_composer else ''),
            lyricist=track.lyricist or other.lyricist,
            conductor=track.conductor or other.conductor,
            work=track.work or other.work,
            movement=track.movement or other.movement,
            movementnumber=track.movementnumber or other.movementnumber,
            movementtotal=track.movementtotal or other.movementtotal,
            showmovement=track.showmovement or other.showmovement,
            producer=track.producer or other.producer,
            engineer=track.engineer or other.engineer,
            mixer=track.mixer or other.mixer,
            performer=track.performer or other.performer,
            ensemble=track.ensemble or other.ensemble,
            orchestra=track.orchestra or other.orchestra,
        )
        if merged != track:
            changed = True
        new_tracks.append(merged)
    for num, other in sorted(donor_tracks.items()):
        if num in seen:
            continue
        new_tracks.append(other)
        changed = True

    if not changed:
        return target
    return replace(
        target,
        title=title,
        artist=artist,
        genre=genre,
        style=style,
        barcode=barcode,
        label=label,
        catalog_number=catalog_number,
        date=date,
        country=country,
        status=status,
        disambiguation=disambiguation,
        musicbrainz_release_id=musicbrainz_release_id,
        musicbrainz_release_group_id=musicbrainz_release_group_id,
        release_group_primary_type=release_group_primary_type,
        compilation=compilation,
        musicbrainz_album_artist_id=album_artist_id,
        artist_sort=artist_sort,
        musicbrainz_album_artist_ids=album_artist_ids,
        original_date=original_date,
        media=media,
        producer=producer,
        engineer=engineer,
        mixer=mixer,
        ensemble=ensemble,
        orchestra=orchestra,
        tracks=new_tracks,
    )
