# SPDX-License-Identifier: GPL-3.0-or-later
"""Release Details: rules, tag mapping, cache/undo persistence and tag files."""

from __future__ import annotations

import copy
import shutil
import subprocess
from pathlib import Path

import pytest

from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.metadata.cache import MetadataCache
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.metadata.release_details import (
    ALL_TEXT_FIELDS,
    NOT_SET,
    RELEASE_STATUSES,
    RELEASE_TAGS,
    VARIOUS_ARTISTS_MBID,
    choice_list,
    compilation_effective,
    compilation_note,
    compilation_reason,
    filled_count,
    normalize_country,
    normalize_release_type,
    normalize_status,
    release_group_url,
    release_tag_values,
    release_url,
    total_count,
    tracks_by_different_artists,
)
from ready2rip.tags.writer import TagWriter

RID = '3f1d2b8e-6c0a-4b55-9a51-0d6c8e2f7a10'
GID = 'a7c4e0d2-1b9f-4f3e-8a2c-5e6d7f8091ab'
SRC = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip'


def _album(**kw) -> AlbumMetadata:
    base = dict(
        title='Fortitude',
        artist='Gojira',
        style='Progressive Metal; Groove Metal',
        label='Roadrunner Records',
        catalog_number='RR4904-2',
        barcode='075678647390',
        country='xe',
        status='Official',
        release_group_primary_type='Album',
        disambiguation='Deluxe edition',
        compilation=False,
        producer='Joe Duplantier',
        engineer='Johnny Engineer',
        mixer='Andy Wallace',
        musicbrainz_release_id=RID,
        musicbrainz_release_group_id=GID,
        tracks=[TrackMetadata(number=1, title='Born for One Thing', artist='Gojira')],
    )
    base.update(kw)
    return AlbumMetadata(**base)


# —— Rules ——


def test_normalisation() -> None:
    assert normalize_status('official') == 'Official'
    assert normalize_status('pseudo-release') == 'Pseudo-Release'
    assert normalize_status('Pseudo Release') == 'Pseudo-Release'
    assert normalize_status('weird') == 'weird'
    assert normalize_release_type('ep') == 'EP'
    assert normalize_release_type('') == ''
    assert normalize_country('gb') == 'GB'
    assert normalize_country('Europe') == 'Europe'


def test_choice_list_keeps_unknown_value() -> None:
    assert choice_list(RELEASE_STATUSES, '') == [NOT_SET, *RELEASE_STATUSES]
    assert choice_list(RELEASE_STATUSES, 'Expunged')[-1] == 'Expunged'


def test_release_details_has_release_level_fields_only() -> None:
    attrs = [f.attr for f in ALL_TEXT_FIELDS]
    assert attrs == [
        'style',
        'label',
        'catalog_number',
        'barcode',
        'country',
        'disambiguation',
    ]
    # Per-track credits are edited on the tracks and written by the tag writer;
    # they never get a row (or a count) in Release Details.
    for credit in ('producer', 'engineer', 'mixer', 'ensemble', 'orchestra'):
        assert credit not in attrs
    ui = (SRC / 'ui' / 'release_details.py').read_text()
    for title in ('Producer', 'Engineer', 'Mixer', 'Ensemble', 'Orchestra', 'Conductor'):
        assert f"'{title}'" not in ui
    assert 'CREDIT_FIELDS' not in ui and '_credit_rows' not in ui
    assert "title='Additional Release Tags'" in ui
    assert "title='Release Details'" not in ui
    assert 'of {total} filled' not in ui


def test_filled_count() -> None:
    album = _album()
    # style label cat barcode country edition (6) + status type (2) + 2 IDs = 10;
    # producer / engineer / mixer on the album do not count (no rows for them).
    assert filled_count(album) == 10
    assert filled_count(None) == 0
    assert filled_count(AlbumMetadata()) == 0
    assert total_count() == 11
    # Non-UUID IDs do not count (they are not written either).
    assert filled_count(AlbumMetadata(musicbrainz_release_id='rel')) == 0


