# SPDX-License-Identifier: GPL-3.0-or-later
"""Sort names, MusicBrainz IDs, original date and media tags."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from ready2rip.metadata.album_edit import gap_fill_album, set_album_artist, set_track_credits
from ready2rip.metadata.mb_credits import credits_from_recording
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.metadata.providers import MusicBrainzProvider
from ready2rip.tags.mb_tags import MusicBrainzTags, musicbrainz_tags
from ready2rip.tags.writer import TagWriter

RELEASE = '3f1d2b8e-6c0a-4b55-9a51-0d6c8e2f7a10'
GROUP = 'a7c4e0d2-1b9f-4f3e-8a2c-5e6d7f8091ab'
BEATLES = 'b10bbbfc-cf9e-42e0-be17-e2c3e1d2600d'
CLAPTON = '618b6900-0618-4f1e-b835-bccb17f84294'
RECORDING = '11111111-2222-4333-8444-555555555555'
RELEASE_TRACK = '66666666-7777-4888-8999-aaaaaaaaaaaa'
DISC = 'Wn8eRBtfLDfM0qjYPdxrz.Zjs_U-'


def _album(**kw) -> AlbumMetadata:
    base = dict(
        title='Abbey Road',
        artist='The Beatles; Eric Clapton',
        artist_sort='Beatles, The; Clapton, Eric',
        musicbrainz_album_artist_id=BEATLES,
        musicbrainz_album_artist_ids=f'{BEATLES}; {CLAPTON}',
        date='2009-09-09',
        original_date='1969-09-26',
        media='CD',
        discid=DISC,
        musicbrainz_release_id=RELEASE,
        musicbrainz_release_group_id=GROUP,
        tracks=[
            TrackMetadata(
                number=1,
                title='Something',
                artist='The Beatles',
                artist_sort='Beatles, The',
                musicbrainz_artist_ids=BEATLES,
                musicbrainz_recording_id=RECORDING,
                musicbrainz_track_id=RELEASE_TRACK,
                composer='George Harrison',
                composer_sort='Harrison, George',
            ),
            TrackMetadata(number=2, title='Here Comes the Sun', artist='Eric Clapton'),
        ],
    )
    base.update(kw)
    return AlbumMetadata(**base)


# —— Values ——


def test_track_values_use_the_track_artist() -> None:
    got = musicbrainz_tags(_album(), 1)
    assert got.artist_sort == ('Beatles, The',)
    assert got.album_artist_sort == ('Beatles, The', 'Clapton, Eric')
    assert got.composer_sort == ('Harrison, George',)
    assert got.recording_id == (RECORDING,)
    assert got.release_track_id == (RELEASE_TRACK,)
    assert got.artist_ids == (BEATLES,)
    assert got.album_artist_ids == (BEATLES, CLAPTON)
    assert got.disc_id == (DISC,)
    assert (got.original_date, got.original_year) == (('1969-09-26',), ('1969',))
    assert got.media == ('CD',)


def test_track_by_the_album_artist_falls_back_to_the_album_values() -> None:
    album = _album(
        artist='Radiohead',
        artist_sort='Radiohead',
        musicbrainz_album_artist_ids=BEATLES,
        tracks=[TrackMetadata(number=1, title='Airbag', artist='radiohead')],
    )
    got = musicbrainz_tags(album, 1)
    assert got.artist_sort == ('Radiohead',) and got.artist_ids == (BEATLES,)


def test_track_by_another_artist_gets_no_borrowed_sort_name_or_ids() -> None:
    got = musicbrainz_tags(_album(), 2)
    assert got.artist_sort == () and got.artist_ids == ()
    # Album-level values do not depend on the track.
    assert got.album_artist_sort == ('Beatles, The', 'Clapton, Eric')
    assert got.album_artist_ids == (BEATLES, CLAPTON)


def _track_with_ids_only(artist: str) -> AlbumMetadata:
    return _album(
        artist='Radiohead',
        artist_sort='Radiohead',
        musicbrainz_album_artist_ids=BEATLES,
        tracks=[TrackMetadata(number=1, artist=artist, musicbrainz_artist_ids=BEATLES)],
    )


def test_track_ids_without_a_sort_name_use_the_album_sort_for_the_same_artist() -> None:
    for artist in ('Radiohead', 'radiohead', ''):
        got = musicbrainz_tags(_track_with_ids_only(artist), 1)
        assert got.artist_sort == ('Radiohead',), artist
        assert got.artist_ids == (BEATLES,)


def test_track_ids_without_a_sort_name_leave_it_empty_for_another_artist() -> None:
    got = musicbrainz_tags(_track_with_ids_only('Thom Yorke'), 1)
    assert got.artist_sort == ()
    assert got.artist_ids == (BEATLES,)


def test_a_track_sort_name_is_never_replaced_by_the_album_one() -> None:
    album = _track_with_ids_only('Radiohead')
    album.tracks[0].artist_sort = 'Radiohead, The'
    assert musicbrainz_tags(album, 1).artist_sort == ('Radiohead, The',)


def test_track_sort_without_ids_keeps_album_ids_for_the_same_artist() -> None:
    album = _album(
        artist='Radiohead',
        artist_sort='Radiohead',
        musicbrainz_album_artist_ids=BEATLES,
        tracks=[
            TrackMetadata(number=1, artist='radiohead', artist_sort='Radiohead, The'),
            TrackMetadata(number=2, artist='', artist_sort='Radiohead, The'),
        ],
    )
    for number in (1, 2):
        got = musicbrainz_tags(album, number)
        assert got.artist_sort == ('Radiohead, The',), number
        assert got.artist_ids == (BEATLES,), number


def test_track_sort_without_ids_clears_ids_for_another_artist() -> None:
    album = _album(
        artist='Radiohead',
        artist_sort='Radiohead',
        musicbrainz_album_artist_ids=BEATLES,
        tracks=[TrackMetadata(number=1, artist='Thom Yorke', artist_sort='Yorke, Thom')],
    )
    got = musicbrainz_tags(album, 1)
    assert got.artist_sort == ('Yorke, Thom',)
    assert got.artist_ids == ()


def test_feat_style_writes_one_sort_string_like_the_names() -> None:
    got = musicbrainz_tags(_album(), 0, style='feat')
    assert got.album_artist_sort == ('Beatles, The feat. Clapton, Eric',)
    assert got.album_artist_ids == (BEATLES, CLAPTON)


def test_sort_names_follow_each_artist_style() -> None:
    album = _album()
    assert musicbrainz_tags(album, 0, style='separate').album_artist_sort == (
        'Beatles, The',
        'Clapton, Eric',
    )
    assert musicbrainz_tags(album, 0, style='semicolon').album_artist_sort == (
        'Beatles, The; Clapton, Eric',
    )
    assert musicbrainz_tags(album, 0, style='feat_title').album_artist_sort == ('Beatles, The',)
    assert musicbrainz_tags(album, 0, style='slash').album_artist_sort == (
        'Beatles, The',
        'Clapton, Eric',
    )


def test_sort_names_off_clears_sorts_but_keeps_ids() -> None:
    """Sort Names is applied in tag_values; musicbrainz_tags always returns sorts."""
    from ready2rip.tags.writer import tag_values

    on = tag_values(_album(), 1, tag_detail='complete', sort_names=True)
    off = tag_values(_album(), 1, tag_detail='complete', sort_names=False)
    assert on['artist_sort'] and on['album_artist_sort'] and on['composer_sort']
    assert (
        off['artist_sort'] == () and off['album_artist_sort'] == () and off['composer_sort'] == ()
    )
    assert off['recording_id'] == on['recording_id']
    assert off['release_track_id'] == on['release_track_id']
    assert off['artist_ids'] == on['artist_ids']
    assert off['album_artist_ids'] == on['album_artist_ids']
    assert off['disc_id'] == on['disc_id']
    assert off['original_date'] == on['original_date']
    assert off['original_year'] == on['original_year']
    assert off['media'] == on['media']


def test_album_image_has_no_per_track_values() -> None:
    got = musicbrainz_tags(_album(), 0)
    assert got.recording_id == () and got.release_track_id == () and got.composer_sort == ()
    assert got.artist_sort == ('Beatles, The', 'Clapton, Eric')
    assert got.disc_id == (DISC,) and got.media == ('CD',)


def test_malformed_values_are_left_out() -> None:
    album = _album(
        discid='short',
        original_date='soon',
        media='  ',
        musicbrainz_album_artist_ids='nope; also-nope',
        musicbrainz_album_artist_id='',
        tracks=[TrackMetadata(number=1, musicbrainz_recording_id='x', musicbrainz_track_id='y')],
    )
    assert musicbrainz_tags(album, 1) == MusicBrainzTags(
        album_artist_sort=('Beatles, The', 'Clapton, Eric'),
        artist_sort=('Beatles, The', 'Clapton, Eric'),
    )
    assert musicbrainz_tags(None, 1) == MusicBrainzTags()


def test_older_cached_album_keeps_its_single_artist_id() -> None:
    album = _album(
        artist='The Beatles',
        musicbrainz_album_artist_ids='',
        tracks=[TrackMetadata(number=1, title='Something')],
    )
    assert musicbrainz_tags(album, 1).album_artist_ids == (BEATLES,)
    # With several artists the lone id could belong to any of them.
    several = _album(musicbrainz_album_artist_ids='', tracks=album.tracks)
    assert musicbrainz_tags(several, 1).album_artist_ids == ()


def test_original_year_and_date_follow_the_partial_date() -> None:
    got = musicbrainz_tags(_album(original_date='1969'), 1)
    assert got.original_date == ('1969',) and got.original_year == ('1969',)
    assert musicbrainz_tags(_album(original_date='1969/9'), 1).original_date == ('1969-09',)


# —— Real files, one per format ——

CODECS = {
    '.flac': ['-c:a', 'flac'],
    '.opus': ['-c:a', 'libopus'],
    '.ogg': ['-c:a', 'libvorbis'],
    '.mp3': ['-c:a', 'libmp3lame'],
    '.m4a': ['-c:a', 'aac'],
    '.alac.m4a': ['-c:a', 'alac'],
    '.wav': ['-c:a', 'pcm_s16le'],
    '.aiff': ['-c:a', 'pcm_s16be'],
    '.wv': ['-c:a', 'wavpack'],
}


def _encode(tmp_path: Path, kind: str) -> Path:
    if shutil.which('ffmpeg') is None:
        pytest.skip('ffmpeg not available')
    path = tmp_path / f'01{kind}'
    cmd = [
        'ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-nostdin',
        '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo', '-t', '0.3',
        *CODECS[kind], str(path),
    ]  # fmt: skip
    if subprocess.run(cmd, check=False).returncode != 0 or not path.exists():
        pytest.skip(f'ffmpeg cannot encode {kind}')
    return path


VORBIS_EXPECTED = {
    'ARTISTSORT': ['Beatles, The'],
    'ALBUMARTISTSORT': ['Beatles, The', 'Clapton, Eric'],
    'COMPOSERSORT': ['Harrison, George'],
    'MUSICBRAINZ_TRACKID': [RECORDING],
    'MUSICBRAINZ_RELEASETRACKID': [RELEASE_TRACK],
    'MUSICBRAINZ_ARTISTID': [BEATLES],
    'MUSICBRAINZ_ALBUMARTISTID': [BEATLES, CLAPTON],
    'MUSICBRAINZ_DISCID': [DISC],
    'ORIGINALDATE': ['1969-09-26'],
    'ORIGINALYEAR': ['1969'],
    'MEDIA': ['CD'],
}


@pytest.mark.parametrize('kind', ['.flac', '.opus', '.ogg', '.wv'])
def test_vorbis_style_fields(tmp_path: Path, kind: str) -> None:
    mutagen = pytest.importorskip('mutagen')
    path = _encode(tmp_path, kind)
    TagWriter().write_album_tags(path, _album(), 1, tag_detail='complete')
    audio = mutagen.File(path)
    for key, value in VORBIS_EXPECTED.items():
        assert list(audio[key]) == value, key
    # The existing IDs are still written once each, not duplicated.
    assert list(audio['MUSICBRAINZ_ALBUMID']) == [RELEASE]
    assert list(audio['MUSICBRAINZ_RELEASEGROUPID']) == [GROUP]


def test_mp3_fields(tmp_path: Path) -> None:
    id3 = pytest.importorskip('mutagen.id3')
    path = _encode(tmp_path, '.mp3')
    TagWriter().write_album_tags(path, _album(), 1, tag_detail='complete')
    tags = id3.ID3(path)
    _check_id3(tags)
    assert tags.version[1] == 4


@pytest.mark.parametrize('kind', ['.wav', '.aiff'])
def test_pcm_container_id3_fields(tmp_path: Path, kind: str) -> None:
    pytest.importorskip('mutagen')
    path = _encode(tmp_path, kind)
    TagWriter().write_album_tags(path, _album(), 1, tag_detail='complete')
    if kind == '.wav':
        from mutagen.wave import WAVE

        tags = WAVE(path).tags
    else:
        from mutagen.aiff import AIFF

        tags = AIFF(path).tags
    _check_id3(tags)


def _check_id3(tags) -> None:
    def text(frame: str) -> list[str]:
        return [str(t) for t in tags.getall(frame)[0].text]

    assert text('TSOP') == ['Beatles, The']
    assert text('TSO2') == ['Beatles, The', 'Clapton, Eric']
    assert text('TSOC') == ['Harrison, George']
    ufid = tags.getall('UFID:http://musicbrainz.org')[0]
    assert ufid.owner == 'http://musicbrainz.org' and ufid.data == RECORDING.encode()
    assert text('TXXX:MusicBrainz Release Track Id') == [RELEASE_TRACK]
    assert text('TXXX:MusicBrainz Artist Id') == [BEATLES]
    assert text('TXXX:MusicBrainz Album Artist Id') == [BEATLES, CLAPTON]
    assert text('TXXX:MusicBrainz Disc Id') == [DISC]
    assert text('TDOR') == ['1969-09-26']
    assert text('TMED') == ['CD']
    assert text('TXXX:MusicBrainz Album Id') == [RELEASE]
    assert text('TXXX:MusicBrainz Release Group Id') == [GROUP]


@pytest.mark.parametrize('kind', ['.m4a', '.alac.m4a'])
def test_mp4_fields(tmp_path: Path, kind: str) -> None:
    mp4 = pytest.importorskip('mutagen.mp4')
    path = _encode(tmp_path, kind)
    TagWriter().write_album_tags(path, _album(), 1, tag_detail='complete')
    tags = mp4.MP4(path).tags

    def freeform(name: str) -> list[str]:
        return [bytes(v).decode('utf-8') for v in tags[f'----:com.apple.iTunes:{name}']]

    assert tags['soar'] == ['Beatles, The']
    assert tags['soaa'] == ['Beatles, The', 'Clapton, Eric']
    assert tags['soco'] == ['Harrison, George']
    assert freeform('MusicBrainz Track Id') == [RECORDING]
    assert freeform('MusicBrainz Release Track Id') == [RELEASE_TRACK]
    assert freeform('MusicBrainz Artist Id') == [BEATLES]
    assert freeform('MusicBrainz Album Artist Id') == [BEATLES, CLAPTON]
    assert freeform('MusicBrainz Disc Id') == [DISC]
    assert freeform('ORIGINALDATE') == ['1969-09-26']
    assert freeform('ORIGINALYEAR') == ['1969']
    assert freeform('MEDIA') == ['CD']
    assert freeform('MusicBrainz Album Id') == [RELEASE]
    assert freeform('MusicBrainz Release Group Id') == [GROUP]


def test_flac_feat_style_and_album_image(tmp_path: Path) -> None:
    flac = pytest.importorskip('mutagen.flac')
    path = _encode(tmp_path, '.flac')
    TagWriter().write_album_tags(path, _album(), 1, artist_style='feat', tag_detail='complete')
    audio = flac.FLAC(path)
    assert audio['ALBUMARTIST'] == ['The Beatles feat. Eric Clapton']
    assert audio['ALBUMARTISTS'] == ['The Beatles', 'Eric Clapton']
    assert audio['ALBUMARTISTSORT'] == ['Beatles, The feat. Clapton, Eric']
    TagWriter().write_album_tags(path, _album(), 1, image=True, tag_detail='complete')
    audio = flac.FLAC(path)
    assert audio['ARTISTSORT'] == ['Beatles, The', 'Clapton, Eric']
    for key in ('MUSICBRAINZ_TRACKID', 'MUSICBRAINZ_RELEASETRACKID', 'COMPOSERSORT'):
        assert key not in audio, key
    assert audio['MUSICBRAINZ_DISCID'] == [DISC]


def test_sort_names_work_at_both_tag_detail_levels(tmp_path: Path) -> None:
    flac = pytest.importorskip('mutagen.flac')
    path = _encode(tmp_path, '.flac')
    TagWriter().write_album_tags(path, _album(), 1, tag_detail='standard', sort_names=True)
    audio = flac.FLAC(path)
    assert audio['ARTISTSORT'] == ['Beatles, The']
    assert 'MEDIA' not in audio
    TagWriter().write_album_tags(path, _album(), 1, tag_detail='complete', sort_names=True)
    audio = flac.FLAC(path)
    assert audio['ARTISTSORT'] == ['Beatles, The'] and audio['MEDIA'] == ['CD']


def test_sort_names_off_removes_existing_sort_tags_and_keeps_ids(tmp_path: Path) -> None:
    flac = pytest.importorskip('mutagen.flac')
    path = _encode(tmp_path, '.flac')
    TagWriter().write_album_tags(path, _album(), 1, tag_detail='complete', sort_names=True)
    audio = flac.FLAC(path)
    assert audio['ARTISTSORT'] == ['Beatles, The']
    assert audio['ALBUMARTISTSORT'] == ['Beatles, The', 'Clapton, Eric']
    assert audio['COMPOSERSORT'] == ['Harrison, George']
    TagWriter().write_album_tags(path, _album(), 1, tag_detail='complete', sort_names=False)
    audio = flac.FLAC(path)
    for key in ('ARTISTSORT', 'ALBUMARTISTSORT', 'COMPOSERSORT'):
        assert key not in audio, key
    assert audio['MUSICBRAINZ_TRACKID'] == [RECORDING]
    assert audio['MUSICBRAINZ_ARTISTID'] == [BEATLES]
    assert audio['MUSICBRAINZ_ALBUMARTISTID'] == [BEATLES, CLAPTON]
    assert audio['MEDIA'] == ['CD']


@pytest.mark.parametrize('kind', ['.flac', '.mp3', '.m4a'])
def test_retagging_without_data_removes_every_tag(tmp_path: Path, kind: str) -> None:
    mutagen = pytest.importorskip('mutagen')
    path = _encode(tmp_path, kind)
    bare = AlbumMetadata(title='Abbey Road', artist='The Beatles', tracks=_album().tracks[:1])
    bare.tracks = [TrackMetadata(number=1, title='Something', artist='The Beatles')]
    TagWriter().write_album_tags(path, _album(), 1, tag_detail='complete')
    TagWriter().write_album_tags(path, bare, 1, tag_detail='complete')
    audio = mutagen.File(path)
    keys = [str(k).lower() for k in audio.tags]
    assert keys
    for needle in (
        'artistsort', 'albumartistsort', 'composersort', 'musicbrainz_', 'originaldate',
        'originalyear', 'media', 'musicbrainz ', 'ufid', 'tsop', 'tso2', 'tsoc', 'tdor',
        'tmed', 'soar', 'soaa', 'soco',
    ):  # fmt: skip
        assert not [k for k in keys if needle in k], (kind, needle, keys)


# —— MusicBrainz JSON → model ——


def _artist(name: str, sort: str, mbid: str) -> dict:
    return {'name': name, 'artist': {'id': mbid, 'name': name, 'sort-name': sort}}


def _release_json() -> dict:
    return {
        'id': RELEASE,
        'title': 'Abbey Road',
        'date': '2009-09-09',
        'artist-credit': [
            {**_artist('The Beatles', 'Beatles, The', BEATLES), 'joinphrase': ' feat. '},
            _artist('Eric Clapton', 'Clapton, Eric', CLAPTON),
        ],
        'release-group': {'id': GROUP, 'first-release-date': '1969-09-26'},
        'media': [
            {
                'position': 1,
                'format': 'Vinyl',
                'discs': [],
                'tracks': [{'id': 'other', 'number': '1', 'recording': {'id': 'x'}}] * 2,
            },
            {
                'position': 2,
                'format': 'CD',
                'discs': [{'id': DISC}],
                'tracks': [
                    {
                        'id': RELEASE_TRACK,
                        'number': '1',
                        'title': 'Something',
                        'artist-credit': [_artist('The Beatles', 'Beatles, The', BEATLES)],
                        'recording': {
                            'id': RECORDING,
                            'title': 'Something',
                            'relations': [
                                {
                                    'type': 'composer',
                                    'artist': {
                                        'id': 'c',
                                        'name': 'George Harrison',
                                        'sort-name': 'Harrison, George',
                                    },
                                }
                            ],
                        },
                    }
                ],
            },
        ],
    }


def test_release_json_fills_sort_names_ids_original_date_and_media() -> None:
    album = MusicBrainzProvider()._release_to_album(_release_json(), DISC)
    assert album is not None
    assert album.artist == 'The Beatles; Eric Clapton'
    assert album.artist_sort == 'Beatles, The; Clapton, Eric'
    assert album.musicbrainz_album_artist_ids == f'{BEATLES}; {CLAPTON}'
    assert album.musicbrainz_album_artist_id == BEATLES
    assert album.original_date == '1969-09-26'
    assert (album.media, album.medium_position, album.discid) == ('CD', 2, DISC)
    track = album.tracks[0]
    assert track.musicbrainz_recording_id == RECORDING
    assert track.musicbrainz_track_id == RELEASE_TRACK
    assert (track.artist, track.artist_sort) == ('The Beatles', 'Beatles, The')
    assert track.musicbrainz_artist_ids == BEATLES
    assert (track.composer, track.composer_sort) == ('George Harrison', 'Harrison, George')


def test_disc_id_is_kept_only_when_the_release_lists_it() -> None:
    other = 'zzzzzzzzzzzzzzzzzzzzzzzzzzz-'
    album = MusicBrainzProvider()._release_to_album(_release_json(), other)
    assert album is not None and album.discid == ''


def test_missing_sort_names_stay_empty() -> None:
    release = _release_json()
    for item in release['artist-credit']:
        del item['artist']['sort-name']
    album = MusicBrainzProvider()._release_to_album(release, DISC)
    assert album is not None and album.artist_sort == ''
    assert album.musicbrainz_album_artist_ids == f'{BEATLES}; {CLAPTON}'


def test_composer_sort_follows_the_composer_order_and_dedupes() -> None:
    def rel(name: str, sort: str) -> dict:
        return {'type': 'composer', 'artist': {'name': name, 'sort-name': sort}}

    got = credits_from_recording(
        {'relations': [rel('Lennon', 'Lennon, John'), rel('McCartney', 'McCartney, Paul'),
                       rel('lennon', 'Lennon, John')]},
        rich=False,
    )  # fmt: skip
    assert got['composer'] == 'Lennon; McCartney'
    assert got['composersort'] == 'Lennon, John; McCartney, Paul'
    assert credits_from_recording({}, rich=False)['composersort'] == ''


# —— Edits ——


def test_changing_the_album_artist_drops_its_sort_name_and_ids() -> None:
    album = _album()
    assert not set_album_artist(album, 'the beatles; eric clapton')
    assert album.artist_sort and album.musicbrainz_album_artist_ids
    assert set_album_artist(album, 'Wings')
    assert album.artist == 'Wings'
    assert album.artist_sort == '' and album.musicbrainz_album_artist_ids == ''


def test_changing_a_track_artist_or_composer_drops_its_sort_names() -> None:
    track = _album().tracks[0]
    set_track_credits(track, artist='The Beatles', composer='George Harrison')
    assert track.artist_sort and track.composer_sort and track.musicbrainz_artist_ids
    set_track_credits(track, artist='Ringo Starr', composer='George Harrison')
    assert (track.artist_sort, track.musicbrainz_artist_ids) == ('', '')
    assert track.composer_sort == 'Harrison, George'
    set_track_credits(track, artist='Ringo Starr', composer='Ringo')
    assert track.composer_sort == ''


def test_gap_fill_carries_new_fields_for_the_same_artist_only() -> None:
    donor = _album()
    mine = AlbumMetadata(title='Abbey Road', artist='The Beatles; Eric Clapton')
    filled = gap_fill_album(mine, donor)
    assert filled.artist_sort == donor.artist_sort and filled.media == 'CD'
    assert filled.original_date == '1969-09-26'
    other = gap_fill_album(AlbumMetadata(title='X', artist='Someone Else'), donor)
    assert other.artist_sort == '' and other.musicbrainz_album_artist_ids == ''
    assert other.original_date == '1969-09-26' and other.media == 'CD'
