# SPDX-License-Identifier: GPL-3.0-or-later
"""The tag table: every row is complete, every model field is tagged, and
every supported row survives the full pipeline in all nine output formats."""

from __future__ import annotations

import dataclasses
import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.rip import encode
from ready2rip.tags.tag_table import (
    MP4_FREEFORM_PREFIX,
    TAG_DETAIL_ALWAYS,
    TAG_DETAIL_COMPLETE_EXTRA,
    TAG_DETAIL_SORT,
    TAG_DETAIL_STANDARD,
    TAG_TABLE,
    UNSUPPORTED,
    Format,
    Kind,
    TagRow,
)
from ready2rip.tags.writer import ReplayGainValues, TagWriter, tag_values

ARTIST_A = 'b10bbbfc-cf9e-42e0-be17-e2c3e1d2600d'
ARTIST_B = '618b6900-0618-4f1e-b835-bccb17f84294'
GUEST = 'e3c2d1b0-0a9f-4e8d-9c7b-6a5f4e3d2c1b'


TAG_ROWS = {row.name: row for row in TAG_TABLE}


def _album() -> AlbumMetadata:
    """Every tag-bearing field set; track 2 has no credits of its own."""
    return AlbumMetadata(
        title='Abbey Road',
        artist='The Beatles; Eric Clapton',
        date='2009-09-09',
        genre='Rock',
        style='Rock; Blues Rock',
        barcode='0123456789012',
        label='Apple',
        catalog_number='PCS 7088',
        musicbrainz_release_id='3f1d2b8e-6c0a-4b55-9a51-0d6c8e2f7a10',
        musicbrainz_release_group_id='a7c4e0d2-1b9f-4f3e-8a2c-5e6d7f8091ab',
        discid='Wn8eRBtfLDfM0qjYPdxrz.Zjs_U-',
        country='GB',
        status='Official',
        disambiguation='2009 remaster',
        medium_count=3,
        medium_position=2,
        compilation=True,
        musicbrainz_album_artist_id=ARTIST_A,
        artist_sort='Beatles, The; Clapton, Eric',
        musicbrainz_album_artist_ids=f'{ARTIST_A}; {ARTIST_B}',
        original_date='1969-09-26',
        media='CD',
        release_group_primary_type='Album',
        producer='George Martin',
        engineer='Geoff Emerick',
        mixer='Phil McDonald',
        ensemble='The Beatles',
        orchestra='LSO',
        tracks=[
            TrackMetadata(
                number=1,
                title='Something',
                artist='The Beatles; Billy Preston',
                musicbrainz_recording_id='11111111-2222-4333-8444-555555555555',
                musicbrainz_track_id='66666666-7777-4888-8999-aaaaaaaaaaaa',
                isrc='GBAYE0601690',
                artist_sort='Beatles, The; Preston, Billy',
                musicbrainz_artist_ids=f'{ARTIST_A}; {GUEST}',
                lyrics='Something in the way she moves',
                lyrics_synced='[00:01.00]Attracts me like no other lover',
                composer='George Harrison; John Lennon',
                composer_sort='Harrison, George; Lennon, John',
                lyricist='George Harrison',
                conductor='George Martin',
                work='Something',
                movement='I. Opening',
                movementnumber=1,
                movementtotal=4,
                showmovement=True,
                producer='Glyn Johns',
                engineer='Ken Scott',
                mixer='Chris Thomas',
                performer='Eric Clapton (guitar); Billy Preston (organ)',
                ensemble='The Dirty Mac',
                orchestra='Abbey Road Strings',
            ),
            TrackMetadata(number=2, title='Here Comes the Sun', artist='The Beatles'),
        ],
    )