def test_compilation_forced_for_various_artists() -> None:
    assert compilation_effective(_album()) == (False, False)
    assert compilation_effective(_album(compilation=True)) == (True, False)
    assert compilation_effective(_album(artist='Various Artists')) == (True, True)
    assert filled_count(_album(artist='Various Artists')) == 11


def test_urls() -> None:
    assert release_url(_album()) == f'https://musicbrainz.org/release/{RID}'
    assert release_group_url(_album()) == f'https://musicbrainz.org/release-group/{GID}'
    assert release_url(_album(musicbrainz_release_id='bogus')) == ''
    assert release_url(None) == ''


def test_release_tag_values_follow_picard() -> None:
    values = release_tag_values(_album())
    assert values == {
        'country': 'XE',
        'status': 'official',
        'release_group_primary_type': 'album',
        'disambiguation': 'Deluxe edition',
        'musicbrainz_release_id': RID,
        'musicbrainz_release_group_id': GID,
    }
    assert RELEASE_TAGS['country'].vorbis == 'RELEASECOUNTRY'
    assert RELEASE_TAGS['status'].id3_txxx == 'MusicBrainz Album Status'
    assert RELEASE_TAGS['musicbrainz_release_group_id'].mp4 == 'MusicBrainz Release Group Id'


# —— Persistence: metadata cache and Find Release undo ——


def test_cache_round_trips_every_release_field(tmp_path: Path) -> None:
    disc = DiscInfo(
        device='/dev/sr0',
        freedb_id='abcd1234',
        tracks=[TrackInfo(number=1, length_sectors=1000, start_sector=0)],
    )
    album = _album(compilation=True, ensemble='Choir', orchestra='Orch')
    cache = MetadataCache(tmp_path, prune_on_init=False)
    cache.save(disc, album)
    got = cache.load(disc).album
    assert got is not None
    for field in (
        'style', 'label', 'catalog_number', 'barcode', 'country', 'status',
        'release_group_primary_type', 'disambiguation', 'compilation', 'producer',
        'engineer', 'mixer', 'ensemble', 'orchestra', 'musicbrainz_release_id',
        'musicbrainz_release_group_id',
    ):  # fmt: skip
        assert getattr(got, field) == getattr(album, field), field


def test_undo_snapshot_restores_release_fields() -> None:
    """Find Release undo deep-copies the album; edits after apply must not leak."""
    src = (SRC / 'ui' / 'window_metadata.py').read_text(encoding='utf-8')
    assert "'album': copy.deepcopy(self._album)" in src
    album = _album()
    snapshot = copy.deepcopy(album)
    album.label = 'Other'
    album.compilation = True
    assert snapshot.label == 'Roadrunner Records' and snapshot.compilation is False


def test_fill_path_feeds_release_details() -> None:
    win = (SRC / 'window.py').read_text(encoding='utf-8')
    assert 'self._release_details.fill(album)' in win
    assert 'self._release_details.set_editable(editable)' in win


def test_expanded_state_key_in_schema() -> None:
    """Collapsed-by-default is in the schema (gi-free; store tested in test_settings_store)."""
    import xml.etree.ElementTree as ET

    schema = SRC.parents[1] / 'data' / 'io.github.gnostiko.ready2rip.gschema.xml'
    keys = {k.get('name'): k for k in ET.parse(schema).getroot().iter('key')}
    assert keys['release-details-expanded'].findtext('default').strip() == 'false'


# —— Real files: every shown field is written (FLAC / MP3 / M4A) ——


def _silence(path: Path, codec: list[str]) -> None:
    if shutil.which('ffmpeg') is None:
        pytest.skip('ffmpeg not available')
    cmd = [
        'ffmpeg', '-hide_banner', '-loglevel', 'error', '-y',
        '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo', '-t', '0.2',
        *codec, str(path),
    ]  # fmt: skip
    if subprocess.run(cmd, check=False).returncode != 0 or not path.exists():
        pytest.skip(f'ffmpeg cannot encode {path.suffix}')


