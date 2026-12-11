# SPDX-License-Identifier: GPL-3.0-or-later
"""MusicBrainz sort names, IDs, original date and media, in each tag format.

Names follow the MusicBrainz Picard tag mapping:
https://picard-docs.musicbrainz.org/en/latest/appendices/tag_mapping.html

=====================  ==================  ===========================  =======================
Value                  Vorbis / APEv2      ID3v2.4                      MP4
=====================  ==================  ===========================  =======================
Artist sort            ARTISTSORT          TSOP                         soar
Album artist sort      ALBUMARTISTSORT     TSO2                         soaa
Composer sort          COMPOSERSORT        TSOC                         soco
Recording ID           MUSICBRAINZ_TRACKID UFID (http://musicbrainz.org) MusicBrainz Track Id
Release track ID       …_RELEASETRACKID    TXXX:MusicBrainz Release…    MusicBrainz Release Track Id
Artist IDs             …_ARTISTID          TXXX:MusicBrainz Artist Id   MusicBrainz Artist Id
Album artist IDs       …_ALBUMARTISTID     TXXX:MusicBrainz Album …     MusicBrainz Album Artist Id
Disc ID                …_DISCID            TXXX:MusicBrainz Disc Id     MusicBrainz Disc Id
Original date          ORIGINALDATE        TDOR                         ORIGINALDATE
Original year          ORIGINALYEAR        (part of TDOR)               ORIGINALYEAR
Media                  MEDIA               TMED                         MEDIA
=====================  ==================  ===========================  =======================

MP4 freeform atoms live under ``----:com.apple.iTunes:``. Picard has no MP4 name
for the original date or year, so those reuse its Vorbis names.

Everything here is written whenever the data is present and is not tied to
Detailed Credits. Values that are not valid (a malformed ID, no date) are left
out and any earlier value is removed.
"""

from __future__ import annotations

from dataclasses import dataclass

from ready2rip.metadata.models import AlbumMetadata
from ready2rip.metadata.release_details import album_artist_ids, is_discid, is_mbid
from ready2rip.paths import track_meta_for
from ready2rip.tags.artists import (
    ARTIST_STYLE_FEAT,
    DEFAULT_ARTIST_STYLE,
    format_artists,
    normalize_artist_style,
    normalize_artists,
    split_artists,
)
from ready2rip.util import normalize_release_date

UFID_OWNER = 'http://musicbrainz.org'
MP4_FREEFORM_PREFIX = '----:com.apple.iTunes:'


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


@dataclass(frozen=True)
class _TextTag:
    """A text value that is a plain TXXX / freeform atom / Vorbis comment."""

    attr: str
    vorbis: str
    txxx: str  # ID3 TXXX description; '' when ID3 has no plain frame for it
    mp4: str  # freeform atom name; '' when MP4 has none


_TEXT_TAGS: tuple[_TextTag, ...] = (
    _TextTag(
        'release_track_id',
        'MUSICBRAINZ_RELEASETRACKID',
        'MusicBrainz Release Track Id',
        'MusicBrainz Release Track Id',
    ),
    _TextTag(
        'artist_ids', 'MUSICBRAINZ_ARTISTID', 'MusicBrainz Artist Id', 'MusicBrainz Artist Id'
    ),
    _TextTag(
        'album_artist_ids',
        'MUSICBRAINZ_ALBUMARTISTID',
        'MusicBrainz Album Artist Id',
        'MusicBrainz Album Artist Id',
    ),
    _TextTag('disc_id', 'MUSICBRAINZ_DISCID', 'MusicBrainz Disc Id', 'MusicBrainz Disc Id'),
    _TextTag('original_year', 'ORIGINALYEAR', '', 'ORIGINALYEAR'),
)

# attr, Vorbis comment, ID3v2.4 frame, MP4 atom
_SORT_TAGS: tuple[tuple[str, str, str, str], ...] = (
    ('artist_sort', 'ARTISTSORT', 'TSOP', 'soar'),
    ('album_artist_sort', 'ALBUMARTISTSORT', 'TSO2', 'soaa'),
    ('composer_sort', 'COMPOSERSORT', 'TSOC', 'soco'),
)

_VORBIS_RECORDING_ID = 'MUSICBRAINZ_TRACKID'
_MP4_RECORDING_ID = 'MusicBrainz Track Id'


# —— Values ——


def _sort_values(value: str | None, style: str) -> tuple[str, ...]:
    """Sort names laid out like the display names (multi-value, or one feat. string)."""
    names = split_artists(value)
    if not names:
        return ()
    if normalize_artist_style(style) == ARTIST_STYLE_FEAT:
        return (format_artists(value, ARTIST_STYLE_FEAT),)
    return tuple(names)