def _values(album: AlbumMetadata, track: int = 1, **kwargs):
    kwargs.setdefault('total_tracks', 12)
    kwargs.setdefault('encoder', 'ffmpeg (test)')
    kwargs.setdefault('encoded_by', 'Ready2Rip test')
    # Full-row coverage tests expect Complete + Sort Names (0.6.1 parity).
    kwargs.setdefault('tag_detail', 'complete')
    kwargs.setdefault('sort_names', True)
    return tag_values(album, track, **kwargs)


# —— Coverage ——


def test_every_row_has_a_key_or_unsupported_for_every_format() -> None:
    assert len(TAG_ROWS) == len(TAG_TABLE), 'row names must be unique'
    for row in TAG_TABLE:
        assert isinstance(row.kind, Kind)
        for fmt in Format:
            cell = getattr(row, fmt.value)
            if cell is UNSUPPORTED:
                continue
            keys = (cell,) if isinstance(cell, str) else cell
            assert isinstance(keys, tuple) and keys, f'{row.name}: empty {fmt.value} cell'
            assert all(isinstance(key, str) and key.strip() for key in keys), row.name
        assert row.keys(Format.VORBIS), f'{row.name}: every tag has a Vorbis comment'


def test_id3_and_mp4_keys_are_real() -> None:
    pytest.importorskip('mutagen')
    from mutagen import id3

    for row in TAG_TABLE:
        for key in row.keys(Format.ID3):
            frame_id = key.partition(':')[0]
            assert len(frame_id) == 4 and hasattr(id3, frame_id), f'{row.name}: {key}'
        for key in row.keys(Format.MP4):
            assert key.startswith(MP4_FREEFORM_PREFIX) or len(key) == 4, f'{row.name}: {key}'


def test_number_pairs_share_keys_only_where_packed() -> None:
    pairs = [row for row in TAG_TABLE if row.kind is Kind.INT_PAIR]
    assert len(pairs) % 2 == 0
    for number, total in zip(pairs[::2], pairs[1::2], strict=True):
        assert number.keys(Format.VORBIS) != total.keys(Format.VORBIS)
        assert number.keys(Format.ID3) == total.keys(Format.ID3), number.name


def test_tag_values_fill_every_row() -> None:
    # Single-string styles write ARTISTS; Separate Tags leaves those rows empty.
    values = _values(_album(), artist_style='semicolon')
    assert set(values) == set(TAG_ROWS)
    empty = sorted(name for name, found in values.items() if not found)
    assert empty == []
    separate = _values(_album(), artist_style='separate')
    assert separate['artists'] == () and separate['album_artists'] == ()
    for row in TAG_TABLE:
        if row.kind is not Kind.MULTI:
            assert len(values[row.name]) == 1, row.name


def test_standard_clears_complete_extra_and_keeps_standard_rows() -> None:
    on = _values(_album(), tag_detail='complete')
    off = _values(_album(), tag_detail='standard')
    for name in TAG_DETAIL_COMPLETE_EXTRA:
        assert off[name] == (), name
        assert on[name], name
    for name in TAG_DETAIL_STANDARD | TAG_DETAIL_SORT | TAG_DETAIL_ALWAYS:
        assert off[name] == on[name], name


def test_sort_names_clears_only_sort_rows() -> None:
    on = _values(_album(), tag_detail='complete', sort_names=True)
    off = _values(_album(), tag_detail='complete', sort_names=False)
    for name in TAG_DETAIL_SORT:
        assert off[name] == (), name
        assert on[name], name
    for name in TAG_DETAIL_STANDARD | TAG_DETAIL_COMPLETE_EXTRA | TAG_DETAIL_ALWAYS:
        assert off[name] == on[name], name


