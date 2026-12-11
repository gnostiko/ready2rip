# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for tag-field helpers (no audio files required)."""

from __future__ import annotations

from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.paths import track_isrc
from ready2rip.tags.writer import (
    TagWriter,
    _album_barcode,
    _album_date,
    _apply_id3_compilation,
    _artist_names_for_tags,
    _is_compilation,
    _people_tag_values,
)


def test_artist_names_multi_value_and_feat() -> None:
    value = 'Main; Guest; Other'
    assert _artist_names_for_tags(value, style='semicolon') == [
        'Main',
        'Guest',
        'Other',
    ]
    assert _artist_names_for_tags(value, style='slash') == [
        'Main',
        'Guest',
        'Other',
    ]
    assert _artist_names_for_tags(value, style='feat') == ['Main feat. Guest & Other']


def test_people_tag_values_never_keeps_semicolon_blob() -> None:
    assert _people_tag_values(['Main; Guest', 'Other']) == [
        'Main',
        'Guest',
        'Other',
    ]
    assert _people_tag_values('A; B') == ['A', 'B']
    assert _people_tag_values(['Solo']) == ['Solo']


def test_is_compilation_various_artists() -> None:
    assert _is_compilation(AlbumMetadata(artist='Various Artists'))
    assert _is_compilation(AlbumMetadata(artist='VA'))
    assert not _is_compilation(AlbumMetadata(artist='Radiohead'))
    assert _is_compilation(AlbumMetadata(artist='Some Artist', compilation=True))


def test_apply_id3_compilation_writes_tcmp_for_va() -> None:
    import pytest

    pytest.importorskip('mutagen')
    from mutagen.id3 import TCMP

    class _Tags:
        def __init__(self) -> None:
            self.frames: dict[str, object] = {}

        def delall(self, key: str) -> None:
            self.frames.pop(key, None)
            # Also drop TXXX:COMPILATION-style keys used by the helper.
            for existing in list(self.frames):
                if existing == key or existing.startswith(f'{key}:'):
                    self.frames.pop(existing, None)

        def add(self, frame) -> None:
            self.frames[getattr(frame, 'FrameID', type(frame).__name__)] = frame

    tags = _Tags()
    _apply_id3_compilation(tags, AlbumMetadata(artist='Various Artists'))
    assert 'TCMP' in tags.frames
    assert list(tags.frames['TCMP'].text) == ['1']  # type: ignore[attr-defined]
    assert isinstance(tags.frames['TCMP'], TCMP)

    _apply_id3_compilation(tags, AlbumMetadata(artist='Radiohead'))
    assert 'TCMP' not in tags.frames


def test_id3_pcm_container_writes_compilation() -> None:
    """WAV/AIFF share MP3's VA compilation flag (regression)."""
    import inspect

    from ready2rip.tags import writer

    # MP3, WAV and AIFF all go through the one ID3 helper that writes the flag.
    assert '_apply_id3_compilation' in inspect.getsource(writer._fill_id3_tags)
    assert '_fill_id3_tags' in inspect.getsource(TagWriter._tag_id3_pcm_container)
    assert '_fill_id3_tags' in inspect.getsource(TagWriter._tag_mp3)


def test_apply_vorbis_writes_date_barcode_isrc() -> None:
    audio: dict[str, list[str]] = {}
    album = AlbumMetadata(
        title='Album',
        artist='A; B',
        date='1997-06-16',
        genre='Rock',
        label='Label',
        barcode='0123456789012',
        catalog_number='CAT',
        country='GB',
        discid='disc',
        musicbrainz_release_id='rel-id',
        musicbrainz_release_group_id='rg-id',
        medium_position=2,
        medium_count=3,
        tracks=[
            TrackMetadata(
                number=1,
                title='Song',
                artist='A; B',
                musicbrainz_recording_id='rec-id',
                isrc='USRC17607839',
            )
        ],
    )
    TagWriter()._apply_vorbis(
        audio,
        title='Song',
        artists=['A', 'B'],
        album='Album',
        album_artists=['A', 'B'],
        track_number=1,
        total_tracks=10,
        album_meta=album,
    )
    assert audio['TITLE'] == ['Song']
    assert audio['ARTIST'] == ['A', 'B']
    assert audio['ALBUM'] == ['Album']
    assert audio['ALBUMARTIST'] == ['A', 'B']
    assert audio['TRACKNUMBER'] == ['1']
    assert audio['TRACKTOTAL'] == ['10']
    assert audio['DISCNUMBER'] == ['2']
    assert audio['DISCTOTAL'] == ['3']
    assert audio['GENRE'] == ['Rock']
    assert audio['LABEL'] == ['Label']
    assert audio['DATE'] == ['1997-06-16']
    assert audio['BARCODE'] == ['0123456789012']
    assert audio['ISRC'] == ['USRC17607839']
    assert audio['CATALOGNUMBER'] == ['CAT']
    # Release Details fields are written (Picard names); non-UUID IDs are not.
    assert audio['RELEASECOUNTRY'] == ['GB']
    assert 'MUSICBRAINZ_ALBUMID' not in audio
    # Malformed IDs are not written, and nothing is invented for missing values.
    assert 'MEDIA' not in audio
    assert 'MUSICBRAINZ_TRACKID' not in audio
    assert 'MUSICBRAINZ_DISCID' not in audio


