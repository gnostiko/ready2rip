# SPDX-License-Identifier: GPL-3.0-or-later
"""Multiple Artists styles write the tags each option describes."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.naming import preview_paths
from ready2rip.tags.tag_table import MP4_FREEFORM_PREFIX
from ready2rip.tags.writer import TagWriter, tag_values

STYLES = ('separate', 'semicolon', 'feat', 'feat_title')

# suffix, ffmpeg codec args
CONTAINERS = {
    'flac': ('.flac', ['-c:a', 'flac']),
    'mp3': ('.mp3', ['-c:a', 'libmp3lame']),
    'm4a': ('.m4a', ['-c:a', 'aac']),
    'wavpack': ('.wv', ['-c:a', 'wavpack']),
}


def _album(*, title: str = 'Song') -> AlbumMetadata:
    return AlbumMetadata(
        title='Collab',
        artist='Main; Guest; Other',
        artist_sort='Main; Guest; Other',
        tracks=[
            TrackMetadata(
                number=1,
                title=title,
                artist='Main; Guest; Other',
                artist_sort='Main; Guest; Other',
            )
        ],
    )


def _silence(path: Path, codec: list[str]) -> None:
    if shutil.which('ffmpeg') is None:
        pytest.skip('ffmpeg not available')
    cmd = [
        'ffmpeg',
        '-hide_banner',
        '-loglevel',
        'error',
        '-y',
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
        pytest.skip(f'ffmpeg cannot encode {path.suffix}')


def _expected(style: str, *, title: str = 'Song') -> dict[str, tuple[str, ...]]:
    multi = ('Main', 'Guest', 'Other')
    if style == 'separate':
        return {
            'title': (title,),
            'artist': multi,
            'album_artist': multi,
            'artists': (),
            'album_artists': (),
            'artist_sort': multi,
            'album_artist_sort': multi,
        }
    if style == 'semicolon':
        joined = ('Main; Guest; Other',)
        return {
            'title': (title,),
            'artist': joined,
            'album_artist': joined,
            'artists': multi,
            'album_artists': multi,
            'artist_sort': joined,
            'album_artist_sort': joined,
        }
    if style == 'feat':
        feat = ('Main feat. Guest & Other',)
        return {
            'title': (title,),
            'artist': feat,
            'album_artist': feat,
            'artists': multi,
            'album_artists': multi,
            'artist_sort': feat,
            'album_artist_sort': feat,
        }
    guests = (
        title
        if 'feat.' in title.casefold() or 'ft.' in title.casefold()
        else (f'{title} (feat. Guest & Other)')
    )
    return {
        'title': (guests,),
        'artist': ('Main',),
        'album_artist': ('Main',),
        'artists': multi,
        'album_artists': multi,
        'artist_sort': ('Main',),
        'album_artist_sort': ('Main',),
    }


def _read_container(path: Path) -> dict[str, list[str] | None]:
    """Artist-related tags as lists, or None when the tag is absent."""
    pytest.importorskip('mutagen')
    suffix = path.suffix.lower()
    if suffix == '.flac':
        from mutagen.flac import FLAC

        audio = FLAC(path)
        return {
            key: list(audio[key]) if key in audio else None
            for key in (
                'TITLE',
                'ARTIST',
                'ALBUMARTIST',
                'ARTISTS',
                'ALBUMARTISTS',
                'ARTISTSORT',
                'ALBUMARTISTSORT',
            )
        }
    if suffix == '.wv':
        from mutagen.wavpack import WavPack

        audio = WavPack(path)
        return {
            key: list(audio[key]) if key in audio else None
            for key in (
                'TITLE',
                'ARTIST',
                'ALBUMARTIST',
                'ARTISTS',
                'ALBUMARTISTS',
                'ARTISTSORT',
                'ALBUMARTISTSORT',
            )
        }
    if suffix == '.mp3':
        from mutagen.id3 import ID3

        tags = ID3(path)

        def frame(key: str) -> list[str] | None:
            found = tags.getall(key)
            if not found:
                return None
            return [str(text) for text in found[0].text]

        return {
            'TITLE': frame('TIT2'),
            'ARTIST': frame('TPE1'),
            'ALBUMARTIST': frame('TPE2'),
            'ARTISTS': frame('TXXX:ARTISTS'),
            'ALBUMARTISTS': frame('TXXX:ALBUMARTISTS'),
            'ARTISTSORT': frame('TSOP'),
            'ALBUMARTISTSORT': frame('TSO2'),
        }
    from mutagen.mp4 import MP4

    audio = MP4(path)

    def atom(key: str) -> list[str] | None:
        found = audio.get(key)
        if not found:
            return None
        if key.startswith(MP4_FREEFORM_PREFIX):
            return [bytes(item).decode('utf-8') for item in found]
        return [str(item) for item in found]

    return {
        'TITLE': atom('\xa9nam'),
        'ARTIST': atom('\xa9ART'),
        'ALBUMARTIST': atom('aART'),
        'ARTISTS': atom(f'{MP4_FREEFORM_PREFIX}ARTISTS'),
        'ALBUMARTISTS': atom(f'{MP4_FREEFORM_PREFIX}ALBUMARTISTS'),
        'ARTISTSORT': atom('soar'),
        'ALBUMARTISTSORT': atom('soaa'),
    }


_FILE_KEYS = {
    'title': 'TITLE',
    'artist': 'ARTIST',
    'album_artist': 'ALBUMARTIST',
    'artists': 'ARTISTS',
    'album_artists': 'ALBUMARTISTS',
    'artist_sort': 'ARTISTSORT',
    'album_artist_sort': 'ALBUMARTISTSORT',
}


@pytest.mark.parametrize('style', STYLES)
def test_tag_values_for_each_style(style: str) -> None:
    values = tag_values(_album(), 1, artist_style=style, sort_names=True)
    expected = _expected(style)
    for name, found in expected.items():
        assert values[name] == found, name


def test_feat_title_does_not_duplicate_an_existing_credit() -> None:
    for title in ('Song (feat. Guest)', 'Song ft. Guest', 'Song FEAT. Other'):
        values = tag_values(_album(title=title), 1, artist_style='feat_title')
        assert values['title'] == (title,)
        assert values['artist'] == ('Main',)
        assert values['artists'] == ('Main', 'Guest', 'Other')


def test_feat_title_leaves_an_album_image_title_alone() -> None:
    values = tag_values(_album(), 1, artist_style='feat_title', image=True)
    assert values['title'] == ('Collab',)
    assert values['artist'] == ('Main',)
    assert values['artists'] == ('Main', 'Guest', 'Other')


def test_single_artist_clears_artists_tags() -> None:
    album = AlbumMetadata(
        title='Solo',
        artist='Main',
        tracks=[TrackMetadata(number=1, title='Song', artist='Main')],
    )
    for style in STYLES:
        values = tag_values(album, 1, artist_style=style)
        assert values['artists'] == ()
        assert values['album_artists'] == ()


def test_legacy_slash_writes_separate_tags() -> None:
    values = tag_values(_album(), 1, artist_style='slash')
    assert values['artist'] == ('Main', 'Guest', 'Other')
    assert values['artists'] == ()


@pytest.mark.parametrize('style', STYLES)
@pytest.mark.parametrize('name', list(CONTAINERS))
def test_each_style_survives_in_every_container(name: str, style: str, tmp_path: Path) -> None:
    suffix, codec = CONTAINERS[name]
    path = tmp_path / f'01{suffix}'
    _silence(path, codec)
    TagWriter().write_album_tags(path, _album(), 1, artist_style=style, sort_names=True)
    got = _read_container(path)
    expected = _expected(style)
    for field, key in _FILE_KEYS.items():
        want = expected[field]
        if not want:
            assert got[key] is None, f'{name} {style} {key}'
        else:
            assert got[key] == list(want), f'{name} {style} {key}'


@pytest.mark.parametrize('name', list(CONTAINERS))
def test_switching_to_separate_clears_artists_tags(name: str, tmp_path: Path) -> None:
    suffix, codec = CONTAINERS[name]
    path = tmp_path / f'01{suffix}'
    _silence(path, codec)
    writer = TagWriter()
    writer.write_album_tags(path, _album(), 1, artist_style='semicolon')
    written = _read_container(path)
    assert written['ARTISTS'] == ['Main', 'Guest', 'Other']
    assert written['ALBUMARTISTS'] == ['Main', 'Guest', 'Other']
    writer.write_album_tags(path, _album(), 1, artist_style='separate')
    cleared = _read_container(path)
    assert cleared['ARTIST'] == ['Main', 'Guest', 'Other']
    assert cleared['ARTISTS'] is None
    assert cleared['ALBUMARTISTS'] is None


@pytest.mark.parametrize('name', list(CONTAINERS))
def test_feat_title_dedup_is_written(name: str, tmp_path: Path) -> None:
    suffix, codec = CONTAINERS[name]
    path = tmp_path / f'01{suffix}'
    _silence(path, codec)
    album = _album(title='Song (feat. Guest)')
    TagWriter().write_album_tags(path, album, 1, artist_style='feat_title')
    got = _read_container(path)
    assert got['TITLE'] == ['Song (feat. Guest)']
    assert got['ARTIST'] == ['Main']
    assert got['ARTISTS'] == ['Main', 'Guest', 'Other']


@pytest.mark.parametrize(
    ('style', 'filename'),
    [
        ('separate', 'Main; Guest; Other - Song'),
        ('semicolon', 'Main; Guest; Other - Song'),
        ('feat', 'Main feat. Guest & Other - Song'),
        ('feat_title', 'Main - Song (feat. Guest & Other)'),
        ('slash', 'Main; Guest; Other - Song'),
    ],
)
def test_filename_preview_follows_each_style(style: str, filename: str) -> None:
    _folder, full = preview_paths(
        folder_template='{album_artist}/{album}',
        filename_template='{artist} - {title}',
        album=_album(),
        extension='.flac',
        artist_style=style,
    )
    assert full == f'Main; Guest; Other/Collab/{filename}.flac' or full.endswith(
        f'/{filename}.flac'
    )
    if style == 'feat':
        assert full == f'Main feat. Guest & Other/Collab/{filename}.flac'
    elif style == 'feat_title':
        assert full == f'Main/Collab/{filename}.flac'
    else:
        assert full == f'Main; Guest; Other/Collab/{filename}.flac'


def test_schema_lists_the_four_artist_styles() -> None:
    schema = (
        Path(__file__).resolve().parents[1] / 'data' / 'io.github.gnostiko.ready2rip.gschema.xml'
    ).read_text(encoding='utf-8')
    block = schema[schema.index('name="artist-style"') :]
    block = block[: block.index('</key>')]
    assert "<default>'separate'</default>" in block
    assert "value='slash'" not in block
    for style in STYLES:
        assert f"value='{style}'" in block