# (model, field) → (row it is written to, track to check). Track 2 has no
# credits of its own, so the album-level credits show there.
FIELD_ROWS: dict[tuple[str, str], tuple[str, int]] = {
    ('album', 'title'): ('album', 1),
    ('album', 'artist'): ('album_artist', 1),
    ('album', 'date'): ('date', 1),
    ('album', 'genre'): ('genre', 1),
    ('album', 'style'): ('style', 1),
    ('album', 'barcode'): ('barcode', 1),
    ('album', 'label'): ('label', 1),
    ('album', 'catalog_number'): ('catalog_number', 1),
    ('album', 'musicbrainz_release_id'): ('musicbrainz_release_id', 1),
    ('album', 'musicbrainz_release_group_id'): ('musicbrainz_release_group_id', 1),
    ('album', 'discid'): ('disc_id', 1),
    ('album', 'country'): ('country', 1),
    ('album', 'status'): ('status', 1),
    ('album', 'disambiguation'): ('disambiguation', 1),
    ('album', 'medium_count'): ('disc_total', 1),
    ('album', 'medium_position'): ('disc_number', 1),
    ('album', 'compilation'): ('compilation', 1),
    ('album', 'artist_sort'): ('album_artist_sort', 1),
    ('album', 'musicbrainz_album_artist_ids'): ('album_artist_ids', 1),
    ('album', 'original_date'): ('original_date', 1),
    ('album', 'media'): ('media', 1),
    ('album', 'release_group_primary_type'): ('release_group_primary_type', 1),
    ('album', 'producer'): ('producer', 2),
    ('album', 'engineer'): ('engineer', 2),
    ('album', 'mixer'): ('mixer', 2),
    ('album', 'ensemble'): ('ensemble', 2),
    ('album', 'orchestra'): ('orchestra', 2),
    ('track', 'title'): ('title', 1),
    ('track', 'artist'): ('artist', 1),
    ('track', 'musicbrainz_recording_id'): ('recording_id', 1),
    ('track', 'musicbrainz_track_id'): ('release_track_id', 1),
    ('track', 'isrc'): ('isrc', 1),
    ('track', 'artist_sort'): ('artist_sort', 1),
    ('track', 'musicbrainz_artist_ids'): ('artist_ids', 1),
    ('track', 'lyrics'): ('lyrics', 1),
    ('track', 'lyrics_synced'): ('synced_lyrics', 1),
    ('track', 'composer'): ('composer', 1),
    ('track', 'composer_sort'): ('composer_sort', 1),
    ('track', 'lyricist'): ('lyricist', 1),
    ('track', 'conductor'): ('conductor', 1),
    ('track', 'work'): ('work', 1),
    ('track', 'movement'): ('movement', 1),
    ('track', 'movementnumber'): ('movement_number', 1),
    ('track', 'movementtotal'): ('movement_total', 1),
    ('track', 'showmovement'): ('show_movement', 1),
    ('track', 'producer'): ('producer', 1),
    ('track', 'engineer'): ('engineer', 1),
    ('track', 'mixer'): ('mixer', 1),
    ('track', 'performer'): ('performer', 1),
    ('track', 'ensemble'): ('ensemble', 1),
    ('track', 'orchestra'): ('orchestra', 1),
}

# Fields that are not tags of their own.
UNTAGGED_FIELDS: dict[tuple[str, str], str] = {
    ('album', 'tracks'): 'the per-track values',
    ('album', 'cover_url'): 'artwork, embedded separately',
    ('album', 'source'): 'where the metadata came from',
    ('album', 'compilation_manual'): "only marks compilation as the user's own choice",
    ('album', 'musicbrainz_album_artist_id'): 'Various Artists check; old-cache fallback id',
    ('track', 'number'): 'identifies the track; the track number is the rip position',
    ('track', 'length_ms'): 'used to match the disc TOC',
    ('track', 'lyrics_source'): 'where the lyrics came from',
}


def test_every_model_field_is_tagged_or_excluded() -> None:
    fields = {('album', f.name) for f in dataclasses.fields(AlbumMetadata)}
    fields |= {('track', f.name) for f in dataclasses.fields(TrackMetadata)}
    assert not set(FIELD_ROWS) & set(UNTAGGED_FIELDS)
    assert set(FIELD_ROWS) | set(UNTAGGED_FIELDS) == fields
    assert {row for row, _track in FIELD_ROWS.values()} <= set(TAG_ROWS)