def test_apply_vorbis_writes_credits_and_classical() -> None:
    audio: dict[str, list[str]] = {}
    album = AlbumMetadata(
        title='Album',
        artist='Orchestra',
        catalog_number='DG-123',
        style='Chamber Music; Romantic',
        producer='Walter Legge',
        tracks=[
            TrackMetadata(
                number=1,
                title='I. Allegro',
                artist='Orchestra',
                composer='Beethoven; Someone',
                lyricist='',
                conductor='Karajan',
                work='Symphony no. 5',
                movement='I. Allegro',
                movementnumber=1,
                movementtotal=4,
                showmovement=True,
                performer='Anne-Sophie Mutter (violin)',
            )
        ],
    )
    TagWriter()._apply_vorbis(
        audio,
        title='I. Allegro',
        artists=['Orchestra'],
        album='Album',
        album_artists=['Orchestra'],
        track_number=1,
        total_tracks=4,
        album_meta=album,
        composer='Beethoven; Someone',
        conductor='Karajan',
        work='Symphony no. 5',
        movement='I. Allegro',
        movementnumber=1,
        movementtotal=4,
        showmovement=True,
        producer='Walter Legge',
        performer='Anne-Sophie Mutter (violin)',
        style='Chamber Music; Romantic',
        rich_credits=True,
    )
    assert audio['COMPOSER'] == ['Beethoven', 'Someone']
    assert audio['CONDUCTOR'] == ['Karajan']
    assert audio['WORK'] == ['Symphony no. 5']
    assert audio['SHOWMOVEMENT'] == ['1']
    assert audio['MOVEMENTNAME'] == ['I. Allegro']
    assert audio['MOVEMENT'] == ['1']
    assert audio['MOVEMENTTOTAL'] == ['4']
    assert audio['PRODUCER'] == ['Walter Legge']
    assert audio['PERFORMER'] == ['Anne-Sophie Mutter (violin)']
    assert audio['STYLE'] == ['Chamber Music', 'Romantic']
    assert audio['CATALOGNUMBER'] == ['DG-123']
    assert 'COPYRIGHT' not in audio


def test_apply_vorbis_rich_credits_off_clears_extras() -> None:
    audio: dict[str, list[str]] = {
        'WORK': ['W'],
        'PRODUCER': ['P'],
        'PERFORMER': ['Miles Davis (trumpet)'],
        'STYLE': ['Bop'],
        'SHOWMOVEMENT': ['1'],
        'COMPOSER': ['Bach'],
    }
    TagWriter()._apply_vorbis(
        audio,
        title='Song',
        artists=['A'],
        album='Album',
        album_artists=['A'],
        track_number=1,
        total_tracks=1,
        album_meta=AlbumMetadata(title='Album', artist='A'),
        composer='Bach',
        work='Should not write',
        producer='Should not write',
        performer='Should not write',
        style='Should not write',
        rich_credits=False,
    )
    assert audio['COMPOSER'] == ['Bach']
    assert 'WORK' not in audio
    assert 'PRODUCER' not in audio
    assert 'PERFORMER' not in audio
    # Style is a genre shown in Release Details: written regardless.
    assert audio['STYLE'] == ['Should not write']
    assert 'SHOWMOVEMENT' not in audio