def test_flac_writes_every_release_detail(tmp_path: Path) -> None:
    flac = pytest.importorskip('mutagen.flac')
    path = tmp_path / '01.flac'
    _silence(path, ['-c:a', 'flac'])
    TagWriter().write_album_tags(path, _album(compilation=True), 1, rich_credits=True)
    tags = flac.FLAC(path)
    expected = {
        'STYLE': ['Progressive Metal', 'Groove Metal'],
        'LABEL': ['Roadrunner Records'],
        'CATALOGNUMBER': ['RR4904-2'],
        'BARCODE': ['075678647390'],
        'RELEASECOUNTRY': ['XE'],
        'RELEASESTATUS': ['official'],
        'RELEASETYPE': ['album'],
        'MUSICBRAINZ_ALBUMCOMMENT': ['Deluxe edition'],
        'COMPILATION': ['1'],
        'PRODUCER': ['Joe Duplantier'],
        'ENGINEER': ['Johnny Engineer'],
        'MIXER': ['Andy Wallace'],
        'MUSICBRAINZ_ALBUMID': [RID],
        'MUSICBRAINZ_RELEASEGROUPID': [GID],
    }
    for key, value in expected.items():
        assert tags[key] == value, key


def test_flac_clears_release_details_when_emptied(tmp_path: Path) -> None:
    flac = pytest.importorskip('mutagen.flac')
    path = tmp_path / '01.flac'
    _silence(path, ['-c:a', 'flac'])
    TagWriter().write_album_tags(path, _album(), 1, rich_credits=True)
    empty = AlbumMetadata(title='Fortitude', artist='Gojira', tracks=_album().tracks)
    TagWriter().write_album_tags(path, empty, 1, rich_credits=True)
    tags = flac.FLAC(path)
    for key in ('RELEASECOUNTRY', 'RELEASESTATUS', 'RELEASETYPE', 'MUSICBRAINZ_ALBUMID',
                'MUSICBRAINZ_RELEASEGROUPID', 'MUSICBRAINZ_ALBUMCOMMENT', 'STYLE'):  # fmt: skip
        assert key not in tags, key


def test_credits_not_written_without_detailed_credits(tmp_path: Path) -> None:
    flac = pytest.importorskip('mutagen.flac')
    path = tmp_path / '01.flac'
    _silence(path, ['-c:a', 'flac'])
    TagWriter().write_album_tags(path, _album(), 1, rich_credits=False)
    tags = flac.FLAC(path)
    assert 'PRODUCER' not in tags and 'MIXER' not in tags
    # Release-level fields are not credits and stay written.
    assert tags['RELEASECOUNTRY'] == ['XE']
    assert tags['STYLE'] == ['Progressive Metal', 'Groove Metal']


def test_mp3_writes_every_release_detail(tmp_path: Path) -> None:
    id3 = pytest.importorskip('mutagen.id3')
    path = tmp_path / '01.mp3'
    _silence(path, ['-c:a', 'libmp3lame'])
    TagWriter().write_album_tags(path, _album(compilation=True), 1, rich_credits=True)
    tags = id3.ID3(path)

    def txxx(desc: str) -> list[str]:
        return list(tags.getall(f'TXXX:{desc}')[0].text)

    assert str(tags.getall('TPUB')[0]) == 'Roadrunner Records'
    assert str(tags.getall('TCMP')[0]) == '1'
    assert txxx('CATALOGNUMBER') == ['RR4904-2']
    assert txxx('BARCODE') == ['075678647390']
    assert txxx('STYLE') == ['Progressive Metal', 'Groove Metal']
    assert txxx('MusicBrainz Album Release Country') == ['XE']
    assert txxx('MusicBrainz Album Status') == ['official']
    assert txxx('MusicBrainz Album Type') == ['album']
    assert txxx('MusicBrainz Album Comment') == ['Deluxe edition']
    assert txxx('MusicBrainz Album Id') == [RID]
    assert txxx('MusicBrainz Release Group Id') == [GID]
    assert txxx('PRODUCER') == ['Joe Duplantier']
    assert txxx('MIXER') == ['Andy Wallace']