@pytest.mark.parametrize(('field', 'target'), sorted(FIELD_ROWS.items()))
def test_field_reaches_its_row(field: tuple[str, str], target: tuple[str, int]) -> None:
    model, name = field
    row, track = target
    album = _album()
    if model == 'album':
        cleared = dataclasses.replace(album, **{name: _default(AlbumMetadata, name)})
    else:
        first = dataclasses.replace(album.tracks[0], **{name: _default(TrackMetadata, name)})
        cleared = dataclasses.replace(album, tracks=[first, *album.tracks[1:]])
    assert _values(album, track)[row] != _values(cleared, track)[row]


def _default(model: type, name: str):
    field = next(f for f in dataclasses.fields(model) if f.name == name)
    return field.default


# —— Round trip through the full pipeline in every format ——

# name: (suffix, ffmpeg encoder, argv builder)
FORMATS = {
    'flac': ('.flac', 'flac', lambda src, out: encode.flac_encode_argv(src, out, 8)),
    'vorbis': ('.ogg', 'libvorbis', lambda src, out: encode.vorbis_encode_argv(src, out, 'q6')),
    'opus': ('.opus', 'libopus', lambda src, out: encode.opus_ffmpeg_argv(src, out, 160)),
    'wavpack': ('.wv', 'wavpack', lambda src, out: encode.wavpack_ffmpeg_argv(src, out)),
    'mp3': ('.mp3', 'libmp3lame', lambda src, out: encode.mp3_encode_argv(src, out, 'v0')),
    'wav': ('.wav', None, None),
    'aiff': ('.aiff', 'pcm_s16be', lambda src, out: encode.aiff_encode_argv(src, out)),
    'aac': ('.m4a', 'aac', lambda src, out: encode.aac_encode_argv(src, out, 'vbr4')),
    'alac': ('.m4a', 'alac', lambda src, out: encode.alac_encode_argv(src, out)),
}
_FORMAT_OF_SUFFIX = {
    '.flac': Format.VORBIS,
    '.ogg': Format.VORBIS,
    '.opus': Format.VORBIS,
    '.wv': Format.APE,
    '.mp3': Format.ID3,
    '.wav': Format.ID3,
    '.aiff': Format.ID3,
    '.m4a': Format.MP4,
}


def _encode(name: str, tmp_path: Path) -> Path:
    # CI's light unit job installs neither mutagen nor ffmpeg; skip there.
    pytest.importorskip('mutagen')
    if shutil.which('ffmpeg') is None:
        pytest.skip('ffmpeg not installed')
    suffix, encoder, argv = FORMATS[name]
    if encoder is not None and encoder not in (encode.ffmpeg_encoders() or ()):
        pytest.skip(f'ffmpeg has no {encoder} encoder')
    source = tmp_path / 'source.wav'
    subprocess.run(
        [
            *('ffmpeg', '-nostdin', '-v', 'error', '-y'),
            *('-f', 'lavfi', '-i', 'sine=r=44100:d=0.5', '-ac', '2', '-c:a', 'pcm_s16le'),
            str(source),
        ],
        check=True,
    )
    out = tmp_path / f'{name}{suffix}'
    if argv is None:
        shutil.copy(source, out)
    else:
        subprocess.run(argv(source, out), check=True)
    return out


def _cover() -> bytes:
    pytest.importorskip('PIL')
    from PIL import Image

    buf = io.BytesIO()
    Image.new('RGB', (32, 32), (200, 40, 40)).save(buf, 'JPEG', quality=90)
    return buf.getvalue()


