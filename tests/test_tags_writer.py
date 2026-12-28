# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for tag-field helpers (no audio files required)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.paths import track_isrc
from ready2rip.tags.writer import (
    TagWriter,
    _album_barcode,
    _album_date,
    _artist_names_for_tags,
    _is_compilation,
    _people_tag_values,
    _write_id3,
    _write_vorbis,
    tag_values,
)


def test_artist_names_follow_each_style() -> None:
    value = 'Main; Guest; Other'
    assert _artist_names_for_tags(value, style='separate') == [
        'Main',
        'Guest',
        'Other',
    ]
    assert _artist_names_for_tags(value, style='semicolon') == ['Main; Guest; Other']
    assert _artist_names_for_tags(value, style='slash') == [
        'Main',
        'Guest',
        'Other',
    ]
    assert _artist_names_for_tags(value, style='feat') == ['Main feat. Guest & Other']
    assert _artist_names_for_tags(value, style='feat_title') == ['Main']


def test_semicolon_artist_tag_is_not_resplit() -> None:
    album = AlbumMetadata(
        title='Album',
        artist='Main; Guest',
        tracks=[TrackMetadata(number=1, title='Song', artist='Main; Guest')],
    )
    values = tag_values(album, 1, artist_style='semicolon')
    assert values['artist'] == ('Main; Guest',)
    assert values['album_artist'] == ('Main; Guest',)
    assert values['artists'] == ('Main', 'Guest')
    assert values['album_artists'] == ('Main', 'Guest')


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


def test_id3_compilation_writes_tcmp_for_va() -> None:
    import pytest

    pytest.importorskip('mutagen')
    from mutagen.id3 import ID3, TCMP, TXXX

    tags = ID3()
    tags.add(TXXX(encoding=3, desc='COMPILATION', text=['1']))
    _write_id3(tags, tag_values(AlbumMetadata(artist='Various Artists'), 1))
    assert isinstance(tags['TCMP'], TCMP)
    assert list(tags['TCMP'].text) == ['1']
    # The old TXXX stand-in is not kept next to TCMP.
    assert not tags.getall('TXXX:COMPILATION')

    _write_id3(tags, tag_values(AlbumMetadata(artist='Radiohead'), 1))
    assert not tags.getall('TCMP')


@pytest.mark.parametrize('suffix', ['.wav', '.aiff', '.aif', '.mp3'])
def test_id3_pcm_container_writes_compilation(tmp_path: Path, suffix: str) -> None:
    """WAV/AIFF share MP3's VA compilation flag (regression)."""
    import shutil
    import subprocess

    pytest.importorskip('mutagen')
    from mutagen.id3 import ID3

    if shutil.which('ffmpeg') is None:
        pytest.skip('ffmpeg not available')
    path = tmp_path / f'01{suffix}'
    codec = {
        '.wav': ['-c:a', 'pcm_s16le'],
        '.aiff': ['-c:a', 'pcm_s16be'],
        '.aif': ['-c:a', 'pcm_s16be'],
        '.mp3': ['-c:a', 'libmp3lame'],
    }[suffix]
    cmd = [
        'ffmpeg',
        '-hide_banner',
        '-loglevel',
        'error',
        '-y',
        '-nostdin',
        '-f',
        'lavfi',
        '-i',
        'anullsrc=r=44100:cl=stereo',
        '-t',
        '0.2',
        *codec,
        str(path),
    ]
    if subprocess.run(cmd, check=False).returncode != 0 or not path.exists():
        pytest.skip(f'ffmpeg cannot encode {suffix}')

    TagWriter().write_album_tags(
        path,
        AlbumMetadata(title='Album', artist='Various Artists'),
        1,
    )
    if suffix == '.wav':
        from mutagen.wave import WAVE

        tags = WAVE(path).tags
    elif suffix in {'.aiff', '.aif'}:
        from mutagen.aiff import AIFF

        tags = AIFF(path).tags
    else:
        tags = ID3(path)
    assert tags is not None
    assert list(tags['TCMP'].text) == ['1']


def test_vorbis_writes_date_barcode_isrc() -> None:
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
    _write_vorbis(audio, tag_values(album, 1, total_tracks=10, tag_detail='complete'))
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
    # Release Details fields are written; non-UUID IDs are not.
    assert audio['RELEASECOUNTRY'] == ['GB']
    assert 'MUSICBRAINZ_ALBUMID' not in audio
    # Malformed IDs are not written, and nothing is invented for missing values.
    assert 'MEDIA' not in audio
    assert 'MUSICBRAINZ_TRACKID' not in audio
    assert 'MUSICBRAINZ_DISCID' not in audio


def test_vorbis_writes_credits_and_classical() -> None:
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
    _write_vorbis(audio, tag_values(album, 1, total_tracks=4, tag_detail='complete'))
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


def test_vorbis_standard_clears_complete_extras() -> None:
    audio: dict[str, list[str]] = {
        'WORK': ['W'],
        'PRODUCER': ['P'],
        'PERFORMER': ['Miles Davis (trumpet)'],
        'STYLE': ['Bop'],
        'SHOWMOVEMENT': ['1'],
        'COMPOSER': ['Bach'],
    }
    album = AlbumMetadata(
        title='Album',
        artist='A',
        style='Should not write',
        tracks=[
            TrackMetadata(
                number=1,
                composer='Bach',
                work='Should not write',
                producer='Should not write',
                performer='Should not write',
            )
        ],
    )
    _write_vorbis(audio, tag_values(album, 1, tag_detail='standard'))
    assert audio['COMPOSER'] == ['Bach']
    assert 'WORK' not in audio
    assert 'PRODUCER' not in audio
    assert 'PERFORMER' not in audio
    # Style is a genre shown in Release Details: written regardless.
    assert audio['STYLE'] == ['Should not write']
    assert 'SHOWMOVEMENT' not in audio


def test_vorbis_encoder_and_encoded_by() -> None:
    audio: dict[str, list[str]] = {}
    album = AlbumMetadata(title='Album', artist='A')
    _write_vorbis(audio, tag_values(album, 1, encoder='flac 1.4.3', encoded_by='ready2rip 0.4.65'))
    assert audio['ENCODER'] == ['flac 1.4.3']
    assert audio['ENCODED-BY'] == ['ready2rip 0.4.65']
    assert 'COMMENT' not in audio

    _write_vorbis(audio, tag_values(album, 1, encoder='ffmpeg (libmp3lame)', encoded_by=None))
    assert audio['ENCODER'] == ['ffmpeg (libmp3lame)']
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


def test_vorbis_clears_empty_album_fields_and_credits() -> None:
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
    _write_vorbis(audio, tag_values(AlbumMetadata(title='Album', artist='A'), 1))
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


def test_vorbis_image_mode_omits_track_and_isrc() -> None:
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
    _write_vorbis(audio, tag_values(album, 1, image=True))
    assert audio['TITLE'] == ['Whole Album']
    assert audio['DATE'] == ['2001']
    assert audio['BARCODE'] == ['0123456789012']
    assert 'TRACKNUMBER' not in audio
    assert 'ISRC' not in audio


def test_wav_and_aiff_tagging_errors_are_raised_like_other_formats(tmp_path) -> None:
    import pytest

    album = AlbumMetadata(title='Album', artist='A')
    for suffix in ('.wav', '.aiff'):
        broken = tmp_path / f'broken{suffix}'
        broken.write_bytes(b'this is not an audio file')
        with pytest.raises(Exception):  # noqa: B017 - whatever mutagen reports
            TagWriter().write_album_tags(broken, album, 1)