def _mbids(value: str | None) -> tuple[str, ...]:
    return tuple(i for i in split_artists(value) if is_mbid(i))


def musicbrainz_tags(
    album: AlbumMetadata | None,
    track_number: int = 0,
    *,
    style: str | None = DEFAULT_ARTIST_STYLE,
) -> MusicBrainzTags:
    """Values for *track_number* (0 = album-level image: no per-track IDs)."""
    if album is None:
        return MusicBrainzTags()
    track = track_meta_for(album, track_number) if track_number > 0 else None
    style = normalize_artist_style(style)

    album_ids = album_artist_ids(album)
    artist_sort_text = album.artist_sort
    artist_ids = album_ids
    if track is not None:
        track_artist = normalize_artists(track.artist)
        if track.artist_sort or track.musicbrainz_artist_ids:
            artist_sort_text = track.artist_sort
            artist_ids = _mbids(track.musicbrainz_artist_ids)
        elif track_artist and track_artist.casefold() != normalize_artists(album.artist).casefold():
            # A different artist than the album's: its sort name and ids are unknown.
            artist_sort_text = ''
            artist_ids = ()

    composer_sort = ()
    recording_id = release_track_id = ()
    if track is not None:
        if (track.composer or '').strip():
            composer_sort = _sort_values(track.composer_sort, DEFAULT_ARTIST_STYLE)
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


# —— Writers ——


def apply_vorbis(audio, values: MusicBrainzTags) -> None:
    """Vorbis comments, and WavPack's APEv2 (same names)."""
    for attr, key, _frame, _atom in _SORT_TAGS:
        _set_list(audio, key, getattr(values, attr))
    _set_list(audio, _VORBIS_RECORDING_ID, values.recording_id)
    for tag in _TEXT_TAGS:
        _set_list(audio, tag.vorbis, getattr(values, tag.attr))
    _set_list(audio, 'ORIGINALDATE', values.original_date)
    _set_list(audio, 'MEDIA', values.media)


def apply_id3(tags, values: MusicBrainzTags) -> None:
    """ID3v2.4 frames (MP3, and WAV / AIFF)."""
    from mutagen import id3
    from mutagen.id3 import TDOR, TMED, TXXX, UFID

    for attr, _key, frame, _atom in _SORT_TAGS:
        tags.delall(frame)
        names = getattr(values, attr)
        if names:
            tags.add(getattr(id3, frame)(encoding=3, text=list(names)))
    tags.delall(f'UFID:{UFID_OWNER}')
    if values.recording_id:
        tags.add(UFID(owner=UFID_OWNER, data=values.recording_id[0].encode('ascii')))
    for tag in _TEXT_TAGS:
        if not tag.txxx:
            continue
        tags.delall(f'TXXX:{tag.txxx}')
        found = getattr(values, tag.attr)
        if found:
            tags.add(TXXX(encoding=3, desc=tag.txxx, text=list(found)))
    # ID3v2.4 keeps the original year inside TDOR.
    tags.delall('TDOR')
    if values.original_date:
        tags.add(TDOR(encoding=3, text=list(values.original_date)))
    tags.delall('TMED')
    if values.media:
        tags.add(TMED(encoding=3, text=list(values.media)))


def apply_mp4(audio, values: MusicBrainzTags) -> None:
    """MP4 / M4A (AAC, ALAC): sort atoms plus ``com.apple.iTunes`` freeform atoms."""
    for attr, _key, _frame, atom in _SORT_TAGS:
        _set_list(audio, atom, getattr(values, attr))
    _set_freeform(audio, _MP4_RECORDING_ID, values.recording_id)
    for tag in _TEXT_TAGS:
        if tag.mp4:
            _set_freeform(audio, tag.mp4, getattr(values, tag.attr))
    _set_freeform(audio, 'ORIGINALDATE', values.original_date)
    _set_freeform(audio, 'MEDIA', values.media)


def _set_list(container, key: str, values: tuple[str, ...]) -> None:
    if values:
        container[key] = list(values)
    else:
        container.pop(key, None)


def _set_freeform(audio, name: str, values: tuple[str, ...]) -> None:
    from mutagen.mp4 import MP4FreeForm

    key = f'{MP4_FREEFORM_PREFIX}{name}'
    if values:
        audio[key] = [MP4FreeForm(v.encode('utf-8')) for v in values]
    elif key in audio:
        del audio[key]