def _pipeline(path: Path, album: AlbumMetadata, **kwargs) -> None:
    """Tag, embed artwork, ReplayGain, then tag again (as a re-tag does)."""
    pytest.importorskip('mutagen')
    writer = TagWriter()
    kwargs.setdefault('tag_detail', 'complete')
    kwargs.setdefault('sort_names', True)
    kwargs.update(total_tracks=12, encoder='ffmpeg (test)', encoded_by='Ready2Rip test')
    writer.write_album_tags(path, album, 1, **kwargs)
    writer.embed_artwork(path, _cover(), 'image/jpeg')
    writer.write_replaygain(path, ReplayGainValues(-3.5, 0.98, -4.0, 0.99))
    writer.write_album_tags(path, album, 1, **kwargs)


def _read(audio, fmt: Format, row: TagRow, key: str, values) -> object:
    """What the file holds at *key*, shaped like the expected value."""
    if fmt is Format.VORBIS:
        return audio.get(key)
    if fmt is Format.APE:
        return list(audio[key]) if key in audio else None
    if fmt is Format.ID3:
        frames = audio.tags.getall(key)
        if not frames:
            return None
        frame = frames[0]
        if key.startswith('UFID:'):
            return [frame.data.decode('ascii')]
        if key == 'USLT':
            return [frame.text]
        return [str(text) for text in frame.text]
    found = audio.get(key)
    if found is None:
        return None
    if key.startswith(MP4_FREEFORM_PREFIX):
        return [bytes(item).decode('utf-8') for item in found]
    return found


def _expected(fmt: Format, row: TagRow, key: str, values) -> object:
    found = list(values[row.name])
    pair = [r for r in TAG_TABLE if key in r.keys(fmt)]
    if fmt is Format.ID3 and len(pair) == 2:
        return ['/'.join(values[r.name][0] for r in pair)]
    if fmt is Format.MP4:
        if len(pair) == 2:
            return [tuple(int(values[r.name][0]) for r in pair)]
        if row.kind is Kind.INT_PAIR:
            return [int(found[0])]
        if row.kind is Kind.BOOL:
            return True if key == 'cpil' else [1]
    return found


@pytest.mark.parametrize('style', ['separate', 'semicolon', 'feat', 'feat_title'])
@pytest.mark.parametrize('name', list(FORMATS))
def test_every_supported_row_survives_the_pipeline(name: str, style: str, tmp_path) -> None:
    mutagen = pytest.importorskip('mutagen')

    path = _encode(name, tmp_path)
    album = _album()
    _pipeline(path, album, artist_style=style)
    values = _values(album, artist_style=style)
    fmt = _FORMAT_OF_SUFFIX[path.suffix]
    audio = mutagen.File(path)
    for row in TAG_TABLE:
        for key in row.keys(fmt):
            got = _read(audio, fmt, row, key, values)
            if not values[row.name]:
                assert got is None, f'{name} {row.name} ({key})'
            else:
                assert got == _expected(fmt, row, key, values), f'{name} {row.name} ({key})'
    _check_ffprobe(path, album, values)


@pytest.mark.parametrize('name', list(FORMATS))
def test_standard_leaves_complete_extra_rows_out(name: str, tmp_path) -> None:
    mutagen = pytest.importorskip('mutagen')

    path = _encode(name, tmp_path)
    _pipeline(path, _album(), tag_detail='standard')
    fmt = _FORMAT_OF_SUFFIX[path.suffix]
    audio = mutagen.File(path)
    for row_name in TAG_DETAIL_COMPLETE_EXTRA:
        row = TAG_ROWS[row_name]
        for key in row.keys(fmt):
            assert _read(audio, fmt, row, key, {}) is None, f'{name} {row.name} ({key})'


_SORT_ROWS = frozenset(TAG_DETAIL_SORT)
_MBID_ROWS = frozenset(
    {
        'recording_id',
        'release_track_id',
        'artist_ids',
        'album_artist_ids',
        'disc_id',
        'musicbrainz_release_id',
        'musicbrainz_release_group_id',
    }
)