def test_m4a_writes_every_release_detail(tmp_path: Path) -> None:
    mp4 = pytest.importorskip('mutagen.mp4')
    path = tmp_path / '01.m4a'
    _silence(path, ['-c:a', 'aac'])
    TagWriter().write_album_tags(path, _album(compilation=True), 1, rich_credits=True)
    tags = mp4.MP4(path).tags

    def ff(name: str) -> list[str]:
        return [bytes(v).decode('utf-8') for v in tags[f'----:com.apple.iTunes:{name}']]

    assert tags['\xa9pub'] == ['Roadrunner Records']
    assert ff('LABEL') == ['Roadrunner Records']
    assert bool(tags['cpil']) is True
    assert ff('CATALOGNUMBER') == ['RR4904-2']
    assert ff('BARCODE') == ['075678647390']
    assert ff('MusicBrainz Album Release Country') == ['XE']
    assert ff('MusicBrainz Album Status') == ['official']
    assert ff('MusicBrainz Album Type') == ['album']
    assert ff('MusicBrainz Album Comment') == ['Deluxe edition']
    assert ff('MusicBrainz Album Id') == [RID]
    assert ff('MusicBrainz Release Group Id') == [GID]
    assert 'Progressive Metal' in '; '.join(ff('STYLE'))
    assert ff('PRODUCER') == ['Joe Duplantier']


def test_m4a_clears_barcode_and_label_when_emptied(tmp_path: Path) -> None:
    mp4 = pytest.importorskip('mutagen.mp4')
    path = tmp_path / '01.m4a'
    _silence(path, ['-c:a', 'aac'])
    TagWriter().write_album_tags(path, _album(), 1, rich_credits=True)
    empty = AlbumMetadata(title='Fortitude', artist='Gojira', tracks=_album().tracks)
    TagWriter().write_album_tags(path, empty, 1, rich_credits=True)
    tags = mp4.MP4(path).tags
    for key in ('BARCODE', 'LABEL', 'MusicBrainz Album Id'):
        assert f'----:com.apple.iTunes:{key}' not in tags, key


# —— Automatic Compilation ——


def _va_tracks(names: list[str]) -> list[TrackMetadata]:
    return [TrackMetadata(number=i + 1, title=f't{i}', artist=n) for i, n in enumerate(names)]


def test_compilation_detected_from_release_group_type() -> None:
    album = _album(compilation=True)
    assert compilation_effective(album) == (True, False)
    assert compilation_reason(album) == 'type'
    assert compilation_note(album) == 'Detected: MusicBrainz compilation'


def test_compilation_forced_for_va_name_and_musicbrainz_va_id() -> None:
    assert compilation_effective(_album(artist='Various Artists')) == (True, True)
    by_id = _album(artist='Whoever', musicbrainz_album_artist_id=VARIOUS_ARTISTS_MBID.upper())
    assert compilation_effective(by_id) == (True, True)
    # Forced even if the user had switched it off.
    forced = _album(artist='VA', compilation=False, compilation_manual=True)
    assert compilation_effective(forced) == (True, True)


def test_compilation_detected_from_different_track_artists() -> None:
    names = ['Alpha', 'Beta', 'Gamma', 'Delta']
    album = _album(artist='Gojira', tracks=_va_tracks(names))
    assert compilation_effective(album) == (True, False)
    assert compilation_reason(album) == 'artists'


def test_track_artist_rule_ignores_guests_and_members() -> None:
    # Guests on the album artist's tracks and single members are not a compilation.
    guests = _album(
        artist='Gojira', tracks=_va_tracks(['Gojira; X', 'Gojira', 'Gojira; Y', 'Gojira'])
    )
    assert not tracks_by_different_artists(guests)
    duo = _album(artist='A; B', tracks=_va_tracks(['A', 'B', 'A; B', 'A']))
    assert not tracks_by_different_artists(duo)
    # Too few credited tracks, or one odd track out, is not enough.
    assert not tracks_by_different_artists(_album(artist='Gojira', tracks=_va_tracks(['X', 'Y'])))
    one_off = _album(artist='Gojira', tracks=_va_tracks(['Gojira'] * 6 + ['Guest Act']))
    assert not tracks_by_different_artists(one_off)
    # Tracks without an artist inherit the album artist and do not count.
    blanks = _album(artist='Gojira', tracks=_va_tracks(['', '', '', 'Solo']))
    assert not tracks_by_different_artists(blanks)
    # No album artist: three or more distinct artists is a compilation.
    assert tracks_by_different_artists(_album(artist='', tracks=_va_tracks(['A', 'B', 'C'])))
    assert not tracks_by_different_artists(_album(artist='', tracks=_va_tracks(['A', 'A', 'B'])))
    assert not tracks_by_different_artists(None)