def test_apply_vorbis_encoder_and_encoded_by() -> None:
    audio: dict[str, list[str]] = {}
    TagWriter()._apply_vorbis(
        audio,
        title='Song',
        artists=['A'],
        album='Album',
        album_artists=['A'],
        track_number=1,
        total_tracks=1,
        album_meta=AlbumMetadata(title='Album', artist='A'),
        encoder='flac 1.4.3',
        encoded_by='ready2rip 0.4.65',
    )
    assert audio['ENCODER'] == ['flac 1.4.3']
    assert audio['ENCODED-BY'] == ['ready2rip 0.4.65']
    assert 'COMMENT' not in audio

    TagWriter()._apply_vorbis(
        audio,
        title='Song',
        artists=['A'],
        album='Album',
        album_artists=['A'],
        track_number=1,
        total_tracks=1,
        album_meta=AlbumMetadata(title='Album', artist='A'),
        encoder='LAME 3.100',
        encoded_by=None,
    )
    assert audio['ENCODER'] == ['LAME 3.100']
    assert 'ENCODED-BY' not in audio
    assert 'COMMENT' not in audio


def test_date_barcode_isrc_helpers() -> None:
    album = AlbumMetadata(
        date='1997',
        barcode='0123456789012',
        tracks=[TrackMetadata(number=1, isrc='usrc17607839')],
    )
    assert _album_date(album) == '1997'
    assert _album_barcode(album) == '0123456789012'
    assert track_isrc(album, 1) == 'USRC17607839'
    assert _album_barcode(AlbumMetadata(barcode='123')) == ''
    assert track_isrc(AlbumMetadata(tracks=[]), 1) == ''


def test_apply_vorbis_clears_empty_album_fields_and_credits() -> None:
    audio: dict[str, list[str]] = {
        'GENRE': ['Rock'],
        'LABEL': ['Old'],
        'DATE': ['1990'],
        'BARCODE': ['0123456789012'],
        'CATALOGNUMBER': ['OLD'],
        'COMPILATION': ['1'],
        'COMPOSER': ['X'],
        'WORK': ['W'],
        'MOVEMENTNAME': ['M'],
        'MOVEMENT': ['1'],
        'MOVEMENTTOTAL': ['4'],
        'SHOWMOVEMENT': ['1'],
    }
    TagWriter()._apply_vorbis(
        audio,
        title='Song',
        artists=['A'],
        album='Album',
        album_artists=['A'],
        track_number=1,
        total_tracks=1,
        album_meta=AlbumMetadata(title='Album', artist='A'),
        composer='',
        work='',
        movement='',
        movementnumber=0,
        movementtotal=0,
        showmovement=False,
        rich_credits=True,
    )
    assert 'GENRE' not in audio
    assert 'LABEL' not in audio
    assert 'DATE' not in audio
    assert 'BARCODE' not in audio
    assert 'CATALOGNUMBER' not in audio
    assert 'COMPILATION' not in audio
    assert 'COMPOSER' not in audio
    assert 'WORK' not in audio
    assert 'MOVEMENTNAME' not in audio
    assert 'MOVEMENT' not in audio
    assert 'MOVEMENTTOTAL' not in audio
    assert 'SHOWMOVEMENT' not in audio


def test_is_compilation_va_not_sticky_without_flag() -> None:
    # Editing away from VA clears compilation when the RG flag is unset.
    assert not _is_compilation(AlbumMetadata(artist='Radiohead', compilation=False))
    assert _is_compilation(AlbumMetadata(artist='Radiohead', compilation=True))


def test_apply_vorbis_image_mode_omits_track_and_isrc() -> None:
    audio: dict[str, list[str]] = {
        'TRACKNUMBER': ['1'],
        'ISRC': ['USRC17607839'],
    }
    album = AlbumMetadata(
        title='Whole Album',
        artist='Band',
        date='2001',
        barcode='0123456789012',
        tracks=[TrackMetadata(number=1, title='Song One', artist='Band', isrc='USRC17607839')],
    )
    TagWriter()._apply_vorbis(
        audio,
        title='Whole Album',
        artists=['Band'],
        album='Whole Album',
        album_artists=['Band'],
        track_number=0,
        total_tracks=None,
        album_meta=album,
    )
    assert audio['TITLE'] == ['Whole Album']
    assert audio['DATE'] == ['2001']
    assert audio['BARCODE'] == ['0123456789012']
    assert 'TRACKNUMBER' not in audio
    assert 'ISRC' not in audio