@pytest.mark.parametrize('name', list(FORMATS))
@pytest.mark.parametrize('tag_detail', ['standard', 'complete'])
@pytest.mark.parametrize('sort_names', [True, False])
def test_tag_detail_and_sort_names_combinations(
    name: str, tag_detail: str, sort_names: bool, tmp_path
) -> None:
    mutagen = pytest.importorskip('mutagen')

    path = _encode(name, tmp_path)
    album = _album()
    _pipeline(path, album, tag_detail=tag_detail, sort_names=sort_names)
    values = _values(album, tag_detail=tag_detail, sort_names=sort_names)
    fmt = _FORMAT_OF_SUFFIX[path.suffix]
    audio = mutagen.File(path)
    for row_name in TAG_DETAIL_SORT:
        if sort_names:
            assert values[row_name], row_name
        else:
            assert values[row_name] == (), row_name
            for key in TAG_ROWS[row_name].keys(fmt):
                assert _read(audio, fmt, TAG_ROWS[row_name], key, {}) is None, (
                    f'{name} {row_name} ({key})'
                )
    for row_name in TAG_DETAIL_COMPLETE_EXTRA:
        if tag_detail == 'complete':
            assert values[row_name], row_name
        else:
            assert values[row_name] == (), row_name
            for key in TAG_ROWS[row_name].keys(fmt):
                assert _read(audio, fmt, TAG_ROWS[row_name], key, {}) is None, (
                    f'{name} {row_name} ({key})'
                )
    for row_name in ('encoder', 'encoded_by', 'lyrics', 'synced_lyrics'):
        assert values[row_name], row_name


@pytest.mark.parametrize('name', list(FORMATS))
def test_sort_names_off_leaves_sort_rows_out_but_keeps_ids(name: str, tmp_path) -> None:
    mutagen = pytest.importorskip('mutagen')

    path = _encode(name, tmp_path)
    album = _album()
    _pipeline(path, album, tag_detail='complete', sort_names=False)
    values = _values(album, tag_detail='complete', sort_names=False)
    fmt = _FORMAT_OF_SUFFIX[path.suffix]
    audio = mutagen.File(path)
    for name_ in _SORT_ROWS:
        assert values[name_] == (), name_
        for key in TAG_ROWS[name_].keys(fmt):
            assert _read(audio, fmt, TAG_ROWS[name_], key, {}) is None, f'{name} {name_} ({key})'
    for name_ in _MBID_ROWS:
        assert values[name_], name_
        row = TAG_ROWS[name_]
        for key in row.keys(fmt):
            assert _read(audio, fmt, row, key, values) is not None, f'{name} {name_} ({key})'


