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
        merged = replace(
            track,
            title=track.title or other.title,
            artist=track.artist or other.artist,
            isrc=track.isrc or other.isrc,
            musicbrainz_recording_id=(
                track.musicbrainz_recording_id or other.musicbrainz_recording_id
            ),
            composer=track.composer or other.composer,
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
        producer=producer,
        engineer=engineer,
        mixer=mixer,
        ensemble=ensemble,
        orchestra=orchestra,
        tracks=new_tracks,
    )
