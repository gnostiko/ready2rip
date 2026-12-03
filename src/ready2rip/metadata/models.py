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
    isrc: str = ''
    # Track length from MusicBrainz (ms); 0 = unknown. Used to match the TOC.
    length_ms: int = 0
    # Unsynced lyrics (plain text) and optional LRC; filled by LRCLIB / manual.
    lyrics: str = ''
    lyrics_synced: str = ''
    lyrics_source: str = ''
    # MusicBrainz credits / classical (semicolon-separated people strings).
    composer: str = ''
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


def track_has_rich_credits(track: TrackMetadata | None) -> bool:
    """True when a track has any disclosure-worthy credit fields."""
    if track is None:
        return False
    return bool(
        (track.lyricist or '').strip()
        or (track.conductor or '').strip()
        or (track.work or '').strip()
        or (track.movement or '').strip()
        or int(track.movementnumber or 0) > 0
        or (track.producer or '').strip()
        or (track.engineer or '').strip()
        or (track.mixer or '').strip()
        or (track.performer or '').strip()
        or (track.ensemble or '').strip()
        or (track.orchestra or '').strip()
    )


def album_shows_credit_fields(album: AlbumMetadata | None) -> bool:
    """True when track UI should show the credits disclosure affordance."""
    if album is None:
        return False
    primary = (album.release_group_primary_type or '').strip().casefold()
    if primary == 'classical':
        return True
    # Whole-token match so "opera" does not hit unrelated genre strings.
    genre_tokens = {
        tok
        for raw in (album.genre or '').replace('/', ';').replace(',', ';').split(';')
        if (tok := raw.strip().casefold())
    }
    if genre_tokens & {'classical', 'opera', 'orchestral'}:
        return True
    if (album.producer or '').strip() or (album.engineer or '').strip():
        return True
    if (album.mixer or '').strip() or (album.ensemble or '').strip():
        return True
    if (album.orchestra or '').strip() or (album.style or '').strip():
        return True
    for track in album.tracks or []:
        if (track.composer or '').strip() or track_has_rich_credits(track):
            return True
    return False