def _check_ffprobe(path: Path, album: AlbumMetadata, values) -> None:
    """A second reader sees the core tags too."""
    if shutil.which('ffprobe') is None:
        return
    proc = subprocess.run(
        [
            *('ffprobe', '-v', 'error', '-of', 'json'),
            *('-show_entries', 'format_tags:stream=codec_type:stream_tags', str(path)),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    data = json.loads(proc.stdout)
    tags: dict[str, str] = {}
    audio_streams = [s for s in data.get('streams', []) if s.get('codec_type') == 'audio']
    for section in [data.get('format', {}), *audio_streams]:
        tags.update({k.lower(): v for k, v in (section.get('tags') or {}).items()})
    assert tags.get('title') == values['title'][0], path.name
    assert tags.get('album') == album.title, path.name
    assert tags.get('artist', '').startswith(values['artist'][0]), path.name
    assert tags.get('date', '').startswith(album.date[:4]), path.name


# —— Regressions ——


def _tag_twice(path: Path, second: AlbumMetadata, **kwargs) -> None:
    pytest.importorskip('mutagen')
    writer = TagWriter()
    writer.write_album_tags(path, _album(), 1, total_tracks=12)
    writer.write_album_tags(path, second, 1, **kwargs)


@pytest.mark.parametrize('name', list(FORMATS))
def test_unknown_track_count_removes_an_old_total(name: str, tmp_path) -> None:
    mutagen = pytest.importorskip('mutagen')

    path = _encode(name, tmp_path)
    audio = mutagen.File(path)
    _tag_twice(path, AlbumMetadata(title='Abbey Road', artist='The Beatles'))
    fmt = _FORMAT_OF_SUFFIX[path.suffix]
    audio = mutagen.File(path)
    number, total = TAG_ROWS['track_number'], TAG_ROWS['track_total']
    if fmt is Format.ID3:
        assert _read(audio, fmt, number, 'TRCK', {}) == ['1']
    elif fmt is Format.MP4:
        assert _read(audio, fmt, number, 'trkn', {}) == [(1, 0)]
    else:
        assert _read(audio, fmt, number, 'TRACKNUMBER', {}) == ['1']
        assert _read(audio, fmt, total, 'TRACKTOTAL', {}) is None


def test_track_total_follows_the_known_count() -> None:
    album = AlbumMetadata(title='A', artist='B')
    assert tag_values(album, 3, total_tracks=12)['track_total'] == ('12',)
    assert tag_values(album, 3)['track_total'] == ()
    assert tag_values(album, 3, total_tracks=0)['track_total'] == ()
    assert tag_values(album, 0, total_tracks=12)['track_total'] == ()


def _synced(text: str) -> AlbumMetadata:
    track = TrackMetadata(number=1, title='Song', artist='A', lyrics_synced=text)
    return AlbumMetadata(title='Album', artist='A', tracks=[track])


def test_timestamp_only_synced_lyrics_are_not_tagged() -> None:
    for stamps_only in ('[00:01.00]\n[00:02.00]', '[ar:Someone]\n[00:01.00]', '[00:01.00]   '):
        values = tag_values(_synced(stamps_only), 1)
        assert values['lyrics'] == (), stamps_only
        assert values['synced_lyrics'] == (), stamps_only


def test_synced_lyrics_without_plain_ones_give_plain_text_without_timestamps() -> None:
    values = tag_values(_synced('[00:01.00]Here comes\n[00:03.50]the sun'), 1)
    assert values['lyrics'] == ('Here comes\nthe sun',)
    assert values['synced_lyrics'] == ('[00:01.00]Here comes\n[00:03.50]the sun',)


@pytest.mark.parametrize('name', list(FORMATS))
def test_lyrics_with_only_timestamps_leave_no_lyrics_tags(name: str, tmp_path) -> None:
    mutagen = pytest.importorskip('mutagen')

    path = _encode(name, tmp_path)
    _pipeline_with(path, _synced('[00:01.00]\n[00:02.00]'))
    fmt = _FORMAT_OF_SUFFIX[path.suffix]
    audio = mutagen.File(path)
    for row in (TAG_ROWS['lyrics'], TAG_ROWS['synced_lyrics']):
        for key in row.keys(fmt):
            assert _read(audio, fmt, row, key, {}) is None, f'{name} {key}'


@pytest.mark.parametrize('name', list(FORMATS))
def test_synced_only_lyrics_are_written_as_plain_text(name: str, tmp_path) -> None:
    mutagen = pytest.importorskip('mutagen')

    path = _encode(name, tmp_path)
    _pipeline_with(path, _synced('[00:01.00]Here comes\n[00:03.50]the sun'))
    fmt = _FORMAT_OF_SUFFIX[path.suffix]
    audio = mutagen.File(path)
    row = TAG_ROWS['lyrics']
    for key in row.keys(fmt):
        got = _read(audio, fmt, row, key, {})
        assert got is not None and 'Here comes\nthe sun' in got[0], f'{name} {key}'
        assert '[00:' not in got[0]


def _pipeline_with(path: Path, album: AlbumMetadata) -> None:
    pytest.importorskip('mutagen')
    TagWriter().write_album_tags(path, album, 1, total_tracks=1)
