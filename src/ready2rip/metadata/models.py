# SPDX-License-Identifier: GPL-3.0-or-later
"""Metadata datamodels (no network I/O)."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class TrackMetadata:
    number: int
    title: str = ''
    artist: str = ''
    musicbrainz_recording_id: str = ''
    # MusicBrainz release-track id (the track on this release, not the recording).
    musicbrainz_track_id: str = ''
    isrc: str = ''
    # MusicBrainz artist sort names and ids for ``artist``; semicolon-joined and
    # in the same order. Cleared when the user edits the artist.
    artist_sort: str = ''
    musicbrainz_artist_ids: str = ''
    # Track length from MusicBrainz (ms); 0 = unknown. Used to match the TOC.
    length_ms: int = 0
    # Unsynced lyrics (plain text) and optional LRC; filled by LRCLIB / manual.
    lyrics: str = ''
    lyrics_synced: str = ''
    lyrics_source: str = ''
    # MusicBrainz credits / classical (semicolon-separated people strings).
    composer: str = ''
    # MusicBrainz sort names for ``composer`` (same order, semicolon-joined).
    composer_sort: str = ''
    lyricist: str = ''
    conductor: str = ''
    work: str = ''
    movement: str = ''
    movementnumber: int = 0  # 0 = unset
    movementtotal: int = 0  # 0 = unset
    showmovement: bool = False
    # Production / performance credits (rich credits).
    producer: str = ''
    engineer: str = ''
    mixer: str = ''
    # PERFORMER values already include "Name (instrument)" form.
    performer: str = ''
    ensemble: str = ''
    orchestra: str = ''


@dataclass
class AlbumMetadata:
    """Normalized album/release metadata used by the tagger."""

    title: str = ''
    artist: str = ''
    date: str = ''
    genre: str = ''
    # Secondary / finer genres (STYLE tag); semicolon-joined for UI/cache.
    style: str = ''
    barcode: str = ''
    label: str = ''
    catalog_number: str = ''
    musicbrainz_release_id: str = ''
    musicbrainz_release_group_id: str = ''
    # MusicBrainz Disc ID this metadata is attached to (empty when MusicBrainz does
    # not list the inserted disc on the release).
    discid: str = ''
    tracks: list[TrackMetadata] = field(default_factory=list)
    cover_url: str = ''
    source: str = ''  # musicbrainz | cd-text | manual
    country: str = ''
    status: str = ''
    disambiguation: str = ''
    medium_count: int = 1
    medium_position: int = 1
    # MB release-group secondary type Compilation, or the user's own choice when
    # ``compilation_manual`` is set. Otherwise the effective state is detected
    # (see metadata.release_details.compilation_effective).
    compilation: bool = False
    # True once the user flipped the Compilation switch: detection stops.
    compilation_manual: bool = False
    # MusicBrainz id of the release's first credited artist (Various Artists check).
    musicbrainz_album_artist_id: str = ''
    # Sort names and MusicBrainz ids of every credited album artist, in the order
    # of ``artist`` (semicolon-joined). Cleared when the user edits the artist.
    artist_sort: str = ''
    musicbrainz_album_artist_ids: str = ''
    # First release date of the release group (YYYY, YYYY-MM or YYYY-MM-DD).
    original_date: str = ''
    # Medium format of the disc, e.g. "CD" or "12\" Vinyl" (MusicBrainz).
    media: str = ''
    # Release-group primary type from MusicBrainz (e.g. Album, Classical).
    release_group_primary_type: str = ''
    # Album-level production / group credits (fill track gaps at tag time).
    producer: str = ''
    engineer: str = ''
    mixer: str = ''
    ensemble: str = ''
    orchestra: str = ''

    @property
    def display_label(self) -> str:
        bits = [self.artist or 'Unknown Artist', self.title or 'Unknown Album']
        extra = []
        if self.date:
            extra.append(self.date[:4] if len(self.date) >= 4 else self.date)
        if self.genre:
            extra.append(self.genre)
        if self.country:
            extra.append(self.country)
        if self.disambiguation:
            extra.append(self.disambiguation)
        if self.status and self.status.lower() != 'official':
            extra.append(self.status)
        if extra:
            return f'{" – ".join(bits)} ({", ".join(extra)})'
        return ' – '.join(bits)