def test_compilation_user_choice_wins_over_detection() -> None:
    names = ['Alpha', 'Beta', 'Gamma', 'Delta']
    off = _album(
        artist='Gojira', tracks=_va_tracks(names), compilation=False, compilation_manual=True
    )
    assert compilation_effective(off) == (False, False)
    mb_flag_off = _album(compilation=False, compilation_manual=True)
    assert compilation_effective(mb_flag_off) == (False, False)
    on = _album(compilation=True, compilation_manual=True)
    assert compilation_effective(on) == (True, False)
    assert compilation_reason(on) == 'manual' and compilation_note(on) == ''


def test_compilation_off_when_nothing_indicates_it() -> None:
    assert compilation_effective(_album()) == (False, False)
    assert compilation_reason(None) == ''


def test_compilation_manual_flag_and_artist_id_survive_cache_and_merge(tmp_path: Path) -> None:
    from ready2rip.metadata.album_edit import gap_fill_album

    disc = DiscInfo(
        device='/dev/sr0',
        freedb_id='abcd1234',
        tracks=[TrackInfo(number=1, length_sectors=1000, start_sector=0)],
    )
    album = _album(
        compilation=False, compilation_manual=True, musicbrainz_album_artist_id=VARIOUS_ARTISTS_MBID
    )
    cache = MetadataCache(tmp_path, prune_on_init=False)
    cache.save(disc, album)
    got = cache.load(disc).album
    assert got.compilation_manual and got.musicbrainz_album_artist_id == VARIOUS_ARTISTS_MBID
    # A donor flagged as a compilation never overrides the user's choice.
    donor = _album(compilation=True, title='Other')
    merged = gap_fill_album(album, donor)
    assert merged.compilation is False and merged.compilation_manual


def test_musicbrainz_release_json_gives_artist_id_and_type_flag() -> None:
    from ready2rip.metadata.providers import MusicBrainzProvider

    release = {
        'id': RID,
        'title': 'Now That’s What I Call Music',
        'artist-credit': [
            {
                'name': 'Various Artists',
                'artist': {'id': VARIOUS_ARTISTS_MBID, 'name': 'Various Artists'},
            }
        ],
        'release-group': {'id': GID, 'secondary-types': ['Compilation']},
        'media': [],
    }
    album = MusicBrainzProvider()._release_to_album(release, '')
    assert album.musicbrainz_album_artist_id == VARIOUS_ARTISTS_MBID
    assert album.compilation is True
    assert compilation_effective(album) == (True, True)


def test_writer_follows_detected_compilation_and_user_choice(tmp_path: Path) -> None:
    flac = pytest.importorskip('mutagen.flac')
    names = ['Alpha', 'Beta', 'Gamma', 'Delta']

    def written(album: AlbumMetadata):
        path = tmp_path / f'{album.title}.flac'
        _silence(path, ['-c:a', 'flac'])
        TagWriter().write_album_tags(path, album, 1, rich_credits=True)
        return flac.FLAC(path)

    detected = written(_album(title='auto', artist='Gojira', tracks=_va_tracks(names)))
    assert detected['COMPILATION'] == ['1']
    chosen_off = written(
        _album(
            title='off', artist='Gojira', tracks=_va_tracks(names),
            compilation_manual=True, compilation=False,
        )
    )  # fmt: skip
    assert 'COMPILATION' not in chosen_off
    plain = written(_album(title='plain'))
    assert 'COMPILATION' not in plain
